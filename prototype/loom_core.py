"""LOOM core operations (no printing): shared by the CLI and the MCP server.

Every function returns a plain dict (JSON-serialisable) or raises
ValueError/FileNotFoundError with a human-readable message. Abstention is
a normal result: {"answered": False, "how": "ambiguous"|"abstain", ...}.
"""
import csv, fcntl, json, math, os, re, shutil
from datetime import datetime, timezone
from collections import defaultdict
from contextlib import contextmanager

import numpy as np
import fastidx
from loom import Lattice
from linkutil import (Linker2, build_csr, find_entity,
                      load_persisted_linker, normalize, trigrams)
# the schema helpers are re-exported here for the CLI, the MCP server and the UI
from loom_schema import (entity_facts as _entity_facts, entity_summary,
                         explain_fact, facts_by_attribute as _facts_by_attribute,
                         is_hedged, is_pronoun_subject,
                         list_aliases, load_aliases, query_text_batch,
                         register_alias, reverse_from_question, reverse_lookup,
                         suggestions as _attr_suggestions)


_LOCK_HELD = {}


@contextmanager
def _store_lock(store):
    """Exclusive advisory lock serialising writers (update/delete/ingest saves).
    Reentrant within one process (rebuild paths nest locks)."""
    key = os.path.realpath(store)
    if key in _LOCK_HELD:
        _LOCK_HELD[key] += 1
        try:
            yield
        finally:
            _LOCK_HELD[key] -= 1
        return
    os.makedirs(store, exist_ok=True)
    fd = open(os.path.join(store, ".lock"), "a+")
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX)
        _LOCK_HELD[key] = 1
        yield
    finally:
        _LOCK_HELD.pop(key, None)
        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        fd.close()


def _write_linker_files(store, names):
    """Write binary persons.npz + CSR linker.npz for a name list (store format v3)."""
    norms = [normalize(n) for n in names]
    blobs, poff = [], [0]
    for nm in names:
        b = nm.encode("utf-8"); blobs.append(b); poff.append(poff[-1] + len(b))
    np.savez(os.path.join(store, "persons.npz"),
             offsets=np.array(poff, dtype=np.int64),
             bytes=np.frombuffer(b"".join(blobs), dtype=np.uint8))
    ex_idx, tok_idx, tri_idx = defaultdict(list), defaultdict(list), defaultdict(list)
    for i, nm in enumerate(norms):
        ex_idx[nm].append(i)
        for t in sorted(set(nm.split())): tok_idx[t].append(i)
        for t in sorted(trigrams(nm)): tri_idx[t].append(i)
    def csr_json(d):
        v, off, ids = build_csr(d)
        return {"vocab": v, "offsets": off, "ids": ids}
    arrays = {}
    for prefix, d in (("exact", ex_idx), ("token", tok_idx), ("tri", tri_idx)):
        vocab, offsets, ids = build_csr(d)
        vblob, voff = [], [0]
        for v in vocab:
            b = v.encode("utf-8"); vblob.append(b); voff.append(voff[-1] + len(b))
        arrays[f"{prefix}_vocab_off"] = np.array(voff, dtype=np.int64)
        arrays[f"{prefix}_vocab_bytes"] = np.frombuffer(b"".join(vblob), dtype=np.uint8)
        arrays[f"{prefix}_offsets"] = np.array(offsets, dtype=np.int64)
        arrays[f"{prefix}_ids"] = np.array(ids, dtype=np.int32)
    np.savez(os.path.join(store, "linker.npz"), **arrays)
    return norms


_STORE_CACHE = {}
_STORE_FILES = ("manifest.json", "lattice.npz", "persons.tsv", "persons.npz",
                "linker.json", "linker.npz", "ambiguous.npy", "provenance.jsonl",
                "aliases.json", fastidx.NAME_FILE, fastidx.VALUE_FILE)


def _store_sig(store):
    parts = []
    for fn in _STORE_FILES:
        pth = os.path.join(store, fn)
        try:
            st = os.stat(pth)
            parts.append((fn, st.st_mtime_ns, st.st_size))
        except OSError:
            parts.append((fn, None, None))
    return tuple(parts)


def _store_total_bytes(store):
    total = 0
    for fn in os.listdir(store):
        if fn == ".lock":
            continue
        fp = os.path.join(store, fn)
        if os.path.isfile(fp):
            total += os.path.getsize(fp)
    return total


DOB_OFFSET = 100000  # stored dob code = year + DOB_OFFSET (negative years stay > 0; -1 is the absent sentinel)


