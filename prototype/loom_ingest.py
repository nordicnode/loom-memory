"""LOOM prose/candidate ingest: grammar text ingest (fresh build or
merge into an existing store) and gate-validated candidate ingest
(ingest_triples: never overwrites a proven value, conflicts are
recorded and mark the fact multi_valued).

Split out of loom_core (round 16); loom_core re-exports these names.
"""
import csv, os, tempfile

import numpy as np
from linkutil import normalize
from loom_build import _build_store, _parse_year, ingest_csv
from loom_prose import extract_text_facts
from loom_store import (DOB_OFFSET, _append_provenance, _canonical_attr,
                        _invalidate_cache, _load_ambiguous, _now_iso,
                        _people_from_live, _store_lock, _store_names,
                        _write_linker_files, _write_manifest, do_lookup,
                        load_store)
from loom_write import merge_csv


def ingest_text_content(text, store, merge=False):
    """Ingest prose facts. By default this builds a FRESH store (replacing
    any existing one at `store`, as the CLI has always done). With
    merge=True and an existing store, facts are merged in instead --
    the web UI's "add facts" path, where replacing would silently
    delete everything already in the library."""
    rows, stats = extract_text_facts(text)
    if not rows:
        raise ValueError("no facts matched the built-in patterns "
                         f"(stats={stats}); use CSV triples ingest for arbitrary facts")
    if merge and os.path.exists(os.path.join(store, "manifest.json")):
        fd, tmp = tempfile.mkstemp(suffix=".csv", prefix="loom_text_")
        try:
            with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["entity", "attribute", "value"])
                w.writeheader(); w.writerows(rows)
            summary = merge_csv(store, tmp, extractor="grammar")
        finally:
            try: os.unlink(tmp)
            except OSError: pass
        man_now, _ = load_store(store)
        return {"ok": True, "store": store, "extract": stats, "triples_csv": None,
                "persons": man_now.get("n_persons"), "facts": summary["facts"],
                "merged": True, "overwritten": summary.get("overwritten", 0)}
    triples = os.path.join(store + "_extracted.csv")
    parent = os.path.dirname(os.path.abspath(triples))
    os.makedirs(parent, exist_ok=True)
    with open(triples, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["entity", "attribute", "value"]); w.writeheader(); w.writerows(rows)
    summary = ingest_csv(triples, store)
    return {"ok": True, "store": store, "extract": stats, "triples_csv": triples,
            "persons": summary["persons"], "facts": summary["facts"]}


def ingest_text(text_path, store):
    return ingest_text_content(open(text_path, encoding="utf-8-sig").read(), store)


