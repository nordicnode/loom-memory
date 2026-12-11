"""LOOM store inspection: stats (incl. by_extractor), per-fact
version history (explain), and store listing.

Split out of loom_core (round 16); loom_core re-exports these names.
"""
import json, os

from linkutil import normalize
from loom_store import (_cached_entry, _canonical_attr, _live_codes,
                        _provenance_by_fact, _store_names,
                        _store_total_bytes, do_lookup)


def store_stats(store):
    entry = _cached_entry(store)
    man, lat = entry["man"], entry["lat"]
    total_b = _store_total_bytes(store)
    by_extractor = {}
    names = _store_names(store, man)
    latest_prov, fallback_prov = _provenance_by_fact(entry["provenance"])
    codes = _live_codes(man, lat, len(names))
    # linker.norm is the already-normalised name list (same order);
    # re-normalising 200k names here cost more than the lattice walk.
    norms = entry["linker"].norm if len(getattr(entry["linker"], "norm", [])) == len(names) else None
    attrs_lower = [a.lower() for a in man["attrs"]]
    for idx in range(len(names)):
        nm_n = norms[idx] if norms is not None else normalize(names[idx])
        for ai in range(len(attrs_lower)):
            if codes[ai, idx] < 0:
                continue
            ev = latest_prov.get((nm_n, attrs_lower[ai]))
            if ev is not None and ev.get("extractor"):
                bucket = ev["extractor"]
            elif ev is not None:
                bucket = "unknown"
            elif fallback_prov is not None and fallback_prov.get("extractor"):
                bucket = fallback_prov["extractor"]
            else:
                bucket = "ingest"
            by_extractor[bucket] = by_extractor.get(bucket, 0) + 1
    return {"store": store, "persons": man.get("n_persons", len(man.get("persons", []))),
            "format": man.get("format", 1), "facts": man["n_facts"],
            "attrs": man["attrs"], "depth": man["depth"], "nodes": lat.n_nodes,
            "bytes_per_fact": man["bytes_per_fact"],
            "lattice_bytes": lat.storage_bytes(),
            "store_bytes_total": total_b,
            "total_bytes_per_fact": round(total_b / max(1, int(man["n_facts"])), 2),
            "ambiguous_facts": man["ambiguous_facts"],
            "roots": len(man.get("roots", [])), "skipped_rows": man.get("skipped_rows", 0),
            "source_csv": man.get("source_csv"), "by_extractor": by_extractor}


def explain_fact(store, entity, attr):
    """Version history for one fact, oldest-first, from provenance.jsonl.

    Returns {"entity", "attribute", "value", "ambiguous", "versions"} where
    each version is {"ts", "op", "source", "confidence", "extractor",
    "value", "previous_value", "root_index"}. Conflict events record the
    rejected value without advancing the stored-value chain. Unknown
    entity/attribute abstains like the query path (value None, []).
    """
    entry = _cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    try:
        attr = _canonical_attr(man, attr)
    except ValueError:
        return {"entity": entity, "attribute": attr, "value": None,
                "ambiguous": False, "versions": []}
    ent, _how = linker.exact_only(entity)
    if ent is None:
        return {"entity": entity, "attribute": attr, "value": None,
                "ambiguous": False, "versions": []}
    name = linker.names[ent]
    ai = man["attrs"].index(attr)
    key = (ai << man["ent_bits"]) | int(ent)
    versions = []
    prev = None
    for ev in entry["provenance"]:
        if ev.get("op") not in ("update", "delete", "merge", "ingest-triples",
                                "ingest-triples-conflict"):
            continue
        if ev.get("entity") != name or ev.get("attribute") != attr:
            continue
        if ev.get("op") == "ingest-triples-conflict":
            versions.append({"ts": ev.get("ts"), "op": ev.get("op"),
                             "source": ev.get("source"),
                             "confidence": ev.get("confidence"),
                             "extractor": ev.get("extractor"),
                             "value": ev.get("value"), "previous_value": prev,
                             "root_index": ev.get("root_index")})
            continue
        versions.append({"ts": ev.get("ts"), "op": ev.get("op"),
                         "source": ev.get("source"),
                         "confidence": ev.get("confidence"),
                         "extractor": ev.get("extractor"),
                         "value": ev.get("value"), "previous_value": prev,
                         "root_index": ev.get("root_index")})
        prev = ev.get("value")
    ing = next((ev for ev in entry["provenance"] if ev.get("op") == "ingest"), None)
    cur = do_lookup(man, lat, ent, attr)
    if ing is not None and (not versions or versions[0]["op"] not in ("ingest", "ingest-triples")):
        base_val = versions[0]["previous_value"] if versions else cur
        if versions and versions[0]["previous_value"] is not None:
            base_val = versions[0]["previous_value"]
        versions.insert(0, {"ts": ing.get("ts"), "op": "ingest",
                            "source": ing.get("source"),
                            "confidence": ing.get("confidence"),
                            "extractor": ing.get("extractor"),
                            "value": base_val, "previous_value": None,
                            "root_index": 0})
        # Re-chain: first real version now follows the ingest baseline.
        if len(versions) > 1 and versions[1]["op"] != "ingest-triples-conflict":
            versions[1]["previous_value"] = base_val
    return {"entity": name, "attribute": attr, "value": cur,
            "ambiguous": key in entry["ambiguous"], "versions": versions}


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
