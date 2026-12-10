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
import extractors as extractor_registry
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


def _append_provenance_many(store, events):
    """Append many write events in one open: 20k facts, one file handle."""
    if not events:
        return
    with open(os.path.join(store, "provenance.jsonl"), "a", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")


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
        if ev.get("op") not in ("update", "delete", "merge", "coref", "conflict"):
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
        # round 15: which extractor proposed this version, and both values
        # of a conflict, stay visible to a reader of the answer
        if chosen.get("extractor"):
            out["extractor"] = chosen["extractor"]
        if chosen.get("values"):
            out["values"] = list(chosen["values"])
        return out
    for ev in reversed(events):
        if ev.get("op") == "ingest":
            out = {"ts": ev.get("ts"), "op": "ingest", "source": ev.get("source"),
                   "confidence": ev.get("confidence"), "root_index": 0}
            if ev.get("extractor"):
                out["extractor"] = ev["extractor"]
            return out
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
