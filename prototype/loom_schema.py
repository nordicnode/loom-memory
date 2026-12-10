"""Round-7 schema helpers for LOOM: attribute aliases, unknown-attribute
suggestions, the history of one fact and batch questions.

They live here so `loom_core.py` stays the lattice and store core. The
functions reach into loom_core lazily (`_core()`), because loom_core imports
this module at load time and a top-level import back would be a cycle.
"""
import difflib, json, os

import numpy as np


def _core():
    import loom_core
    return loom_core


def _alias_path(store):
    return os.path.join(store, "aliases.json")


def load_aliases(store):
    """alias -> canonical attribute, stored with the store (aliases.json).

    The map lives beside the lattice, so it survives every ingest and every
    new process (round-7 review: inconsistent attribute names scattered facts).
    """
    path = _alias_path(store)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}
    m = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(m, dict):
        return {}
    return {str(k).strip().lower(): str(v).strip().lower() for k, v in m.items()}


def _write_aliases(store, aliases):
    os.makedirs(store, exist_ok=True)
    path = _alias_path(store)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"aliases": aliases}, f, indent=2, sort_keys=True)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)


def _aliases_by_attribute(amap):
    out = {}
    for alias, canon in sorted(amap.items()):
        out.setdefault(canon, []).append(alias)
    return out


def register_alias(store, attribute, aliases):
    """Register synonyms for one attribute.

    A clash is a clean error, never a silent overwrite: an alias that already
    belongs to another attribute (or is a stored attribute name) is refused.
    """
    core = _core()
    attr = str(attribute).strip().lower()
    if not attr:
        raise ValueError("attribute name must be non-empty")
    names = [str(a).strip().lower() for a in (aliases or [])]
    names = [a for a in names if a]
    if not names:
        raise ValueError("at least one alias is required")
    with core._store_lock(store):
        amap = load_aliases(store)
        stored = []
        mpath = os.path.join(store, "manifest.json")
        if os.path.exists(mpath):
            with open(mpath, encoding="utf-8") as f:
                stored = [str(a).lower() for a in (json.load(f).get("attrs") or [])]
        added = []
        for a in names:
            if a == attr:
                continue
            owner = amap.get(a)
            if owner and owner != attr:
                raise ValueError(f"alias {a!r} already belongs to attribute {owner!r}; "
                                 "pick another alias")
            if not owner and a in stored and a != attr:
                raise ValueError(f"alias {a!r} is already a stored attribute; pick another alias")
            if amap.get(a) != attr:
                added.append(a)
            amap[a] = attr
        _write_aliases(store, amap)
        core._invalidate_cache(store)
    return {"ok": True, "store": store, "attribute": attr, "added": added,
            "aliases": amap, "by_attribute": _aliases_by_attribute(amap)}


def list_aliases(store):
    """The alias map of a store, as alias -> canonical and canonical -> aliases."""
    amap = load_aliases(store)
    return {"ok": True, "store": store, "aliases": amap,
            "by_attribute": _aliases_by_attribute(amap)}


def suggestions(man, attr, aliases=None, limit=6):
    """Close attribute names for a mistyped attribute, so a caller can fix
    its own question from the answer (round-7 review)."""
    canonical = list(man["attrs"])
    key = str(attr).strip().lower()
    pool = canonical + [a for a in sorted(aliases or {}) if a not in canonical]
    hits = difflib.get_close_matches(key, [p.lower() for p in pool], n=limit, cutoff=0.6)
    if key:
        hits += [p for p in pool if p.lower().startswith(key[:4])]
    out = []
    for name in hits:
        canon = (aliases or {}).get(name.lower(), name)
        if canon in canonical and canon not in out:
            out.append(canon)
    return out[:limit]


def facts_by_attribute(man, lat):
    """Facts stored per attribute at the latest root (one batched walk)."""
    core = _core()
    n = int(man.get("n_persons", 0) or 0)
    if n <= 0:
        return {a: 0 for a in man["attrs"]}
    ents = np.arange(n, dtype=np.uint64)
    ent_bits = int(man["ent_bits"])
    out = {}
    for ai, a in enumerate(man["attrs"]):
        keys = (np.uint64(ai) << np.uint64(ent_bits)) | ents
        try:
            vals = np.atleast_1d(lat.get_batch(keys))
            out[a] = int(np.count_nonzero(np.asarray(vals) >= 0))
        except Exception:
            out[a] = sum(1 for e in range(n) if core.do_lookup(man, lat, e, a) is not None)
    return out


def explain_fact(store, entity, attr, root_index=None):
    """History of one fact, oldest first, one entry per write.

    The first entry is the ingest value read from the root-0 snapshot; then
    every update/delete/merge recorded for that fact. An unknown fact gives an
    empty history, not an error (round-7 review: make provenance usable).
    """
    core = _core()
    entry = core._cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    aliases = entry["aliases"]
    out = {"ok": True, "store": store, "entity": entity, "attribute": attr, "history": []}
    try:
        attr = core._canonical_attr(man, attr, aliases)
    except ValueError:
        out["how"] = "unknown-attribute"
        out["suggestions"] = suggestions(man, out["attribute"], aliases)
        return out
    out["attribute"] = attr
    ent, how = linker.exact_only(entity)
    if ent is None:
        out["how"] = how
        return out
    name = linker.names[ent]
    out["entity"] = name
    history = []
    roots = man.get("roots") or [lat.root]
    first = core.do_lookup(man, lat, ent, attr, root_id=int(roots[0]))
    if first is not None:
        # the root-0 snapshot is the ingest value; the ingest event has the time
        ingest_ts = next((ev.get("ts") for ev in entry["provenance"]
                          if ev.get("op") == "ingest"), None)
        history.append({"op": "ingest", "value": first, "root_index": 0, "ts": ingest_ts})
    for ev in entry["provenance"]:
        if ev.get("op") not in ("update", "delete", "merge"):
            continue
        if ev.get("entity") != name or ev.get("attribute") != attr:
            continue
        item = {"op": ev["op"], "value": ev.get("value"),
                "root_index": ev.get("root_index"), "ts": ev.get("ts")}
        if "previous_value" in ev:
            item["previous_value"] = ev.get("previous_value")
        history.append(item)
    history.sort(key=lambda h: h.get("root_index") if h.get("root_index") is not None else 0)
    out["history"] = history
    out["current_value"] = core.do_lookup(man, lat, ent, attr,
                                         root_id=core._resolve_root(man, lat, root_index))
    return out


def query_text_batch(store, questions):
    """Answer many questions in one process: the store is loaded once."""
    core = _core()
    qs = [str(q) for q in (questions or [])]
    return {"ok": True, "store": store, "count": len(qs),
            "results": [core.query_text(store, q) for q in qs]}
