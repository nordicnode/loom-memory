"""Turn rows into a compiled store: CSV reading and `_build_store`.

Split out of `loom_core` in round 15; moved without a behaviour change.
"""
import csv, math, os
from collections import defaultdict

import numpy as np
import extractors as extractor_registry
import fastidx
from linkutil import normalize
from loom import Lattice

from loom_store import (DOB_OFFSET, _append_provenance, _invalidate_cache, _now_iso,
                        _parse_year, _store_lock, _store_total_bytes, _write_linker_files,
                        _write_manifest)
from loom_schema import load_aliases


def _looks_like_header(row):
    low = [str(c).strip().lower() for c in row]
    return {"entity", "attribute", "value"} <= set(low) or "personlabel" in low


def _generic_rows(csv_path):
    """Read a CSV into (header, row dicts).

    Accepts a headered table (entity,attribute,value or the wikidata_people
    columns) or a plain three-column file with no header at all -- the README
    promises "a CSV of triples", so a headerless file must work (round-2
    review). Blank lines are ignored; a row that yields no fact is kept so
    the caller can count it in skipped_rows.
    """
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            raw = [r for r in csv.reader(f)
                   if not (len(r) == 0 or (len(r) == 1 and not r[0].strip()))]
    except UnicodeDecodeError as e:
        raise ValueError(f"{csv_path}: not readable as UTF-8 text: {e}")
    if not raw:
        raise ValueError(f"{csv_path}: no data rows")
    if _looks_like_header(raw[0]):
        header, data = [str(c).strip() for c in raw[0]], raw[1:]
    elif all(len(r) == 3 for r in raw):
        header, data = ["entity", "attribute", "value"], raw
    else:
        raise ValueError(f"{csv_path}: unrecognised format; expected wikidata_people columns "
                         f"(person,personLabel,...), entity,attribute,value, or a headerless "
                         f"three-column file; got {raw[0]}")
    if not data:
        raise ValueError(f"{csv_path}: no data rows")
    rows = []
    for r in data:
        d = {}
        for i, name in enumerate(header):
            d[name] = r[i] if i < len(r) else ""
        if len(r) > len(header):
            d[None] = r[len(header):]  # extras, same shape csv.DictReader gives
        rows.append(d)
    return header, rows


def _persons_from_csv(csv_path):
    """-> (people, attrs, skipped_rows). Every CSV row that produces no fact
    (blank entity/attribute/value) is counted in skipped_rows, not stored as
    an empty-entity fact."""
    header, rows = _generic_rows(csv_path)
    fields = set(header)
    people = {}
    skipped = 0
    if "personLabel" in fields:
        # wikidata_people: person / personLabel / birthPlaceLabel / employerLabel / dob
        for r in rows:
            label = str(r.get("personLabel") or "").strip()
            if not label:
                skipped += 1
                continue
            pid = (r.get("person") or label).rsplit("/", 1)[-1]
            e = people.setdefault(pid, {"name": label, "birthplace": set(), "employer": set(), "dob": set()})
            if r.get("birthPlaceLabel"): e["birthplace"].add(str(r["birthPlaceLabel"]).strip())
            if r.get("employerLabel"): e["employer"].add(str(r["employerLabel"]).strip())
            d = (r.get("dob") or "").strip()
            if d[:1].isdigit() or d[:1] == "-":
                e["dob"].add(_parse_year(d, label))
        attrs = ["birthplace", "employer", "dob"]
    elif {"entity", "attribute", "value"} <= fields:
        for r in rows:
            nm = str(r.get("entity") or "").strip()
            a = str(r.get("attribute") or "").strip()
            v = str(r.get("value") or "").strip()
            if not nm or not a or not v:
                skipped += 1
                continue
            pid = r.get("entity_id") or nm
            e = people.setdefault(pid, {"name": nm})
            e.setdefault(a, set()).add(v)
        attrs = sorted({str(r["attribute"]).strip() for r in rows if str(r.get("attribute") or "").strip()})
    else:
        raise ValueError(f"{csv_path}: unrecognised format; expected wikidata_people columns "
                         f"(person,personLabel,...) or generic (entity,attribute,value); got {sorted(fields)}")
    return people, attrs, skipped


