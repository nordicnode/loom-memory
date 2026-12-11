"""LOOM store infrastructure: locking, the in-process store cache,
manifest/provenance IO, linker-file writing, and value decoding.

Everything here is storage-level: no ingest policy, no query policy.
Split out of loom_core (round 16); loom_core re-exports these names so
existing imports (loom_core._store_names, loom_core.load_store, ...)
keep working unchanged.
"""
import fcntl, json, os, threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone

import numpy as np
from loom import Lattice
from linkutil import build_csr, load_persisted_linker, normalize, trigrams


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
                "linker.json", "linker.npz", "ambiguous.npy", "provenance.jsonl")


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


_PROV_STORED_OPS = ("update", "delete", "merge", "ingest-triples")


def _prov_record(ev):
    return {"ts": ev.get("ts"), "op": ev["op"], "source": ev.get("source"),
            "confidence": ev.get("confidence"), "extractor": ev.get("extractor"),
            "root_index": ev.get("root_index")}


def _latest_provenance(events, entity, attr):
    fallback = None
    for ev in reversed(events):
        if ev.get("op") == "ingest":
            fallback = ev
            break
    ent_n = normalize(str(entity))
    attr_l = str(attr).lower()
    for ev in reversed(events):
        if ev.get("op") in _PROV_STORED_OPS and normalize(str(ev.get("entity") or "")) == ent_n \
                and str(ev.get("attribute") or "").lower() == attr_l:
            return _prov_record(ev)
    if fallback is not None:
        r = _prov_record(fallback); r["op"] = "ingest"; r["root_index"] = 0
        return r
    return None


def _provenance_by_fact(events):
    """{(normalized_entity, attr_lower): latest stored-fact event} plus the
    last bulk-ingest event, built in one pass. Bulk callers (store_stats)
    must use this instead of _latest_provenance per fact, which rescans
    the whole event list for every fact (O(facts x events))."""
    latest, fallback = {}, None
    for ev in events:
        op = ev.get("op")
        if op == "ingest":
            fallback = ev
        elif op in _PROV_STORED_OPS and ev.get("entity") is not None and ev.get("attribute") is not None:
            latest[(normalize(str(ev["entity"])), str(ev["attribute"]).lower())] = ev
    return latest, fallback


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
                 "provenance": _load_provenance(store)}
        if len(_STORE_CACHE) >= 4:
            _STORE_CACHE.pop(next(iter(_STORE_CACHE)))
        _STORE_CACHE[key] = entry
        return entry


def _invalidate_cache(store):
    with _CACHE_LOCK:
        _STORE_CACHE.pop(os.path.realpath(store), None)


def _write_manifest(store, man):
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
        for k in ("depth", "ent_bits", "attrs", "vocab"):
            if k not in man:
                raise ValueError(f"manifest missing required field {k!r}")
        lat = Lattice.load(os.path.join(store, man.get("lattice_file", "lattice.npz")),
                           for_query=not writable)
    except (ValueError, KeyError, OSError, EOFError, Exception) as e:
        if isinstance(e, ValueError) and "corrupt store" in str(e):
            raise
        raise ValueError(f"corrupt store at {store}: {type(e).__name__}: {e}") from e
    return man, lat


def _canonical_attr(man, attr):
    if attr in man["attrs"]:
        return attr
    low = {a.lower(): a for a in man["attrs"]}
    if attr.lower() in low:
        return low[attr.lower()]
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
    Bulk callers (stats, store rebuilds) use this instead of a Python
    do_lookup walk per fact -- on the 200k-person IMDb store that took
    stats from ~4 s of pure CLI time down with the batch walk doing
    the same work in numpy gathers. Absent facts have code -1."""
    n_attrs = len(man["attrs"])
    if n_attrs == 0 or n_persons == 0:
        return np.zeros((n_attrs, n_persons), dtype=np.int32)
    idx = np.arange(n_persons, dtype=np.uint64)
    keys = np.concatenate(
        [(np.uint64(ai) << np.uint64(man["ent_bits"])) | idx for ai in range(n_attrs)])
    return lat.get_batch(keys).reshape(n_attrs, n_persons)


def _people_from_live(man, lat, names):
    """{e{idx}: {"name": name, attr: {live_value}}} for every stored
    person -- the snapshot all rebuild paths start from."""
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