def _parse_year(v, entity_name=""):
    s = str(v).strip()
    try:
        y = int(s)
    except ValueError:
        try:
            y = int(s[:4])
        except (ValueError, TypeError):
            raise ValueError(f"invalid dob value {v!r} for entity {entity_name!r}: expected a year integer")
    if y < -99999:
        raise ValueError(f"invalid dob value {v!r} for entity {entity_name!r}: year out of supported range (-99999..)")
    return y


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _append_provenance(store, event):
    with open(os.path.join(store, "provenance.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def _load_provenance(store):
    path = os.path.join(store, "provenance.jsonl")
    events = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except Exception:
                    continue
    return events


def _latest_provenance(events, entity, attr, root_index=None):
    """Provenance of the value read for (entity, attr) at `root_index`.

    Only write events visible in that root qualify (event root_index <=
    queried root), so a query at --root 0 reports the ingest/root-0 event,
    not a later update. root_index=None means the latest root.
    """
    chosen = None
    for ev in events:
        # "coref" qualifies: a resolved pronoun fact says so in its provenance
        if ev.get("op") not in ("update", "delete", "merge", "coref"):
            continue
        if ev.get("entity") != entity or ev.get("attribute") != attr:
            continue
        ri = ev.get("root_index")
        if root_index is not None and ri is not None and int(ri) > int(root_index):
            continue
        chosen = ev
    if chosen is not None:
        out = {"ts": chosen.get("ts"), "op": chosen["op"], "source": chosen.get("source"),
               "confidence": chosen.get("confidence"), "root_index": chosen.get("root_index")}
        if "coref" in chosen:
            out["coref"] = chosen.get("coref")
            out["antecedent"] = chosen.get("antecedent")
        return out
    for ev in reversed(events):
        if ev.get("op") == "ingest":
            return {"ts": ev.get("ts"), "op": "ingest", "source": ev.get("source"),
                    "confidence": ev.get("confidence"), "root_index": 0}
    return None


def _cached_entry(store):
    """Process-local store cache: manifest+lattice+linker parsed once per
    store version (invalidated by file mtimes). This is what makes repeated
    in-process / MCP queries cost ~0.2 ms instead of reloading indexes."""
    key = os.path.realpath(store)
    sig = _store_sig(store)
    ent = _STORE_CACHE.get(key)
    if ent is not None and ent["sig"] == sig:
        return ent
    man, lat = load_store(store)
    entry = {"sig": sig, "man": man, "lat": lat,
             "linker": load_persisted_linker(store, man),
             "ambiguous": _load_ambiguous(store),
             "provenance": _load_provenance(store),
             "aliases": load_aliases(store)}
    if len(_STORE_CACHE) >= 4:
        _STORE_CACHE.pop(next(iter(_STORE_CACHE)))
    _STORE_CACHE[key] = entry
    return entry


def _invalidate_cache(store):
    _STORE_CACHE.pop(os.path.realpath(store), None)


def _write_manifest(store, man):
    """Write the manifest, and the binary index files when the store has them.

    A store above `fastidx.LARGE_NAMES` keeps its name list in `names.idx` and
    its value vocabulary in `values.idx`, so the manifest stays small and
    readable and a cold query does not parse 2 MB of JSON (round-14 review).
    """
    man = dict(man)
    names = man.pop("_names", None)
    if man.get("index"):
        if names is None:
            names = _store_names(store, man)
        vocab = man.pop("vocab", None) or {}
        fastidx.write_name_index(store, names)
        fastidx.write_values(store, vocab, man["attrs"])
    man = {k: v for k, v in man.items() if not k.startswith("_")}
    tmp = os.path.join(store, "manifest.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, os.path.join(store, "manifest.json"))


def load_store(store, writable=False):
    mpath = os.path.join(store, "manifest.json")
    if not os.path.exists(mpath):
        raise FileNotFoundError(f"no store at {store} (expected {mpath}); run `loom ingest` first")
    try:
        with open(mpath, encoding="utf-8") as f:
            man = json.load(f)
        for k in ("depth", "ent_bits", "attrs"):
            if k not in man:
                raise ValueError(f"manifest missing required field {k!r}")
        if "vocab" not in man and not man.get("index"):
            # an index store keeps its vocabulary in values.idx instead
            raise ValueError("manifest missing required field 'vocab'")
        lat = Lattice.load(os.path.join(store, man.get("lattice_file", "lattice.npz")),
                           for_query=not writable)
    except (ValueError, KeyError, OSError, EOFError, Exception) as e:
        if isinstance(e, ValueError) and "corrupt store" in str(e):
            raise
        raise ValueError(f"corrupt store at {store}: {type(e).__name__}: {e}") from e
    if man.get("index") and fastidx.has_index(store):
        try:
            man["vocab"] = fastidx.LazyVocab(store, man["attrs"])
        except Exception as e:
            raise ValueError(f"corrupt store at {store}: value index unreadable: {e}") from e
    elif man.get("index") or int(man.get("n_persons") or 0) > fastidx.LARGE_NAMES:
        # A store written before the binary index: build it on this first open
        # and say so in the next result. A read-only store keeps answering from
        # the JSON manifest (round-14 review).
        try:
            names = _store_names(store, man)
            man["index"] = {"names": fastidx.NAME_FILE, "values": fastidx.VALUE_FILE,
                            "format": "csr1", "n_names": len(names)}
            man["_names"] = names
            man["_index_built"] = True
            _write_manifest(store, man)
            man["vocab"] = fastidx.LazyVocab(store, man["attrs"])
            _invalidate_cache(store)
        except OSError:
            pass
    return man, lat


def _canonical_attr(man, attr, aliases=None):
    """Resolve an attribute name to its stored spelling.

    An alias registered with `loom alias` resolves to its canonical attribute,
    so `works_at` answers the same fact as `employer` (round-7 review).
    """
    if attr in man["attrs"]:
        return attr
    low = {a.lower(): a for a in man["attrs"]}
    key = attr.lower()
    if aliases:
        key = aliases.get(key, key)
    if key in low:
        return low[key]
    raise ValueError(f"unknown attribute {attr!r}; available: {man['attrs']}")


def _load_ambiguous(store):
    path = os.path.join(store, "ambiguous.npy")
    if os.path.exists(path):
        try:
            return set(int(x) for x in np.load(path).tolist())
        except Exception:
            return set()
    return set()


def _resolve_root(man, lat, root_index):
    if root_index is None:
        return None
    roots = man.get("roots") or [lat.root]
    if not (0 <= int(root_index) < len(roots)):
        raise ValueError(f"root index {root_index} out of range; store has {len(roots)} roots (0..{len(roots)-1})")
    return int(roots[int(root_index)])


def decode_value(man, attr, code):
    code = int(code)
    if code < 0:
        return None
    if attr == "dob":
        return str(code - int(man.get("dob_offset", 0)))
    vocab = man["vocab"].get(attr, [])
    return vocab[code] if 0 <= code < len(vocab) else str(code)


def do_lookup(man, lat, ent_idx, attr, root_id=None):
    ai = man["attrs"].index(attr)
    key = (ai << man["ent_bits"]) | int(ent_idx)
    v = lat.get_at_root(root_id, key) if root_id is not None else lat.get_one(key)
    return decode_value(man, attr, v)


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


def ingest_csv(csv_path, store, max_persons=None):
    people, attrs, skipped = _persons_from_csv(csv_path)
    return _build_store(people, attrs, store, max_persons, source_csv=os.path.abspath(csv_path),
                        skipped_rows=skipped, aliases=load_aliases(store))


def ingest_people(people, attrs, store):
    """Build a store from {id: {"name": str, attr: iterable(values)}} directly.
    Distinct ids may share the same display name (duplicate-name entities)."""
    return _build_store(people, list(attrs), store, None, source_csv=None)


def _build_store(people, attrs, store, max_persons=None, source_csv=None, skipped_rows=0,
                 aliases=None):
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
                                   "source": source_csv, "facts": int(len(keys))})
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


# Round 3: one relation has one attribute name. A date written after "born on"
# or "died on" is stored as written; the dob attribute stays a year code (see
# _match_sentence), so the full date also goes to `birthdate`.
_DATE_VALUE = (r"(?:\d{1,2}\s+[A-Za-z]+\s+\d{3,4}|[A-Za-z]+\s+\d{3,4}"
               r"|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{3,4}" + ")")

TEXT_PATTERNS = [
    # --- companies / organisations / places ---
    (r"(?P<e>.+?) (?:was |is )?founded in (?P<v>\d{4})$", "founded"),
    # Round 11: "The CEO of Airbus is Guillaume Faury" names the role, the
    # organisation and the person. The role word is the attribute.
    (r"(?:(?:The|the) )?(?P<a>CEO|CFO|CTO|COO|founder|co-founder|president|chairman"
     r"|chairwoman|director|head) of (?P<e>.+?) (?:is|was) (?P<v>[^.]+)$", None),
    # Round 14: "Barnes and Noble are headquartered in New York" is one company
    # with a plural verb, so the plural form of the verb is accepted here; the
    # subject stays whole (see the guard in _match_sentence).
    (r"(?P<e>.+?) (?:is|was|are|were|has been|have been) headquartered in (?P<v>[^.]+)$", "headquarters"),
    (r"(?P<e>.+?)'s headquarters (?:is|are) in (?P<v>[^.]+)$", "headquarters"),
    (r"(?P<e>.+?) has a population of (?P<v>[\d,]+)$", "population"),
    (r"(?:The )?population of (?P<e>.+?) is (?P<v>[\d,]+)$", "population"),
    (r"The capital of (?P<e>.+?) is (?P<v>[A-Z][^.]+)$", "capital"),
    # "Paris is the capital of France" -> Paris.capital_of = France
    (r"(?P<e>.+?) (?:is|was) the capital of (?P<v>[^.]+)$", "capital_of"),
    # Round 7: "Ada Lovelace is the CEO of Y" is employment. The person is the
    # entity and the organisation is the value, the same direction as
    # "X worked for Y". The role word is not stored.
    (r"(?P<e>.+?) (?:is|was) (?:the )?(?:CEO|CFO|CTO|COO|founder|co-founder|president"
     r"|chairman|chairwoman|director|head) of (?P<v>[^.]+)$", "employer"),
    (r"(?P<e>.+?), (?:the )?CEO of (?P<v>[^.,]+)$", "employer"),
    # --- people ---
    (r"(?P<e>.+?) (?:was |is )?born on (?P<v>" + _DATE_VALUE + r")$", "dob_on"),
    (r"(?P<e>.+?) (?:died|dies|passed away) on (?P<v>" + _DATE_VALUE + r")$", "dod_on"),
    (r"(?P<e>.+?) (?:was |is )?born in (?P<v>[^.]+)$", "birthplace"),
    (r"(?P<e>.+?) (?:died|dies|passed away) in (?P<v>[^.]+)$", "deathplace"),
    (r"(?P<e>.+?) (?:worked|works|work|working) (?:for|at) (?P<v>[^.]+)$", "employer"),
    (r"(?P<e>.+?) (?:is |was )?(?:employed by|employed at) (?P<v>[^.]+)$", "employer"),
    (r"(?P<e>.+?) (?:was |is )?designed by (?P<v>[^.]+)$", "designer"),
    (r"(?P<e>.+?) (?:was |is )?written by (?P<v>[^.]+)$", "author"),
    (r"(?P<e>.+?)'s (?P<a>birthplace|employer|occupation|capital|population|country|designer) is (?P<v>[^.]+)$", None),
    # --- generic location: one relation, one attribute name ---
    # "is in", "is located in", "are situated in" and their past/plural forms
    # all resolve in _match_sentence: country only when the value is a known
    # country name, otherwise the neutral located_in attribute.
    # Round 11: a parenthetical place clause is a fact of its own:
    # "The Louvre, in Paris, holds the Mona Lisa" -> Louvre.located_in = Paris
    (r"(?P<e>[^,]+), in (?P<v>[^,]+),.*$", "is_in"),
    (r"(?P<e>.+?) (?:is|was|are|were|has been|have been) (?:located|situated) in (?P<v>[^.]+)$", "is_in"),
    # Round 11: a place verb states the same relation: stands / sits / lies /
    # is based in
    (r"(?P<e>.+?) (?:stands|stood|sits|sat|lies|lay|is|was) (?:based )?in (?P<v>[^.]+)$", "is_in"),
    (r"(?P<e>.+?) (?:is|was|are|were) in (?P<v>[^.]+)$", "is_in"),
    (r"(?P<e>.+?) is an? (?P<v>[^.]+)$", "occupation"),
]

from loom_countries import COUNTRY_NAMES, _is_country  # noqa: F401


_HONORIFICS = {"dr", "mr", "mrs", "ms", "prof", "professor", "sir", "dame", "rev"}


def _clean_entity(raw):
    """Reduce a greedy captured prefix to its main proper-noun span."""
    toks = [t.strip(",") for t in raw.strip().split()]
    spans, cur = [], []
    for t in toks:
        if t.lower() in {"the", "a", "an"}:
            # sentence-initial article is never part of the entity span
            # ("The population of Lyon..." must not yield entity "The")
            if cur: spans.append(cur)
            cur = []
        elif t[:1].isupper() or t.lower() in {"de", "del", "van", "von", "der", "di", "da", "la", "le", "i", "y", "and", "&"}:
            cur.append(t)
        else:
            if cur: spans.append(cur)
            cur = []
    if cur: spans.append(cur)
    if not spans:
        return raw.strip().strip(",")
    best = max(spans, key=lambda sp: (sum(1 for t in sp if t[:1].isupper()), len(sp)))
    while best and best[0].strip(".").lower() in _HONORIFICS:
        best = best[1:]
    return " ".join(best).strip(", ")


# Round 5: "Ada Lovelace was born in Paris in 1815." states two facts. The
# place and the year are split out, so both are stored (below they become
# birthplace + dob, or deathplace + dod).
_PLACE_YEAR = r"-?\d{3,4}"


def _place_and_year(raw):
    """'Paris in 1815' / '1815 in Paris' -> ('1815', 'Paris').

    A bare year gives ('1815', None); a place with no year gives
    (None, 'Paris'). Nothing is dropped either way.
    """
    v = raw.strip().rstrip(".").strip()
    m = re.match(r"^(?P<place>.+?)\s+in\s+(?P<year>" + _PLACE_YEAR + r")$", v)
    if m:
        return m.group("year"), m.group("place")
    m = re.match(r"^(?P<year>" + _PLACE_YEAR + r")\s+in\s+(?P<place>.+)$", v)
    if m:
        return m.group("year"), m.group("place")
    if re.fullmatch(_PLACE_YEAR, v):
        return v, None
    return None, v


def _norm_number(v):
    """'342,669' -> '342669': a thousands comma is punctuation, not a digit.

    Only a value that is nothing but digits and separators is normalised, so a
    place or a name is never changed (round-11 review: the comma used to stay
    in a population value).
    """
    if re.fullmatch(r"-?\d[\d,\s]*", v or ""):
        return re.sub(r"[,\s]", "", v)
    return v


def _clean_value(v):
    v = v.strip().strip(",")
    # Round 6: a question mark is punctuation, never part of a value.
    v = re.sub(r"[?!]+\s*$", "", v).strip()
    v = re.split(r"\s+in\s+\d{4}\b.*$", v)[0]
    v = re.split(r"\s+since\s+\d{4}\b.*$", v)[0]
    # Round 11: "worked at X from 1933" states the same year; the tail is not
    # part of the value.
    v = re.split(r"\s+from\s+\d{4}\b.*$", v)[0]
    v = re.split(r",?\s+and\s+(?:previously|formerly|later)\b.*$", v)[0]
    return _norm_number(v.strip().rstrip(",").strip())


# Round 6: a negated sentence is not a fact. "Ada Lovelace did not work at
# Google" must never become employer=Google, so the sentence is skipped and
# counted (`negations`) instead of stored. A negative claim has no stored
# representation, so skipping it is the honest answer.
_NEGATION_RE = re.compile(r"(?:n't\b|\bnot\b|\bnever\b|\bno\s+longer\b|\bneither\b|\bnor\b)",
                          re.IGNORECASE)


def _is_negated(sentence):
    return bool(_NEGATION_RE.search(sentence))


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
MAX_REPORTED_UNMATCHED = 50


_COREF_PRONOUNS = {"he", "she", "they", "it"}


def _entity_candidates(raw, plural=None):
    """Every entity a subject names: "Lyon, Nice and Marseille" is three.

    A list in the subject expands, so a list never becomes one entity
    (round-11 review). A comma is a list by itself. Without a comma, "and"
    separates names only when the sentence's verb is plural ("are", "were",
    "have"): "Lyon and Nice are in France" is two places, while "Barnes and
    Noble was founded in 1893" keeps one name (round-13 review). When the
    agreement is unknown the name stays whole, so nothing is guessed.
    """
    raw = str(raw).strip().strip(",")
    if "," not in raw:
        if plural is True and re.search(r"\s+and\s+", raw):
            parts = [p.strip() for p in re.split(r"\s+and\s+", raw) if p.strip()]
        else:
            return [_clean_entity(raw)]
    else:
        parts = [p.strip() for p in re.split(r",\s*(?:and\s+)?|\s+and\s+", raw) if p.strip()]
    out = []
    for p in parts:
        cand = _clean_entity(p)
        if not cand or not any(t[:1].isupper() for t in cand.split()):
            continue
        if is_pronoun_subject(cand) or cand in out:
            continue
        out.append(cand)
    return out or [_clean_entity(raw)]


def _and_clauses(s):
    """"X was born in London and died in Wilmslow" offers one split.

    A split is offered only where the text after "and" starts with a lower-case
    word (a verb), so a list of names ("Lyon, Nice and Marseille") and a person
    pair ("Ada Lovelace and Charles Babbage") are never split (round 11).
    """
    out = []
    for m in re.finditer(r"\s+and\s+", s):
        head, tail = s[:m.start()].strip(), s[m.end():].strip()
        if head and tail and tail.split()[0][:1].islower():
            out.append((head, tail))
    return out


def _match_sentence(sentence, _depth=0):
    """-> list of (entity, attribute, value) rows for one sentence, or None.

    Usually one row. A written-out date of birth gives two: `dob` (the year,
    the lattice's year code) and `birthdate` (the date exactly as written),
    so no part of the user's text is thrown away. A birth or death that names
    both a place and a year also gives two rows (round-5 review).
    A trailing period is optional (pasted notes often omit it).

    Round 11: a subject list gives one row per entity, and two relations in one
    sentence ("was born in London and died in Wilmslow") give both rows."""
    s = sentence.strip().rstrip(".")
    if not s or s.endswith("?"):
        return None  # a question is not a fact (round-6 review)
    if _depth == 0 and " and " in s:
        # second clause keeps the subject named in the first: "X was born in
        # London and died in Wilmslow" states two facts about X
        for head, tail in _and_clauses(s):
            head_rows = _match_sentence(head, 1)
            if not head_rows:
                continue
            subjects = []
            for ent, _a, _v in head_rows:
                if ent not in subjects:
                    subjects.append(ent)
            if len(subjects) != 1:
                continue
            tail_rows = _match_sentence(subjects[0] + " " + tail, 1)
            if tail_rows:
                return list(head_rows) + list(tail_rows)
    for pat, attr in TEXT_PATTERNS:
        m = re.match(pat, s)
        if not m:
            continue
        a = str(attr or m.group("a")).strip().lower()
        v = _clean_value(m.group("v"))
        if not v:
            continue
        # Round 13: the verb tells a list from a name. A plural verb
        # (are / were / have) after an "and" subject means several subjects;
        # a singular verb (is / was / has) means one name. Look right after the
        # subject first, then in the whole sentence, because a greedy subject
        # capture can swallow the verb ("Paris and Lyon were founded in 1800").
        plural = None
        for text in (s[m.end("e"):], s):
            vm = re.search(r"\b(are|were|have|is|was|has)\b", text)
            if vm:
                plural = vm.group(1) in {"are", "were", "have"}
                break
        if plural and a in ("headquarters", "employer"):
            # Round 14: a company name holds "and" (Procter and Gamble, Barnes
            # and Noble). A headquarters or employer sentence never splits its
            # subject, even with a plural verb, so the fact is stored and the
            # name stays one entity. A list of two companies in such a sentence
            # is stored as one name: a miss, never a wrong fact.
            plural = False
        ents = [e for e in _entity_candidates(m.group("e"), plural)
                if e and e.lower() not in {"the", "a", "an"}]
        if not ents:
            continue
        if a == "is_in":
            # a country only when the object really is one, never a guess
            if _is_country(v):
                # "Lyon is located in France" states two true facts: the place
                # and the country. Both are stored, so either question answers
                # (round-11 review: the list line stored nothing).
                return ([(e, "country", v) for e in ents]
                        + [(e, "located_in", v) for e in ents])
            return [(e, "located_in", v) for e in ents]
        if a in ("dob_on", "dod_on"):
            written = m.group("v").strip()
            ym = re.search(r"\d{4}", written) or re.search(r"\d{3}", written)
            if not ym:
                continue  # a date with no year is not a date of birth/death
            if a == "dob_on":
                year = str(int(ym.group(0)))
                return ([(e, "dob", year) for e in ents]
                        + [(e, "birthdate", written) for e in ents])
            return [(e, "dod", written) for e in ents]
        if a in ("birthplace", "deathplace"):
            # "was born in 1867" is a birth year, not a place; "born in Paris
            # in 1815" is both a place and a year. Keep every fact stated.
            year, place = _place_and_year(m.group("v"))
            place = _clean_value(place) if place else None
            out = []
            for e in ents:
                if place:
                    out.append((e, a, place))
                if year:
                    out.append((e, "dob" if a == "birthplace" else "dod", str(int(year))))
            if out:
                return out
            continue
        if a in ("dob", "dod") and not re.fullmatch(r"-?\d{1,5}", v):
            continue
        if a == "occupation":
            # guard the loose is-a pattern: occupation values are short
            # common-noun phrases ("teacher"), not proper descriptions
            # ("famous landmark in Paris")
            vtoks = v.split()
            if len(vtoks) > 4 or any(t[:1].isupper() and not t.isupper() for t in vtoks[1:]):
                continue
        return [(e, a, v) for e in ents]
    return None


_MD_HEADING = re.compile(r"#{1,6}\s")
_MD_BULLET = re.compile(r"(?:[-*+]|\d{1,2}[.)])\s+")
_MD_URL = re.compile(r"(?:https?://|www\.)", re.I)
_MD_CODE = re.compile(r"^[A-Za-z_][\w.]*\s*\(.*\)\s*$")


def document_lines(text):
    """Split a document into content lines and skip the markdown blocks.

    -> (lines, skipped_blocks, kinds), where lines is [(lineno, text, para)].
    A heading, a code fence and its body, a table row and a line that carries a
    URL are not read as sentences; each is counted, so a report can say what it
    skipped instead of losing it silently. The marker of a bullet or a numbered
    item is stripped, so the sentence under it is read like any other line.
    A blank line still ends the paragraph (round-14 review).
    """
    lines, kinds = [], defaultdict(int)
    para, fence = 0, False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        ln = raw.strip()
        if not ln:
            para += 1
            continue
        if ln.startswith("```") or ln.startswith("~~~"):
            fence = not fence
            kinds["code_fence"] += 1
            para += 1
            continue
        if fence:
            kinds["code"] += 1
            continue
        if _MD_HEADING.match(ln):
            kinds["heading"] += 1
            continue
        if ln.startswith("|") or ln.endswith("|"):
            kinds["table_row"] += 1
            continue
        if _MD_CODE.match(ln):
            # a bare call line is code a fence did not cover, not a claim
            kinds["code"] += 1
            continue
        if _MD_URL.search(ln):
            kinds["url"] += 1
            continue
        m = _MD_BULLET.match(ln)
        if m:
            ln = ln[m.end():].strip()
            if not ln:
                continue
        lines.append((lineno, ln, para))
    return lines, sum(kinds.values()), dict(kinds)


def extract_text_facts(text, resolve_pronouns=False):
    """Pattern-based prose extraction. Returns (rows, stats).

    stats reports the honest accounting (lines / matched / unmatched) plus
    `unmatched_lines`: the line number and text of every line that produced
    no fact, so a user can fix that line instead of guessing why it vanished.
    An `entity | attribute | value` line is taken as a literal triple.

    A question line, a negated sentence, a hedged claim and a pronoun subject
    never become a fact (rounds 6 and 10): each is skipped, counted in
    `questions` / `negations` / `hedged` / `pronouns` and listed in
    `unmatched_lines` with a `reason`, so nothing is silent.

    `resolve_pronouns` is off by default and changes nothing when it is off.
    When it is on, a sentence that starts with he / she / they / it takes the
    single subject of the sentence before it in the SAME paragraph; the fact is
    marked `coref` (naming the antecedent) and counted in `coref`. A paragraph
    break, or two possible subjects, means no guess: the line is skipped and
    counted in `pronouns` as before (round-11 review).
    """
    rows, matched = [], 0
    questions = negations = hedged = pronouns = coref = skipped_nonfacts = 0
    lines, skipped_blocks, skipped_kinds = document_lines(text)
    unmatched_lines = []
    prev_subject, prev_para = None, None
    for lineno, ln, ln_para in lines:
        if ln_para != prev_para:
            # never resolve a pronoun across a paragraph break
            prev_subject = None
            prev_para = ln_para
        if " | " in ln:
            prev_subject = None
            parts = [x.strip() for x in ln.split(" | ")]
            if len(parts) == 3 and all(parts):
                rows.append({"entity": parts[0], "attribute": parts[1], "value": parts[2]})
                matched += 1
                continue
            unmatched_lines.append({"line": lineno, "text": ln, "reason": "bad-triple"})
            continue
        # round 10: one hedge anywhere in the line and nothing is stored, so no
        # hedge word can leak into an entity name ("Some", "Perhaps Lyon").
        # A hedge wins over pronoun resolution too (round 11).
        if is_hedged(ln):
            hedged += 1
            skipped_nonfacts += 1
            prev_subject = None
            unmatched_lines.append({"line": lineno, "text": ln, "reason": "hedged"})
            continue
        hit = False
        only_skipped, skipped_kind = True, None
        for sentence in _SENTENCE_SPLIT.split(ln):
            if not sentence.strip():
                continue
            if sentence.strip().endswith("?"):
                questions += 1
                skipped_kind = "question"
                prev_subject = None
                continue
            if _is_negated(sentence):
                negations += 1
                skipped_kind = "negated"
                prev_subject = None
                continue
            got = _match_sentence(sentence)
            if got and all(is_pronoun_subject(g[0]) for g in got):
                # "She worked for Microsoft" names no entity. With
                # --resolve-pronouns it attaches to the one subject of the
                # sentence before it in the paragraph; otherwise the caller
                # must resolve the pronoun, so the sentence is skipped.
                antecedent = None
                if resolve_pronouns and str(got[0][0]).strip().strip(".,!?").lower() in _COREF_PRONOUNS:
                    antecedent = prev_subject
                if antecedent:
                    for _ent, a, v in got:
                        rows.append({"entity": antecedent, "attribute": a, "value": v,
                                     "coref": antecedent})
                    coref += len(got)
                    hit = True
                    only_skipped = False
                    prev_subject = antecedent
                    continue
                pronouns += 1
                skipped_kind = "pronoun"
                prev_subject = None
                continue
            only_skipped = False
            if got:
                ents = []
                for ent, a, v in got:
                    rows.append({"entity": ent, "attribute": a, "value": v})
                    if ent not in ents:
                        ents.append(ent)
                hit = True
                # one subject is the antecedent for the next sentence; two or
                # more is a guess, so there is none
                prev_subject = ents[0] if len(ents) == 1 else None
            else:
                prev_subject = None
        if hit:
            matched += 1
            continue
        entry = {"line": lineno, "text": ln,
                 "reason": skipped_kind if (only_skipped and skipped_kind) else "no-pattern"}
        if only_skipped and skipped_kind:
            skipped_nonfacts += 1
        unmatched_lines.append(entry)
    shown = unmatched_lines[:MAX_REPORTED_UNMATCHED]
    stats = {"lines": len(lines), "matched": matched, "unmatched": len(lines) - matched,
             "facts": len(rows), "questions": questions, "negations": negations,
             "hedged": hedged, "pronouns": pronouns, "coref": coref,
             "skipped_nonfacts": skipped_nonfacts, "skipped_blocks": skipped_blocks,
             "skipped_kinds": skipped_kinds, "unmatched_lines": shown}
    if len(unmatched_lines) > len(shown):
        stats["unmatched_lines_truncated"] = True
    return rows, stats


def ingest_text_content(text, store, resolve_pronouns=False):
    rows, stats = extract_text_facts(text, resolve_pronouns=resolve_pronouns)
    if not rows:
        if stats["lines"] and stats["skipped_nonfacts"] == stats["lines"]:
            # every line is a question, a negative claim, a hedge or a pronoun
            # subject: the extractor read the input and found nothing to store.
            return {"ok": True, "store": store, "extract": stats, "triples_csv": None,
                    "persons": 0, "facts": 0,
                    "note": "no facts stored: every line is a question, a negative claim, "
                            "a hedged claim or a pronoun subject"}
        raise ValueError("no facts matched the built-in patterns "
                         f"(lines={stats['lines']}, unmatched={stats['unmatched']}); "
                         "use CSV triples ingest for arbitrary facts")
    # round 11: a coref row carries its antecedent; the CSV keeps the plain
    # triple, and the provenance gets one `coref` event per resolved fact, so
    # a query can say where the fact came from.
    coref_facts = [(r["entity"], r["attribute"], r["coref"]) for r in rows if r.get("coref")]
    plain = [{"entity": r["entity"], "attribute": r["attribute"], "value": r["value"]}
             for r in rows]
    triples = os.path.join(store + "_extracted.csv")
    parent = os.path.dirname(os.path.abspath(triples))
    os.makedirs(parent, exist_ok=True)
    with open(triples, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["entity", "attribute", "value"]); w.writeheader(); w.writerows(plain)
    summary = ingest_csv(triples, store)
    for ent, a, antecedent in coref_facts:
        _append_provenance(store, {"ts": _now_iso(), "op": "coref", "entity": ent,
                                   "attribute": a, "antecedent": antecedent,
                                   "coref": antecedent, "source": os.path.basename(triples),
                                   "root_index": 0})
    if coref_facts:
        _invalidate_cache(store)
    return {"ok": True, "store": store, "extract": stats, "triples_csv": triples,
            "persons": summary["persons"], "facts": summary["facts"]}


def ingest_text(text_path, store, resolve_pronouns=False):
    return ingest_text_content(open(text_path, encoding="utf-8-sig").read(), store,
                               resolve_pronouns=resolve_pronouns)


NEGATION_PHRASES = ["no longer", "never worked", "never employed", "does not work",
                    "did not work", "formerly worked", "former employer"]


def query_entity(store, entity, attr, root_index=None):
    entry = _cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    aliases = entry["aliases"]
    try:
        attr = _canonical_attr(man, attr, aliases)
    except ValueError:
        # an attribute the store does not have is "no answer", not an error:
        # return the same abstention shape a missing fact uses, plus close
        # names so a caller can correct itself (round-7 review).
        return {"answered": False, "how": "unknown-attribute", "entity": entity,
                "attribute": attr, "available": list(man["attrs"]),
                "suggestions": _attr_suggestions(man, attr, aliases),
                "aliases": dict(aliases),
                "hint": "use one of available/suggestions; registered aliases are accepted too"}
    ent, how = linker.exact_only(entity)  # typed path: NEVER fuzzy (v10 review)
    if ent is None:
        return {"answered": False, "how": how, "entity": entity, "attribute": attr}
    ai = man["attrs"].index(attr)
    key = (ai << man["ent_bits"]) | int(ent)
    root_id = _resolve_root(man, lat, root_index)
    v = do_lookup(man, lat, ent, attr, root_id=root_id)
    if v is None:
        return {"answered": False, "how": "missing-fact", "entity": linker.names[ent], "attribute": attr}
    if key in entry["ambiguous"]:
        # several values are stored for this fact: never present one of them
        # as "exact" (round-2 review). Same shape as a name collision.
        return {"answered": False, "how": "ambiguous", "entity": linker.names[ent],
                "attribute": attr, "multi_valued": True,
                "warning": "several values are stored for this fact; refusing to pick one"}
    out = {"answered": True, "how": how, "entity": linker.names[ent], "attribute": attr, "value": v}
    prov = _latest_provenance(entry["provenance"], linker.names[ent], attr, root_index)
    if prov: out["provenance"] = prov
    return out


def _contextual_resolve(linker, man, lat, question):
    """Resolve an ambiguous mention using other question tokens: score each
    candidate person by overlap between their stored values and the rest of
    the question. Returns (ent_idx, "contextual") or (None, "ambiguous")."""
    from linkutil import capital_spans as _spans
    candidates = []
    for sp in _spans(question):
        lst = linker.exact_lookup(normalize(sp))
        if len(lst) > 1:
            candidates = list(lst); break
    if not candidates:
        return None, "ambiguous"
    qtoks = set(normalize(question).split())
    scores = []
    for ent in candidates:
        vtoks = set()
        for a in man["attrs"]:
            v = do_lookup(man, lat, ent, a)
            if v: vtoks |= set(normalize(str(v)).split())
        scores.append((len(qtoks & vtoks), ent))
    scores.sort(reverse=True)
    if scores and scores[0][0] > 0 and (len(scores) == 1 or scores[0][0] > scores[1][0]):
        return scores[0][1], "contextual"
    return None, "ambiguous"


def query_text(store, question, root_index=None):
    ql = question.lower()
    if any(ph in ql for ph in NEGATION_PHRASES):
        return {"answered": False, "how": "negation-unsupported", "question": question}
    # a "who has Y = Z" question answers with entities, not with one value
    rev = reverse_from_question(store, question, root_index)
    if rev is not None:
        return rev
    entry = _cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    aliases = entry["aliases"]
    # alias names take part in attribute parsing, then map back to canonical
    link_attrs = list(man["attrs"]) + [a for a in sorted(aliases) if a not in man["attrs"]]
    ent, ai, how = find_entity(question, linker, attrs=link_attrs)
    if ent is None and how == "ambiguous":
        ent2, how2 = _contextual_resolve(linker, man, lat, question)
        if ent2 is not None:
            ent, how = ent2, how2
    if ent is None:
        return {"answered": False, "how": how, "question": question}
    if 0 <= ai < len(link_attrs) and ai >= len(man["attrs"]):
        ai = man["attrs"].index(aliases[link_attrs[ai]])
    if ai < 0 or ai >= len(man["attrs"]):
        # entity-summary fallback: "Tell me about X" / "Who is X?"
        if re.search(r"(tell me about|who is|describe|what is .+ about)", ql):
            facts, _ = _entity_facts(entry, ent, root_index)
            if facts:
                out = {"answered": True, "how": "summary", "link_how": how, "entity": linker.names[ent],
                       "facts": facts, "question": question}
                if how == "fuzzy":
                    out["warning"] = "fuzzy entity match — verify the entity is correct before trusting this summary"
                    out["fuzzy_link"] = True
                return out
        return {"answered": False, "how": "unknown-attribute", "question": question}
    attr = man["attrs"][ai]
    key = (ai << man["ent_bits"]) | int(ent)
    root_id = _resolve_root(man, lat, root_index)
    v = do_lookup(man, lat, ent, attr, root_id=root_id)
    if v is None:
        return {"answered": False, "how": "missing-fact", "entity": linker.names[ent],
                "attribute": attr, "question": question}
    if key in entry["ambiguous"]:
        return {"answered": False, "how": "ambiguous", "entity": linker.names[ent],
                "attribute": attr, "question": question, "multi_valued": True,
                "warning": "several values are stored for this fact; refusing to pick one"}
    # verification phrasing: "Is it true X works for Y?" -> compare Y to stored value
    if ql.startswith(("is it true", "is ", "does ", "did ")):
        from linkutil import capital_spans as _caps
        ent_norm = normalize(linker.names[ent])
        others = [normalize(sp) for sp in _caps(question) if normalize(sp) != ent_norm]
        if others:
            vnorm = normalize(str(v))
            verified = any(o == vnorm or o in vnorm or vnorm in o for o in others)
            out = {"answered": True, "how": "verify", "link_how": how, "verified": verified,
                   "entity": linker.names[ent], "attribute": attr, "value": v, "question": question}
            if how == "fuzzy":
                out["warning"] = "fuzzy entity match — verify the entity is correct before trusting this value"
                out["fuzzy_link"] = True
            prov = _latest_provenance(entry["provenance"], linker.names[ent], attr, root_index)
            if prov: out["provenance"] = prov
            return out
    out = {"answered": True, "how": how, "entity": linker.names[ent],
           "attribute": attr, "value": v, "question": question}
    if how == "fuzzy":
        out["warning"] = "fuzzy entity match — verify the entity is correct before trusting this value"
        out["fuzzy_link"] = True
    prov = _latest_provenance(entry["provenance"], linker.names[ent], attr, root_index)
    if prov: out["provenance"] = prov
    return out


def _mutate(store, entity, attr, code, expect_present=False, source=None, confidence=None):
    """Locked load-modify-save shared by update/delete. code=-1 deletes.
    With expect_present, a missing fact returns how='missing-fact' unmutated."""
    with _store_lock(store):
        man, lat = load_store(store, writable=True)
        attr = _canonical_attr(man, attr, load_aliases(store))
        linker = load_persisted_linker(store, man)
        ent, how = linker.exact_only(entity)  # writes: exact identity only
        if ent is None:
            return {"how": how}, man, lat, None, None, None
        ai = man["attrs"].index(attr)
        key = (ai << man["ent_bits"]) | int(ent)
        old_value = do_lookup(man, lat, ent, attr)
        if expect_present and old_value is None:
            return {"how": "missing-fact", "entity": linker.names[ent], "attribute": attr,
                    "previous_value": None}, man, lat, ent, attr, key
        nodes_before = lat.n_nodes
        if "roots" not in man or not man["roots"]:
            man["roots"] = [lat.root]
        lat.root = lat.update(lat.root, key, int(code))
        if old_value is None and int(code) >= 0:
            man["n_facts"] = int(man.get("n_facts", 0)) + 1
        lat.save(os.path.join(store, man.get("lattice_file", "lattice.npz")))
        man["roots"].append(lat.root)
        man["nodes"] = lat.n_nodes
        _write_manifest(store, man)
        amb = _load_ambiguous(store)
        amb.discard(key)
        np.save(os.path.join(store, "ambiguous.npy.tmp.npy"), np.array(sorted(amb), dtype=np.uint64))
        os.replace(os.path.join(store, "ambiguous.npy.tmp.npy"), os.path.join(store, "ambiguous.npy"))
        result = {"entity": linker.names[ent], "attribute": attr, "how": how,
                  "previous_value": old_value, "nodes_added": lat.n_nodes - nodes_before,
                  "root_index": len(man["roots"]) - 1}
        _append_provenance(store, {"ts": _now_iso(), "op": "delete" if int(code) < 0 else "update",
                                   "entity": linker.names[ent], "attribute": attr,
                                   "value": decode_value(man, attr, code), "previous_value": old_value,
                                   "source": source, "confidence": confidence,
                                   "root_index": len(man["roots"]) - 1})
        _invalidate_cache(store)
        return result, man, lat, ent, attr, key


def update_fact(store, entity, attr, value, create_entity=False, create_attribute=False, source=None, confidence=None):
    man0, _ = load_store(store)
    aliases = load_aliases(store)
    _rebuilt = False
    try:
        attr = _canonical_attr(man0, attr, aliases)
    except ValueError:
        if not create_attribute:
            raise
        _rebuilt = bool(add_attribute(store, attr).get("rebuilt"))
        man0, _ = load_store(store)
        attr = _canonical_attr(man0, attr, aliases)
    if create_entity:
        linker0 = load_persisted_linker(store, man0)
        ent0, how0 = linker0.exact_only(entity)
        if ent0 is None and how0 == "abstain":
            _rebuilt = _rebuilt or bool(add_entity(store, entity).get("rebuilt"))
    if attr == "dob":
        code = _parse_year(value, entity) + int(man0.get("dob_offset", 0))
        result, *_ = _mutate(store, entity, attr, code, source=source, confidence=confidence)
        if "entity" not in result:
            return {"updated": False, "how": result["how"], "entity": entity, "attribute": attr}
        result = {"updated": True, **result}
        result["value"] = str(code)
        if _rebuilt:
            result["rebuilt"] = True; result["history_reset"] = True
        return result
    # vocab handling must happen under the same lock as the mutation;
    # do a first locked pass that resolves/extends vocab, then mutate.
    with _store_lock(store):
        man, lat = load_store(store, writable=True)
        vocab = man["vocab"][attr]
        if value in vocab:
            code = vocab.index(value)
        else:
            code = len(vocab); vocab.append(value)
        man["vocab"][attr] = vocab
        _write_manifest(store, man)
    result, *_ = _mutate(store, entity, attr, code, source=source, confidence=confidence)
    if "entity" not in result:
        return {"updated": False, "how": result["how"], "entity": entity, "attribute": attr}
    result = {"updated": True, **result}
    result["value"] = value
    if _rebuilt:
        result["rebuilt"] = True; result["history_reset"] = True
    return result


def delete_fact(store, entity, attr, source=None):
    result, *_ = _mutate(store, entity, attr, -1, expect_present=True, source=source)
    if result.get("how") == "missing-fact":
        return {"deleted": False, "how": "missing-fact", "entity": result.get("entity", entity), "attribute": result.get("attribute", attr)}
    if "entity" not in result:
        return {"deleted": False, "how": result["how"], "entity": entity, "attribute": attr}
    out = {"deleted": True, "how": result["how"], "entity": result["entity"],
           "attribute": result["attribute"], "previous_value": result.get("previous_value"),
           "nodes_added": result["nodes_added"], "root_index": result.get("root_index")}
    return out



def _store_names(store, man):
    if man.get("index") and fastidx.has_index(store):
        return fastidx.NamesView(store)
    if str(man.get("persons_file", "")).endswith(".npz"):
        d = np.load(os.path.join(store, man["persons_file"]))
        off, blob = d["offsets"].tolist(), d["bytes"]
        return [bytes(blob[off[i]:off[i+1]]).decode("utf-8") for i in range(len(off) - 1)]
    if man.get("format", 1) >= 2:
        names = []
        with open(os.path.join(store, man.get("persons_file", "persons.tsv")), encoding="utf-8") as f:
            for line in f:
                names.append(line.rstrip("\n").split("\t")[0])
        return names
    return list(man.get("persons", []))


def _rebuild_store(store, man, lat, extra_person=None, extra_attr=None):
    """Rebuild the whole store from currently-live facts (latest root) with
    recomputed bit widths. Used when entity/attribute capacity is exceeded.
    Temporal root history resets (documented in the returned summary)."""
    names = _store_names(store, man)
    people = {}
    for idx, name in enumerate(names):
        e = {"name": name}
        for a in man["attrs"]:
            v = do_lookup(man, lat, idx, a)
            if v is not None:
                e[a] = {v}
        people[f"e{idx}"] = e
    if extra_person:
        people[f"e{len(names)}"] = {"name": extra_person}
    attrs = list(man["attrs"]) + ([extra_attr] if extra_attr else [])
    summary = _build_store(people, attrs, store, None, source_csv=man.get("source_csv"),
                           aliases=load_aliases(store))
    summary["rebuilt"] = True
    summary["history_reset"] = True
    return summary


def _latest_root_id(store, man):
    roots = man.get("roots") or []
    if roots:
        return int(roots[-1])
    try:
        return int(np.load(os.path.join(store, man.get("lattice_file", "lattice.npz")))["root"])
    except Exception:
        return 0


def _append_root(man, root_id):
    roots = man.get("roots") or [root_id]
    roots.append(int(root_id))
    man["roots"] = roots


def add_entity(store, name):
    """Append a new entity without recompiling when bit capacity allows;
    rebuild (with reset temporal history) only when capacity is exceeded."""
    name = str(name).strip()
    if not name:
        raise ValueError("entity name must be non-empty")
    with _store_lock(store):
        man = json.load(open(os.path.join(store, "manifest.json"), encoding="utf-8"))
        names = _store_names(store, man)
        norm = normalize(name)
        for i, n in enumerate(names):
            if normalize(n) == norm:
                return {"added": False, "how": "exists", "entity": n, "index": i}
        if len(names) < (1 << int(man["ent_bits"])):
            new_names = names + [name]
            if man.get("index"):
                man["_names"] = new_names  # _write_manifest rewrites names.idx
            elif man.get("format", 1) >= 2:
                _write_linker_files(store, new_names)
                man["format"] = 3; man["persons_file"] = "persons.npz"; man["linker_file"] = "linker.npz"
            else:
                man["persons"] = new_names
            man["n_persons"] = len(new_names)
            _append_root(man, _latest_root_id(store, man))
            _write_manifest(store, man)
            _invalidate_cache(store)
            return {"added": True, "entity": name, "index": len(names), "rebuilt": False}
        man2, lat = load_store(store)
        summary = _rebuild_store(store, man, lat, extra_person=name)
        man3 = json.load(open(os.path.join(store, "manifest.json"), encoding="utf-8"))
        names3 = _store_names(store, man3)
        idx = next((i for i, n in enumerate(names3) if normalize(n) == norm), None)
        return {"added": True, "entity": name, "index": idx, "rebuilt": True, "summary": summary}


def add_attribute(store, attr):
    """Append a new attribute (canonical lowercase) without recompiling when
    the attribute-bit capacity allows; rebuild only when it is exhausted."""
    attr = str(attr).strip().lower()
    if not attr:
        raise ValueError("attribute name must be non-empty")
    with _store_lock(store):
        man = json.load(open(os.path.join(store, "manifest.json"), encoding="utf-8"))
        low = {a.lower(): a for a in man["attrs"]}
        if attr.lower() in low:
            return {"added": False, "how": "exists", "attribute": low[attr.lower()],
                    "index": man["attrs"].index(low[attr.lower()])}
        if len(man["attrs"]) < (1 << int(man["attr_bits"])):
            man["attrs"].append(attr)
            man["vocab"][attr] = []
            if attr == "dob" and "dob_offset" not in man:
                man["dob_offset"] = DOB_OFFSET
            _append_root(man, _latest_root_id(store, man))
            _write_manifest(store, man)
            _invalidate_cache(store)
            return {"added": True, "attribute": attr, "index": len(man["attrs"]) - 1, "rebuilt": False}
        man2, lat = load_store(store)
        summary = _rebuild_store(store, man, lat, extra_attr=attr)
        man3 = json.load(open(os.path.join(store, "manifest.json"), encoding="utf-8"))
        return {"added": True, "attribute": attr, "index": man3["attrs"].index(attr),
                "rebuilt": True, "summary": summary}


def _read_fact_rows(csv_path):
    """Parse wikidata-format, headered triples or headerless three-column CSV
    into (name, attr, value_str) rows. Attribute names are canonicalised to
    lowercase; rows with empty entity/attribute/value are skipped and counted."""
    header, rows_raw = _generic_rows(csv_path)
    fields = set(header)
    out, skipped = [], 0
    def _add(nm, a, v):
        nonlocal skipped
        nm, a, v = str(nm).strip(), str(a).strip().lower(), str(v).strip()
        if not nm or not a or not v:
            skipped += 1
            return
        out.append((nm, a, v))
    if "personLabel" in fields:
        for r in rows_raw:
            nm = r["personLabel"]
            if r.get("birthPlaceLabel"): _add(nm, "birthplace", r["birthPlaceLabel"])
            if r.get("employerLabel"): _add(nm, "employer", r["employerLabel"])
            d = r.get("dob") or ""
            if d[:1].isdigit() or d[:1] == "-": _add(nm, "dob", str(_parse_year(d, nm)))
    elif {"entity", "attribute", "value"} <= fields:
        for r in rows_raw:
            _add(r["entity"], r["attribute"], r["value"])
    else:
        raise ValueError(f"{csv_path}: unrecognised format; expected wikidata_people columns "
                         f"(person,personLabel,...) or generic (entity,attribute,value); got {sorted(fields)}")
    return out, skipped


def merge_csv(store, csv_path, source=None):
    """Bulk-merge facts into an existing store in one locked pass.

    New entities/attributes are appended without recompiling when bit
    capacity allows; if capacity is exceeded the store is rebuilt once
    (temporal history resets, reported in the result). Existing facts are
    overwritten last-wins and counted. One provenance event per merged fact.
    """
    rows, skipped_rows = _read_fact_rows(csv_path)
    with _store_lock(store):
        man, lat = load_store(store, writable=True)
        names = _store_names(store, man)
        name_to_idx = {}
        for i, n in enumerate(names):
            name_to_idx.setdefault(normalize(n), i)
        aliases = load_aliases(store)
        new_entities, new_attrs = [], []
        for nm, a, _v in rows:
            if normalize(nm) not in name_to_idx and nm not in new_entities:
                new_entities.append(nm)
            canon_a = aliases.get(a.lower(), a)
            if canon_a.lower() not in [x.lower() for x in man["attrs"]] and canon_a not in new_attrs \
                    and canon_a.lower() not in [x.lower() for x in new_attrs]:
                new_attrs.append(canon_a)
        final_n = len(names) + len(new_entities)
        final_attrs = list(man["attrs"]) + new_attrs
        if final_n > (1 << int(man["ent_bits"])) or len(final_attrs) > (1 << int(man["attr_bits"])):
            people = {}
            for idx, name in enumerate(names):
                e = {"name": name}
                for a in man["attrs"]:
                    v = do_lookup(man, lat, idx, a)
                    if v is not None: e[a] = {v}
                people[f"e{idx}"] = e
            name_key = {}
            for k, e in people.items():
                name_key.setdefault(normalize(e["name"]), k)
            overwritten = 0
            for nm, a, v in rows:
                nk = normalize(nm)
                k = name_key.get(nk)
                if k is None:
                    k = f"m:{nk}"; name_key[nk] = k
                    people[k] = {"name": nm}
                e = people[k]
                if a in e and e[a] and str(next(iter(e[a]))) != str(v):
                    overwritten += 1
                e[a] = {v}
            summary = _build_store(people, final_attrs, store, None, source_csv=man.get("source_csv"))
            _append_provenance(store, {"ts": _now_iso(), "op": "merge", "source": source or csv_path,
                                       "facts": len(rows), "rebuilt": True})
            for nm, a, v in rows:
                _append_provenance(store, {"ts": _now_iso(), "op": "merge", "source": source or csv_path,
                                           "entity": nm, "attribute": a, "value": v, "root_index": 0})
            _invalidate_cache(store)
            return {"merged": True, "facts": len(rows), "skipped_rows": skipped_rows, "new_entities": new_entities,
                    "new_attributes": new_attrs, "overwritten": overwritten, "rebuilt": True, "summary": summary}
        # append path: extend schema in memory, apply updates on the loaded lattice
        for a in new_attrs:
            man["attrs"].append(a); man["vocab"][a] = []
        names = list(names)  # a NamesView over names.idx is read-only
        for nm in new_entities:
            name_to_idx[normalize(nm)] = len(names); names.append(nm)
        amb = _load_ambiguous(store)
        events, overwritten = [], 0
        if "roots" not in man or not man["roots"]:
            man["roots"] = [lat.root]
        for nm, a, v in rows:
            ent = name_to_idx[normalize(nm)]
            canon = _canonical_attr(man, a, aliases)
            ai = man["attrs"].index(canon)
            key = (ai << man["ent_bits"]) | int(ent)
            old = do_lookup(man, lat, ent, canon)
            if old is not None and str(old) != str(v):
                overwritten += 1
            if canon == "dob":
                code = _parse_year(v, nm) + int(man.get("dob_offset", 0))
            else:
                vocab = man["vocab"][canon]
                if v in vocab: code = vocab.index(v)
                else: code = len(vocab); vocab.append(v)
            lat.root = lat.update(lat.root, key, int(code))
            amb.discard(key)
            events.append({"entity": nm, "attribute": canon, "value": v, "previous_value": old})
        man["roots"].append(lat.root)
        man["nodes"] = lat.n_nodes
        man["n_persons"] = len(names)
        man["n_facts"] = int(man.get("n_facts", 0)) + sum(1 for ev in events if ev["previous_value"] is None)
        lat.save(os.path.join(store, man.get("lattice_file", "lattice.npz")))
        if man.get("index"):
            man["_names"] = names  # _write_manifest rewrites names.idx
        elif man.get("format", 1) >= 2:
            _write_linker_files(store, names)
            man["format"] = 3; man["persons_file"] = "persons.npz"; man["linker_file"] = "linker.npz"
        else:
            man["persons"] = names
        np.save(os.path.join(store, "ambiguous.npy.tmp.npy"), np.array(sorted(amb), dtype=np.uint64))
        os.replace(os.path.join(store, "ambiguous.npy.tmp.npy"), os.path.join(store, "ambiguous.npy"))
        _write_manifest(store, man)
        root_index = len(man["roots"]) - 1
        for ev in events:
            _append_provenance(store, {"ts": _now_iso(), "op": "merge", "source": source or csv_path,
                                       "entity": ev["entity"], "attribute": ev["attribute"],
                                       "value": ev["value"], "previous_value": ev["previous_value"],
                                       "root_index": root_index})
        _invalidate_cache(store)
        return {"merged": True, "facts": len(rows), "skipped_rows": skipped_rows, "new_entities": new_entities,
                "new_attributes": new_attrs, "overwritten": overwritten, "rebuilt": False,
                "root_index": root_index}


def store_stats(store):
    entry = _cached_entry(store)
    man, lat = entry["man"], entry["lat"]
    total_b = _store_total_bytes(store)
    return {"store": store, "persons": man.get("n_persons", len(man.get("persons", []))),
            "format": man.get("format", 1), "facts": man["n_facts"],
            "attrs": man["attrs"], "depth": man["depth"], "nodes": lat.n_nodes,
            "bytes_per_fact": man["bytes_per_fact"],
            "lattice_bytes": lat.storage_bytes(),
            "store_bytes_total": total_b,
            "total_bytes_per_fact": round(total_b / max(1, int(man["n_facts"])), 2),
            "ambiguous_facts": (len(entry["ambiguous"])
                                if os.path.exists(os.path.join(store, "ambiguous.npy"))
                                else man.get("ambiguous_facts", 0)),
            "by_attribute": _facts_by_attribute(man, lat),
            "roots": len(man.get("roots", [])),
            "oldest_root_ts": (entry["provenance"][0].get("ts")
                               if entry.get("provenance") else None),
            "name_index": {"file": (fastidx.NAME_FILE if man.get("index")
                                    else man.get("persons_file")),
                           "binary": bool(man.get("index")),
                           "rebuilt_on_open": bool(man.get("_index_built"))},
            "skipped_rows": man.get("skipped_rows", 0),
            "source_csv": man.get("source_csv")}


def list_stores(root):
    if not os.path.isdir(root):
        raise FileNotFoundError(f"no such directory: {root}")
    out = []
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        mpath = os.path.join(path, "manifest.json")
        if os.path.isdir(path) and os.path.exists(mpath):
            try:
                man = json.load(open(mpath, encoding="utf-8"))
                out.append({"path": path, "persons": man.get("n_persons", len(man.get("persons", []))),
                            "facts": man.get("n_facts"), "format": man.get("format", 1),
                            "attrs": man.get("attrs", [])})
            except Exception:
                continue
    return {"root": root, "stores": out}


def compact_store(store, keep_roots=1, dry_run=False):
    """Rewrite the store with only its newest `keep_roots` versions.

    Every update adds a root and no root is ever removed, so a store that is
    written to often keeps growing. Compaction rebuilds the store beside the
    old one, keeps the newest versions (one by default), replays the writes of
    each kept version, and swaps the new store in only when every step worked.
    Answers do not change, tombstones stay dead, the alias map survives, and a
    second run is a no-op (round-13 review).
    """
    try:
        keep = int(keep_roots)
    except (TypeError, ValueError):
        raise ValueError(f"--keep-roots must be a whole number, got {keep_roots!r}")
    if keep < 1:
        raise ValueError("--keep-roots must be at least 1")
    entry = _cached_entry(store)
    man, lat = entry["man"], entry["lat"]
    roots = list(man.get("roots") or [lat.root])
    bytes_before = _store_total_bytes(store)
    if len(roots) <= keep:
        out = {"ok": True, "bytes_before": bytes_before, "bytes_after": bytes_before,
               "roots_before": len(roots), "roots_after": len(roots), "dropped_roots": 0}
        if dry_run:
            out["dry_run"] = True
        return out
    names = _store_names(store, man)
    attrs = list(man["attrs"])
    first_kept = len(roots) - keep
    # the newest version, as a plain map of (entity index, attribute) -> value
    state = {}
    for idx in range(len(names)):
        for a in attrs:
            v = do_lookup(man, lat, idx, a, root_id=roots[-1])
            if v is not None:
                state[(idx, a)] = v
    name_to_idx = {}
    for i, n in enumerate(names):
        name_to_idx.setdefault(normalize(n), i)
    writes = defaultdict(list)
    for ev in _load_provenance(store):
        if ev.get("op") not in ("update", "delete", "merge"):
            continue
        ri, ent, at = ev.get("root_index"), ev.get("entity"), ev.get("attribute")
        if not isinstance(ri, int) or not ent or not at or at not in attrs:
            continue
        idx = name_to_idx.get(normalize(ent))
        if idx is None:
            continue
        writes[ri].append((idx, at, ev.get("value"), ev.get("previous_value")))
    # step back through the write log to the oldest kept version
    for r in range(len(roots) - 1, first_kept, -1):
        for idx, at, _v, prev in reversed(writes.get(r, [])):
            if prev is None:
                state.pop((idx, at), None)
            else:
                state[(idx, at)] = str(prev)
    people = {}
    for idx, name in enumerate(names):
        e = {"name": name}
        for a in attrs:
            if (idx, a) in state:
                e[a] = {state[(idx, a)]}
        people[f"e{idx}"] = e
    tmp = os.path.abspath(store).rstrip("/") + ".compacting"
    old = tmp + ".old"
    if os.path.exists(tmp):
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        _build_store(people, attrs, tmp, None, source_csv=man.get("source_csv"),
                     aliases=load_aliases(store))
        for r in range(first_kept + 1, len(roots)):
            for idx, at, v, _prev in writes.get(r, []):
                if v is None:
                    delete_fact(tmp, names[idx], at, source="compact")
                else:
                    update_fact(tmp, names[idx], at, str(v), source="compact")
        man2, _lat2 = load_store(tmp)
        tmp_roots = list(man2.get("roots") or [])
        if len(tmp_roots) != keep:
            raise ValueError(f"cannot compact {store}: the kept versions did not replay "
                             f"({len(tmp_roots)} roots instead of {keep}); the store is unchanged")
        if dry_run:
            # The rebuild above is real, so `bytes_after` is measured, not
            # estimated. Only the copy beside the store is removed: the store
            # itself is never touched (round-14 review).
            bytes_after = _store_total_bytes(tmp)
            shutil.rmtree(tmp, ignore_errors=True)
            return {"ok": True, "dry_run": True, "store": store,
                    "bytes_before": bytes_before, "bytes_after": bytes_after,
                    "roots_before": len(roots), "roots_after": keep,
                    "dropped_roots": len(roots) - keep}
        kept_events = []
        for ev in _load_provenance(store):
            ri = ev.get("root_index")
            if isinstance(ri, int):
                if ri < first_kept:
                    continue
                ev = dict(ev)
                ev["root_index"] = ri - first_kept
            kept_events.append(ev)
        with open(os.path.join(tmp, "provenance.jsonl"), "w", encoding="utf-8") as f:
            for ev in kept_events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        alias_file = os.path.join(store, "aliases.json")
        if os.path.exists(alias_file):
            shutil.copyfile(alias_file, os.path.join(tmp, "aliases.json"))
        with _store_lock(store):
            target = os.path.abspath(store)
            if os.path.exists(old):
                shutil.rmtree(old, ignore_errors=True)
            os.replace(target, old)
            try:
                os.replace(tmp, target)
            except Exception:
                os.replace(old, target)
                raise
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    _invalidate_cache(store)
    bytes_after = _store_total_bytes(store)
    return {"ok": True, "store": store, "bytes_before": bytes_before,
            "bytes_after": bytes_after, "roots_before": len(roots),
            "roots_after": keep, "dropped_roots": len(roots) - keep}