def _gate_candidates(text, candidates, known_attrs, threshold):
    """Gate validation. Returns (accepted, rejected) with rejection
    indices referring to the original candidate list. With source text,
    validation is delegated to loom_gate. Without source text (legacy
    triples mode), quoteless candidates are checked for missing fields,
    unknown attributes and confidence, and quote-carrying candidates
    reject as quote-not-in-text (unverifiable). Sequence candidates
    (entity, attribute, value[, quote[, confidence]]) normalise to
    dicts; anything else rejects as missing-field."""
    loom_gate = None
    try:
        import loom_gate as _lg
        loom_gate = _lg
    except Exception:
        loom_gate = None
    # NOTE: known_attrs must never be dropped because some candidate in
    # the batch has a bad quote -- an earlier version did exactly that,
    # silently disabling the unknown-attribute check for the whole
    # batch whenever its first known-attribute candidate quoted text
    # that was not in the source. Each candidate is judged on its own.
    has_text = isinstance(text, str) and bool(text)
    accepted, rejected, norm = [], [], []
    for i, c in enumerate(candidates or []):
        if isinstance(c, dict):
            norm.append(c)
        elif isinstance(c, (list, tuple)) and len(c) >= 3:
            norm.append({"entity": c[0], "attribute": c[1], "value": c[2],
                         "quote": c[3] if len(c) > 3 else None,
                         "confidence": c[4] if len(c) > 4 else None})
        else:
            rejected.append({"index": i, "reason": "missing-field",
                             "detail": "candidate is not an object"})
            norm.append(None)
    if loom_gate is not None and has_text:
        idxs = [i for i, c in enumerate(norm) if c is not None]
        res = loom_gate.validate_candidates(
            text, [norm[i] for i in idxs], known_attrs=known_attrs,
            threshold=threshold)
        sub = {r["index"]: r for r in res["rejected"]}
        for j, orig_i in enumerate(idxs):
            if j in sub:
                rejected.append({"index": orig_i, "reason": sub[j].get("reason"),
                                 "detail": sub[j].get("detail")})
        ok_flags = {idxs[j] for j in range(len(idxs)) if j not in sub}
        for i, c in enumerate(norm):
            if c is not None and i in ok_flags:
                accepted.append(c)
        rejected.sort(key=lambda r: r["index"])
        return accepted, rejected
    if loom_gate is not None and not has_text:
        # Legacy triples mode: no source text was supplied, so quotes
        # cannot be verified. Candidates carrying a quote reject as
        # quote-not-in-text; quoteless (entity, attribute, value)
        # candidates are still checked for missing fields, unknown
        # attributes (when known) and confidence.
        thr = 0.5 if threshold is None else threshold
        known_lower = {str(x).lower() for x in known_attrs} if known_attrs is not None else None
        for i, c in enumerate(norm):
            if c is None:
                continue
            missing = [k for k in ("entity", "attribute", "value")
                       if c.get(k) is None or (isinstance(c.get(k), str) and not c.get(k).strip())]
            if missing:
                rejected.append({"index": i, "reason": "missing-field",
                                 "detail": "missing field(s): " + ", ".join(missing)})
                continue
            if c.get("quote") is not None:
                rejected.append({"index": i, "reason": "quote-not-in-text",
                                 "detail": "quote cannot be verified: no source text supplied"})
                continue
            if known_lower is not None and str(c["attribute"]).strip().lower() not in known_lower:
                hint = ", ".join(sorted(str(x) for x in known_attrs))
                rejected.append({"index": i, "reason": "unknown-attribute",
                                 "detail": "unknown attribute %r; known attributes: %s"
                                           % (c["attribute"], hint)})
                continue
            conf = c.get("confidence")
            try:
                conf_f = 1.0 if conf is None else float(conf)
            except (TypeError, ValueError):
                rejected.append({"index": i, "reason": "low-confidence",
                                 "detail": "invalid confidence %r" % (conf,)})
                continue
            if conf_f < thr:
                rejected.append({"index": i, "reason": "low-confidence",
                                 "detail": "confidence %s below threshold %s" % (conf_f, thr)})
                continue
            accepted.append(c)
        rejected.sort(key=lambda r: r["index"])
        return accepted, rejected
    for i, c in enumerate(norm):
        if c is None:
            continue
        req = ("entity", "attribute", "value", "quote") if has_text else ("entity", "attribute", "value")
        missing = [k for k in req if c.get(k) is None]
        if missing:
            rejected.append({"index": i, "reason": "missing-field",
                             "detail": "missing field(s): " + ", ".join(missing)})
            continue
        text_a = text if isinstance(text, str) else ""
        q = c.get("quote")
        if q is not None and str(q) not in text_a:
            rejected.append({"index": i, "reason": "quote-not-in-text",
                             "detail": "quote is not an exact substring of text"})
        else:
            accepted.append(c)
    return accepted, rejected


