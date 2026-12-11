"""LOOM store building: CSV parsing (Wikidata / triples / headerless),
ingest hygiene, and compiling people+attrs into a format-v3 store.

Split out of loom_core (round 16); loom_core re-exports these names.
"""
import csv, math, os, re

import numpy as np
from loom import Lattice
from linkutil import normalize
from loom_store import (DOB_OFFSET, _append_provenance, _invalidate_cache,
                        _now_iso, _store_lock, _store_total_bytes,
                        _write_linker_files, _write_manifest)


_YEAR_PREFIX_RE = re.compile(r"^\s*(-?\d+)")


def _parse_year(v, entity_name=""):
    # Leading year of an ISO date or a bare integer year. The full digit
    # run matters: "-0044-03-15..." is year -44 (not -4) and "10000-01-01"
    # is year 10000 (not 1000) -- a fixed s[:4] slice got both wrong.
    s = str(v).strip()
    m = _YEAR_PREFIX_RE.match(s)
    if m is None:
        raise ValueError(f"invalid dob value {v!r} for entity {entity_name!r}: expected a year integer")
    y = int(m.group(1))
    if y < -99999:
        raise ValueError(f"invalid dob value {v!r} for entity {entity_name!r}: year out of supported range (-99999..)")
    return y


def _headerless_triple_rows(csv_path):
    """Triple rows [(entity, attribute, value)] when the CSV has NO header
    (first row is data: >=3 columns, single-token attribute column), else
    None. Headerless triples are what the web UI example shows
    ("Paris,capital,France"); previously they were rejected as an
    unrecognised format."""
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        raw = [r for r in csv.reader(f) if any(c.strip() for c in r)]
    if not raw:
        return []
    first = [c.strip() for c in raw[0]]
    first_lower = {c.lower() for c in first}
    if "personlabel" in first_lower or {"entity", "attribute", "value"} <= first_lower:
        return None  # it has a header; caller uses the DictReader path
    if len(first) < 3 or not first[0] or " " in first[1] or not first[1]:
        return None
    out = []
    for r in raw:
        if len(r) < 3:
            continue
        out.append((r[0].strip(), r[1].strip(), ",".join(r[2:]).strip()))
    return out


def _persons_from_csv(csv_path):
    hl = _headerless_triple_rows(csv_path)
    if hl is not None:
        if not hl:
            raise ValueError(f"{csv_path}: no data rows")
        people = {}
        for ent_name, a, v in hl:
            if not ent_name or not a or not v:
                continue
            e = people.setdefault(ent_name, {"name": ent_name})
            e.setdefault(a, set()).add(v)
        if not people:
            raise ValueError(f"{csv_path}: no data rows")
        return people, sorted({a for e in people.values() for a in e if a != "name"})
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))
    if not rows:
        raise ValueError(f"{csv_path}: no data rows")
    fields = set(rows[0].keys())
    fields_lower = {str(f).strip().lower(): f for f in fields if f}
    people = {}
    if "personLabel" in fields:
        for r in rows:
            pid = (r.get("person") or r["personLabel"]).rsplit("/", 1)[-1]
            e = people.setdefault(pid, {"name": r["personLabel"], "birthplace": set(), "employer": set(), "dob": set()})
            if r.get("birthPlaceLabel"): e["birthplace"].add(r["birthPlaceLabel"])
            if r.get("employerLabel"): e["employer"].add(r["employerLabel"])
            d = r.get("dob") or ""
            if d[:1].isdigit() or d[:1] == "-":
                e["dob"].add(_parse_year(d, r["personLabel"]))
        attrs = ["birthplace", "employer", "dob"]
    elif {"entity", "attribute", "value"} <= set(fields_lower):
        ek, ak, vk = (fields_lower[k] for k in ("entity", "attribute", "value"))
        idk = fields_lower.get("entity_id")
        for r in rows:
            pid = (r.get(idk) if idk else None) or r[ek]
            e = people.setdefault(pid, {"name": r[ek]})
            e.setdefault(r[ak], set()).add(r[vk])
        attrs = sorted({str(r[ak]).strip().lower() for r in rows if r.get(ak)})
    else:
        raise ValueError(f"{csv_path}: unrecognised format; expected wikidata_people columns "
                         f"(person,personLabel,...) or generic (entity,attribute,value); got {sorted(fields)}")
    return people, attrs


def ingest_csv(csv_path, store, max_persons=None):
    people, attrs = _persons_from_csv(csv_path)
    return _build_store(people, attrs, store, max_persons, source_csv=os.path.abspath(csv_path))