def ingest_csv(csv_path, store, max_persons=None, extractor=extractor_registry.DEFAULT):
    people, attrs, skipped = _persons_from_csv(csv_path)
    return _build_store(people, attrs, store, max_persons, source_csv=os.path.abspath(csv_path),
                        skipped_rows=skipped, aliases=load_aliases(store), extractor=extractor)


def ingest_people(people, attrs, store):
    """Build a store from {id: {"name": str, attr: iterable(values)}} directly.
    Distinct ids may share the same display name (duplicate-name entities)."""
    return _build_store(people, list(attrs), store, None, source_csv=None)


def _build_store(people, attrs, store, max_persons=None, source_csv=None, skipped_rows=0,
                 aliases=None, extractor=extractor_registry.DEFAULT):
    # Ingest hygiene (v11): canonical lowercase attributes (case variants
    # merge their value sets), stripped names, empty entity/value rows
    # skipped and counted rather than stored as facts. `skipped_rows` carries
    # in rows the CSV reader already rejected, so the count covers every row
    # that produced no fact. Registered aliases resolve to their canonical
    # attribute here, so one relation keeps one attribute name (round 7).
    amap = {str(k).strip().lower(): str(v).strip().lower() for k, v in (aliases or {}).items()}
    canon_attrs = []
    for a in attrs:
        la = str(a).strip().lower()
        la = amap.get(la, la)
        if la and la not in canon_attrs:
            canon_attrs.append(la)
    skipped_rows = int(skipped_rows)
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
            la = amap.get(la, la)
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
    # A fact is ambiguous when it holds several values, or when its entity
    # name is shared with another entity (a query for that name abstains as
    # ambiguous). Both cases are recorded so stats matches what queries do.
    name_counts = defaultdict(int)
    for e in persons:
        name_counts[normalize(e["name"])] += 1
    keys, vals = [], []
    ambiguous_keys = []
    for idx, e in enumerate(persons):
        shared_name = name_counts[normalize(e["name"])] > 1
        for ai, a in enumerate(attrs):
            vs = sorted(e.get(a, []), key=lambda x: str(x))
            if not vs: continue
            key = (ai << ent_bits) | idx
            if len(vs) > 1 or shared_name:
                ambiguous_keys.append(key)
            keys.append(key)
            vals.append((_parse_year(vs[0], e["name"]) + DOB_OFFSET) if a == "dob" else vmap[a][vs[0]])
    ambiguous = len(ambiguous_keys)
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
    _large = len(persons) > fastidx.LARGE_NAMES
    if _large:
        # Round 14: above 20k names the name list and the value vocabulary move
        # to binary CSR files, and the token/trigram linker is not built: it
        # cost 22 MB of the 37 MB store at 200k names. Exact lookups read
        # names.idx; a name that is not an exact match abstains.
        man["format"] = 4
        man["index"] = {"names": fastidx.NAME_FILE, "values": fastidx.VALUE_FILE,
                        "format": "csr1", "n_names": len(persons)}
        man.pop("persons_file", None)
        man.pop("linker_file", None)
        man["_names"] = [e["name"] for e in persons]
    if "dob" in attrs:
        man["dob_offset"] = DOB_OFFSET
    with _store_lock(store):
        lat.save(os.path.join(store, "lattice.npz"))
        _append_provenance(store, {"ts": _now_iso(), "op": "ingest",
                                   "source": source_csv, "facts": int(len(keys)),
                                   "extractor": extractor_registry.label(extractor)})
        amb_path = os.path.join(store, "ambiguous.npy")
        np.save(amb_path + ".tmp.npy", np.array(sorted(ambiguous_keys), dtype=np.uint64))
        os.replace(amb_path + ".tmp.npy", amb_path)
        if not _large:
            _write_linker_files(store, [e["name"] for e in persons])
        _write_manifest(store, man)
    _invalidate_cache(store)
    total_b = _store_total_bytes(store)
    return {"ok": True, "store": store, "persons": len(persons), "facts": int(len(keys)),
            "depth": depth, "bytes_per_fact": man["bytes_per_fact"], "ambiguous_facts": ambiguous,
            "store_bytes_total": total_b, "total_bytes_per_fact": round(total_b / max(1, len(keys)), 2),
            "skipped_rows": skipped_rows}
