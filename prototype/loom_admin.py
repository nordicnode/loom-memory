"""Describing a store, listing stores, and compaction.

Split out of `loom_core` in round 15; moved without a behaviour change.
"""
import json, os, shutil
from collections import defaultdict

import numpy as np
import fastidx
import extractors as extractor_registry

from loom_build import _build_store
from loom_gate import _facts_by_extractor
from loom_schema import facts_by_attribute as _facts_by_attribute
from loom_schema import load_aliases
from loom_store import (_append_provenance, _cached_entry, _invalidate_cache,
                        _load_provenance, _store_lock, _store_names,
                        _store_total_bytes, do_lookup, load_store)
from loom_write import delete_fact, update_fact
from linkutil import normalize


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
            "by_extractor": _facts_by_extractor(entry.get("provenance") or []),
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
        writes[ri].append((idx, at, ev.get("value"), ev.get("previous_value"),
                           ev.get("extractor")))
    # step back through the write log to the oldest kept version
    for r in range(len(roots) - 1, first_kept, -1):
        for idx, at, _v, prev, _ex in reversed(writes.get(r, [])):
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
            for idx, at, v, _prev, label in writes.get(r, []):
                # Round 15: a replayed write keeps the extractor that proposed it
                name = str(label or extractor_registry.DEFAULT).split("/")[0]
                if v is None:
                    delete_fact(tmp, names[idx], at, source="compact", extractor=name)
                else:
                    update_fact(tmp, names[idx], at, str(v), source="compact", extractor=name)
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
