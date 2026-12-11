"""Store files, the store lock, the process cache and the write log.

Split out of `loom_core` in round 15; the code is the round-14 code plus the
round-15 provenance fields, moved without a behaviour change. `loom_core`
re-exports every name here, so nothing else in the repo imports this module
directly.
"""
import fcntl, json, os, re, threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone

import numpy as np
import fastidx
from loom import Lattice
from linkutil import build_csr, load_persisted_linker, normalize, trigrams
from loom_schema import load_aliases


_LOCK_HELD = {}
_LOCK_FDS = {}
_LOCKS_GUARD = threading.Lock()
_LOCKS = {}
_CACHE_LOCK = threading.Lock()


def _thread_lock(key):
    with _LOCKS_GUARD:
        lk = _LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _LOCKS[key] = lk
        return lk


@contextmanager
def _store_lock(store):
    """Exclusive writer lock serialising update/delete/ingest saves.

    Two layers: a per-store threading.RLock serialises threads in this
    process (the UI server is threaded -- a bare _LOCK_HELD counter let
    a second thread "reenter" a lock it never owned and race the
    load-modify-save), and an flock on .lock serialises processes.
    Reentrant for the owning thread (rebuild paths nest locks). The
    depth counter and fd are only touched while holding the RLock, so
    they need no further synchronisation."""
    key = os.path.realpath(store)
    os.makedirs(store, exist_ok=True)
    rlock = _thread_lock(key)
    rlock.acquire()
    depth = 0
    try:
        depth = _LOCK_HELD.get(key, 0)
        if depth == 0:
            fd = open(os.path.join(store, ".lock"), "a+")
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX)
            except BaseException:
                fd.close()
                raise
            _LOCK_FDS[key] = fd
        _LOCK_HELD[key] = depth + 1
        yield
    finally:
        depth = _LOCK_HELD.get(key, 1) - 1
        if depth <= 0:
            _LOCK_HELD.pop(key, None)
            fd = _LOCK_FDS.pop(key, None)
            if fd is not None:
                try:
                    fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
                finally:
                    fd.close()
        else:
            _LOCK_HELD[key] = depth
        rlock.release()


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
    with _CACHE_LOCK:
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
    with _CACHE_LOCK:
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


def _live_codes(man, lat, n_persons):
    """Value codes for every (attr, person) at the latest root, as an
    (n_attrs, n_persons) int32 matrix from ONE batched lattice walk.
    Bulk callers (rebuilds) use this instead of a Python do_lookup walk
    per fact. Absent facts have code -1."""
    n_attrs = len(man["attrs"])
    if n_attrs == 0 or n_persons == 0:
        return np.zeros((n_attrs, n_persons), dtype=np.int32)
    idx = np.arange(n_persons, dtype=np.uint64)
    keys = np.concatenate(
        [(np.uint64(ai) << np.uint64(man["ent_bits"])) | idx for ai in range(n_attrs)])
    return lat.get_batch(keys).reshape(n_attrs, n_persons)


def _people_from_live(man, lat, names):
    """{e{idx}: {"name": name, attr: {live_value}}} for every stored
    person -- the snapshot rebuild paths start from."""
    codes = _live_codes(man, lat, len(names))
    people = {}
    for idx, name in enumerate(names):
        e = {"name": name}
        for ai, a in enumerate(man["attrs"]):
            code = int(codes[ai, idx])
            if code >= 0:
                e[a] = {decode_value(man, a, code)}
        people[f"e{idx}"] = e
    return people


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
    from loom_build import _build_store    # lazy: loom_build imports this module
    names = _store_names(store, man)
    people = _people_from_live(man, lat, names)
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