def ingest_triples(store, text=None, candidates=None, extractor="grammar", threshold=0.5, source=None):
    """Gate-validated ingest of extractor candidates into a store.

    Each candidate is validated against the source text via loom_gate
    (known attributes from the existing store, else None). Accepted
    facts never overwrite a different existing value: same-value facts
    are duplicates, different-value facts are conflicts that mark the
    fact ambiguous. Provenance carries extractor, quote, confidence."""
    if candidates is None and isinstance(text, (list, tuple)):
        candidates, text = text, ""
    if isinstance(text, (list, tuple)) and candidates is not None and not isinstance(candidates, (list, tuple)):
        text, candidates = candidates, text
    store_exists = os.path.exists(os.path.join(store, "manifest.json"))
    known_attrs = None
    if store_exists:
        try:
            man0, _lat0 = load_store(store)
            known_attrs = list(man0["attrs"])
        except Exception:
            known_attrs = None
    accepted_c, rejected = _gate_candidates(text, candidates, known_attrs, threshold)
    n_accepted = len(accepted_c)
    if not accepted_c and not store_exists:
        raise ValueError("ingest_triples: no accepted candidates and no existing store")
    base = {"ok": True, "store": store, "extractor": extractor,
            "accepted": n_accepted, "rejected": rejected, "stored": 0,
            "skipped_duplicates": 0, "skipped_conflicts": 0,
            "new_entities": [], "new_attributes": [], "facts": 0,
            "root_index": None, "rebuilt": False}
    if not accepted_c:
        try:
            man0, _ = load_store(store)
            base["facts"] = int(man0.get("n_facts", 0))
        except Exception:
            pass
        return base
    rows = [{"entity": str(c.get("entity")).strip(),
             "attribute": str(c.get("attribute")).strip().lower(),
             "value": str(c.get("value")).strip(),
             "quote": c.get("quote"), "confidence": c.get("confidence")}
            for c in accepted_c]
    if not store_exists:
        people, attrs, seen, stored_rows = {}, [], {}, []
        skipped_dup = skipped_conf = 0
        for r in rows:
            k = (r["entity"], r["attribute"])
            if k in seen:
                if seen[k] == r["value"]:
                    skipped_dup += 1
                else:
                    skipped_conf += 1
                continue
            seen[k] = r["value"]
            stored_rows.append(r)
            people.setdefault(r["entity"], {"name": r["entity"]})
            people[r["entity"]].setdefault(r["attribute"], set()).add(r["value"])
            if r["attribute"] not in attrs:
                attrs.append(r["attribute"])
        if not stored_rows:
            raise ValueError("ingest_triples: no accepted candidates and no existing store")
        summary = _build_store(people, attrs, store, None, source_csv=None)
        for r in stored_rows:
            _append_provenance(store, {"ts": _now_iso(), "op": "ingest-triples",
                                       "entity": r["entity"], "attribute": r["attribute"],
                                       "value": r["value"], "previous_value": None,
                                       "source": source, "confidence": r["confidence"],
                                       "extractor": extractor, "quote": r["quote"],
                                       "root_index": 0})
        _invalidate_cache(store)
        base.update({"stored": len(stored_rows), "skipped_duplicates": skipped_dup,
                     "skipped_conflicts": skipped_conf,
                     "new_entities": sorted({r["entity"] for r in stored_rows}),
                     "new_attributes": attrs, "facts": int(summary["facts"]),
                     "root_index": 0, "rebuilt": False})
        return base
    with _store_lock(store):
        man, lat = load_store(store, writable=True)
        names = _store_names(store, man)
        name_to_idx = {}
        for i, n in enumerate(names):
            name_to_idx.setdefault(normalize(n), i)
        known_lower = {a.lower(): a for a in man["attrs"]}
        new_entities, new_attrs = [], []
        for r in rows:
            if normalize(r["entity"]) not in name_to_idx and r["entity"] not in new_entities:
                new_entities.append(r["entity"])
            if r["attribute"] not in known_lower and r["attribute"] not in new_attrs:
                new_attrs.append(r["attribute"])
        final_n = len(names) + len(new_entities)
        final_attrs = list(man["attrs"]) + new_attrs
        dob_offset = int(man.get("dob_offset", DOB_OFFSET))
        if final_n > (1 << int(man["ent_bits"])) or len(final_attrs) > (1 << int(man["attr_bits"])):
            people = _people_from_live(man, lat, names)
            name_key = {}
            for k, e in people.items():
                name_key.setdefault(normalize(e["name"]), k)
            stored_rows, conflict_rows, added_entities = [], [], []
            skipped_dup = skipped_conf = 0
            for r in rows:
                nk = normalize(r["entity"])
                k = name_key.get(nk)
                if k is None:
                    k = "t:" + nk; name_key[nk] = k
                    people[k] = {"name": r["entity"]}; added_entities.append(r["entity"])
                e = people[k]
                a = r["attribute"]
                if a in e and e[a]:
                    if str(next(iter(e[a]))) == r["value"]:
                        skipped_dup += 1
                    else:
                        skipped_conf += 1
                        conflict_rows.append(r)
                    continue
                e[a] = {r["value"]}
                stored_rows.append(r)
            summary = _build_store(people, final_attrs, store, None, source_csv=man.get("source_csv"))
            for r in stored_rows:
                _append_provenance(store, {"ts": _now_iso(), "op": "ingest-triples",
                                           "entity": r["entity"], "attribute": r["attribute"],
                                           "value": r["value"], "previous_value": None,
                                           "source": source, "confidence": r["confidence"],
                                           "extractor": extractor, "quote": r["quote"],
                                           "root_index": 0})
            for r in conflict_rows:
                _append_provenance(store, {"ts": _now_iso(), "op": "ingest-triples-conflict",
                                           "entity": r["entity"], "attribute": r["attribute"],
                                           "value": r["value"], "previous_value": None,
                                           "source": source, "confidence": r["confidence"],
                                           "extractor": extractor, "quote": r["quote"],
                                           "root_index": 0})
            _invalidate_cache(store)
            man2 = json.load(open(os.path.join(store, "manifest.json"), encoding="utf-8"))
            return {"ok": True, "store": store, "extractor": extractor,
                    "accepted": n_accepted, "rejected": rejected,
                    "stored": len(stored_rows), "skipped_duplicates": skipped_dup,
                    "skipped_conflicts": skipped_conf, "new_entities": added_entities,
                    "new_attributes": new_attrs, "facts": int(man2.get("n_facts", 0)),
                    "root_index": 0, "rebuilt": True}
        for a in new_attrs:
            man["attrs"].append(a); man["vocab"][a] = []
            if a == "dob" and "dob_offset" not in man:
                man["dob_offset"] = DOB_OFFSET; dob_offset = DOB_OFFSET
        for nm in new_entities:
            name_to_idx[normalize(nm)] = len(names); names.append(nm)
        amb = _load_ambiguous(store)
        events, stored_rows = [], []
        skipped_dup = skipped_conf = 0
        pending = {}
        if "roots" not in man or not man["roots"]:
            man["roots"] = [lat.root]
        for r in rows:
            ent = name_to_idx[normalize(r["entity"])]
            canon = _canonical_attr(man, r["attribute"])
            ai = man["attrs"].index(canon)
            key = (ai << man["ent_bits"]) | int(ent)
            pend = pending.get(key)
            if pend is not None:
                if pend["value"] == r["value"]:
                    skipped_dup += 1
                else:
                    skipped_conf += 1
                    events.append({"op": "ingest-triples-conflict", "entity": names[ent],
                                   "attribute": canon, "value": r["value"],
                                   "previous_value": pend["value"], "quote": r["quote"],
                                   "confidence": r["confidence"]})
                    amb.add(key)
                continue
            old = do_lookup(man, lat, ent, canon)
            if old is not None:
                if str(old) == r["value"]:
                    skipped_dup += 1
                    continue
                skipped_conf += 1
                events.append({"op": "ingest-triples-conflict", "entity": names[ent],
                               "attribute": canon, "value": r["value"],
                               "previous_value": old, "quote": r["quote"],
                               "confidence": r["confidence"]})
                amb.add(key)
                continue
            if canon == "dob":
                year = _parse_year(r["value"], r["entity"])
                code = year + dob_offset
                stored_value = str(year)
            else:
                vocab = man["vocab"][canon]
                if r["value"] in vocab:
                    code = vocab.index(r["value"])
                else:
                    code = len(vocab); vocab.append(r["value"])
                stored_value = r["value"]
            lat.root = lat.update(lat.root, key, int(code))
            pending[key] = {"value": stored_value}
            stored_rows.append(r)
            events.append({"op": "ingest-triples", "entity": names[ent],
                           "attribute": canon, "value": stored_value,
                           "previous_value": old, "quote": r["quote"],
                           "confidence": r["confidence"]})
        man["roots"].append(lat.root)
        man["nodes"] = lat.n_nodes
        man["n_persons"] = len(names)
        man["n_facts"] = int(man.get("n_facts", 0)) + len(stored_rows)
        lat.save(os.path.join(store, man.get("lattice_file", "lattice.npz")))
        if man.get("format", 1) >= 2:
            _write_linker_files(store, names)
            man["format"] = 3; man["persons_file"] = "persons.npz"; man["linker_file"] = "linker.npz"
        else:
            man["persons"] = names
        np.save(os.path.join(store, "ambiguous.npy.tmp.npy"), np.array(sorted(amb), dtype=np.uint64))
        os.replace(os.path.join(store, "ambiguous.npy.tmp.npy"), os.path.join(store, "ambiguous.npy"))
        _write_manifest(store, man)
        root_index = len(man["roots"]) - 1
        for ev in events:
            _append_provenance(store, {"ts": _now_iso(), "op": ev["op"],
                                       "entity": ev["entity"], "attribute": ev["attribute"],
                                       "value": ev["value"], "previous_value": ev["previous_value"],
                                       "source": source, "confidence": ev["confidence"],
                                       "extractor": extractor, "quote": ev["quote"],
                                       "root_index": root_index})
        _invalidate_cache(store)
        return {"ok": True, "store": store, "extractor": extractor,
                "accepted": n_accepted, "rejected": rejected,
                "stored": len(stored_rows), "skipped_duplicates": skipped_dup,
                "skipped_conflicts": skipped_conf, "new_entities": new_entities,
                "new_attributes": new_attrs, "facts": int(man.get("n_facts", 0)),
                "root_index": root_index, "rebuilt": False}