def ingest_people(people, attrs, store):
    """Build a store from {id: {"name": str, attr: iterable(values)}} directly.
    Distinct ids may share the same display name (duplicate-name entities)."""
    return _build_store(people, list(attrs), store, None, source_csv=None)


def _build_store(people, attrs, store, max_persons=None, source_csv=None):
    # Ingest hygiene (v11): canonical lowercase attributes (case variants
    # merge their value sets), stripped names, empty entity/value rows
    # skipped and counted rather than stored as facts.
    canon_attrs = []
    for a in attrs:
        la = str(a).strip().lower()
        if la and la not in canon_attrs:
            canon_attrs.append(la)
    skipped_rows = 0
    clean_people = []
    for e in people.values():
        name = str(e.get("name", "")).strip()
        if not name:
            skipped_rows += 1
            continue
        ce = {"name": name}
        for orig_a, vals in e.items():
            if orig_a == "name":
                continue
            la = str(orig_a).strip().lower()
            if not la:
                skipped_rows += 1
                continue
            cleaned = {str(v).strip() for v in (vals if isinstance(vals, (set, list, tuple)) else {vals})}
            cleaned.discard("")
            if cleaned:
                ce.setdefault(la, set()).update(cleaned)
        clean_people.append(ce)
    attrs = canon_attrs
    persons = sorted(clean_people, key=lambda e: normalize(e["name"]))
    if max_persons:
        persons = persons[:max_persons]
    vocab = {}
    for a in attrs:
        if a == "dob":
            vocab[a] = sorted({_parse_year(v, e["name"]) for e in persons for v in e.get(a, [])})
        else:
            vocab[a] = sorted({v for e in persons for v in e.get(a, [])})
    vmap = {a: {v: i for i, v in enumerate(vocab[a])} for a in attrs}
    ent_bits = max(1, math.ceil(math.log2(max(2, len(persons)))))
    attr_bits = max(1, math.ceil(math.log2(max(2, len(attrs)))))
    depth = attr_bits + ent_bits
    keys, vals, ambiguous = [], [], 0
    ambiguous_keys = []
    for idx, e in enumerate(persons):
        for ai, a in enumerate(attrs):
            vs = sorted(e.get(a, []), key=lambda x: str(x))
            if not vs: continue
            if len(vs) > 1:
                ambiguous += 1; ambiguous_keys.append((ai << ent_bits) | idx)
            keys.append((ai << ent_bits) | idx)
            vals.append((_parse_year(vs[0], e["name"]) + DOB_OFFSET) if a == "dob" else vmap[a][vs[0]])
    if not keys:
        raise ValueError("no facts extracted from input")
    keys = np.array(keys, dtype=np.uint64); vals = np.array(vals, dtype=np.int32)
    o = np.argsort(keys); keys, vals = keys[o], vals[o]
    lat = Lattice(depth).build(keys, vals)
    os.makedirs(store, exist_ok=True)
    norms = [normalize(e["name"]) for e in persons]
    man = {"format": 3, "depth": depth, "ent_bits": ent_bits, "attr_bits": attr_bits,
           "attrs": attrs, "n_persons": len(persons),
           "persons_file": "persons.npz", "linker_file": "linker.npz",
           "vocab": {a: ([str(v) for v in vocab[a]] if a == "dob" else vocab[a]) for a in attrs},
           "ambiguous_facts": ambiguous, "n_facts": int(len(keys)),
           "bytes_per_fact": round(lat.storage_bytes() / len(keys), 2),
           "nodes": lat.n_nodes, "lattice_file": "lattice.npz", "source_csv": source_csv,
           "skipped_rows": skipped_rows, "roots": [lat.root]}
    if "dob" in attrs:
        man["dob_offset"] = DOB_OFFSET
    with _store_lock(store):
        lat.save(os.path.join(store, "lattice.npz"))
        _append_provenance(store, {"ts": _now_iso(), "op": "ingest",
                                   "source": source_csv, "facts": int(len(keys))})
        amb_path = os.path.join(store, "ambiguous.npy")
        np.save(amb_path + ".tmp.npy", np.array(sorted(ambiguous_keys), dtype=np.uint64))
        os.replace(amb_path + ".tmp.npy", amb_path)
        _write_linker_files(store, [e["name"] for e in persons])
        _write_manifest(store, man)
    _invalidate_cache(store)
    total_b = _store_total_bytes(store)
    return {"ok": True, "store": store, "persons": len(persons), "facts": int(len(keys)),
            "depth": depth, "bytes_per_fact": man["bytes_per_fact"], "ambiguous_facts": ambiguous,
            "store_bytes_total": total_b, "total_bytes_per_fact": round(total_b / max(1, len(keys)), 2),
            "skipped_rows": skipped_rows}
