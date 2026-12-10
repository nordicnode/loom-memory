"""The store side of propose-then-prove: write only what the gate accepted.

Split out of `loom_core` in round 15; moved without a behaviour change.
"""
import json
import os

import numpy as np
import extractors as extractor_registry
from collections import defaultdict

import gate
from loom_build import _build_store
from loom_prose import TEXT_PATTERNS
from loom_schema import load_aliases
from loom_store import (_append_provenance_many, _canonical_attr, _invalidate_cache,
                        _load_ambiguous, _now_iso, _parse_year, _store_lock, _store_names,
                        _write_linker_files, _write_manifest, add_attribute, add_entity,
                        do_lookup, load_store)
from linkutil import normalize


_GRAMMAR_ATTR_EXTRA = {"country", "located_in", "birthdate", "deathplace", "dob", "dod"}


_GRAMMAR_ATTR_MARKERS = {"dob_on", "dod_on", "is_in"}


def grammar_attributes():
    """Every attribute the grammar extractor can produce.

    A store that does not exist yet still has a schema to check a candidate
    against: the relations the grammar knows. That is why `mascot` is rejected
    before the first fact is stored, while `birthplace` is accepted
    (round-15 review).
    """
    attrs = {str(a).lower() for _pat, a in TEXT_PATTERNS if a}
    attrs |= _GRAMMAR_ATTR_EXTRA
    return sorted(attrs - _GRAMMAR_ATTR_MARKERS)


def _facts_by_extractor(events):
    """Live facts per extractor label, from the write log.

    The ingest event is the base: every fact it wrote belongs to its
    extractor. Each later write moves one fact from its previous owner to the
    writer, and a delete removes it. That is exact for a whole store in one
    pass over the log, whatever the number of facts.
    """
    if not events:
        return {}
    base = extractor_registry.label(extractor_registry.DEFAULT)
    counts = defaultdict(int)
    owner = {}
    for ev in events:
        op = ev.get("op")
        label = str(ev.get("extractor") or base)
        if op == "ingest":
            base = label
            counts[label] += int(ev.get("facts") or 0)
        elif op in ("update", "merge", "conflict", "coref"):
            k = (ev.get("entity"), ev.get("attribute"))
            if not k[0] or not k[1]:
                continue
            counts[owner.get(k, base)] -= 1
            owner[k] = label
            counts[label] += 1
        elif op == "delete":
            k = (ev.get("entity"), ev.get("attribute"))
            if not k[0] or not k[1]:
                continue
            counts[owner.pop(k, base)] -= 1
    return {k: v for k, v in sorted(counts.items()) if v > 0}


def ingest_triples(text_path, candidates_path, store, create_attribute=False,
                   extractor=extractor_registry.DEFAULT, min_confidence=0.6):
    """Store only the candidates the source text proves (round 15).

    Each candidate is checked by `gate.check` against the source text, the
    store schema and its own confidence. A rejected candidate is reported with
    its index and reason, and thrown away: it is never repaired and never
    reaches the store. Accepted facts go in one write, so 20k candidates are
    one root and one file handle, not 20k process starts.

    A candidate that contradicts a stored value does not overwrite it: the
    fact is marked multi-valued, both values are recorded in the write log, and
    a query answers `how: "ambiguous"` (round-15 review).
    """
    import gate
    ext = extractor_registry.require(extractor)
    if not os.path.exists(text_path):
        raise FileNotFoundError(f"no source text at {text_path}")
    if not os.path.exists(candidates_path):
        raise FileNotFoundError(f"no candidates file at {candidates_path}")
    with open(text_path, encoding="utf-8-sig") as f:
        text = f.read()
    with open(candidates_path, encoding="utf-8-sig") as f:
        try:
            raw = json.load(f)
        except ValueError as e:
            raise ValueError(f"{candidates_path}: not valid JSON: {e}")
    if isinstance(raw, dict):
        raw = raw.get("candidates") or []
    if not isinstance(raw, list):
        raise ValueError(f"{candidates_path}: expected a JSON array of candidates")
    aliases = load_aliases(store)
    exists = os.path.exists(os.path.join(store, "manifest.json"))
    known = set(grammar_attributes())
    if exists:
        man0, _ = load_store(store)
        known |= {str(a).lower() for a in man0["attrs"]}
    source = gate.Source(text)
    accepted, rejected = [], []
    for i, cand in enumerate(raw):
        reason, detail = gate.check(cand, source, known, aliases, min_confidence,
                                    create_attribute)
        if reason:
            rejected.append({"index": i, "reason": reason, "detail": detail})
            continue
        key = str(cand.get("attribute") or "").strip().lower()
        accepted.append({"entity": str(cand.get("entity")).strip(),
                         "attribute": str(aliases.get(key, key)),
                         "value": str(cand.get("value")).strip()})
    wanted = {}
    for c in accepted:
        wanted.setdefault((c["entity"], c["attribute"]), []).append(c["value"])
    label = extractor_registry.label(ext.name)
    if not wanted:
        stored = 0
    elif exists:
        stored = _gate_write(store, wanted, label)
    else:
        stored = _gate_build(store, wanted, label, text_path)
    return {"ok": True, "store": store, "extractor": ext.name,
            "extractor_version": label, "candidates": len(raw),
            "accepted": len(accepted), "stored": stored,
            "rejected": rejected, "rejected_count": len(rejected)}


def _gate_build(store, wanted, label, text_path):
    """A new store from the accepted facts: one compile, then the write log."""
    people = {}
    for (ent, attr), vals in wanted.items():
        e = people.setdefault(ent, {"name": ent})
        e.setdefault(attr, set()).update(vals)
    attrs = sorted({a for (_e, a) in wanted})
    summary = _build_store(people, attrs, store, source_csv=os.path.abspath(text_path),
                           extractor=label.split("/")[0])
    conflicts = []
    for (ent, attr), vals in wanted.items():
        uniq = sorted(set(vals))
        if len(uniq) > 1:
            # the text states two values for one fact: both are recorded, and
            # the fact reads as ambiguous instead of one value winning
            conflicts.append({"ts": _now_iso(), "op": "conflict", "entity": ent,
                              "attribute": attr, "value": uniq[0], "values": uniq,
                              "previous_value": None, "extractor": label,
                              "root_index": 0})
    _append_provenance_many(store, conflicts)
    _invalidate_cache(store)
    return int(summary["facts"])


def _gate_write(store, wanted, label):
    """Write accepted facts into an existing store: one lock, one new root."""
    man0, _ = load_store(store)
    names0 = _store_names(store, man0)
    known_names = {normalize(n) for n in names0}
    aliases0 = load_aliases(store)
    new_entities, new_attrs = [], []
    for ent, attr in wanted:
        if normalize(ent) not in known_names and ent not in new_entities:
            new_entities.append(ent)
        canon = str(aliases0.get(attr.lower(), attr.lower()))
        if (canon.lower() not in {a.lower() for a in man0["attrs"]}
                and canon not in new_attrs):
            new_attrs.append(canon)
    room = (len(names0) + len(new_entities) <= (1 << int(man0["ent_bits"]))
            and len(man0["attrs"]) + len(new_attrs) <= (1 << int(man0["attr_bits"])))
    if not room:
        # a name past the current bit width needs a rebuild; do it before the
        # batch, so the batch itself stays one pass
        for nm in new_entities:
            add_entity(store, nm)
        for a in new_attrs:
            add_attribute(store, a)
        new_entities, new_attrs = [], []
    stored = 0
    with _store_lock(store):
        man, lat = load_store(store, writable=True)
        names = _store_names(store, man)
        name_to_idx = {}
        for i, n in enumerate(names):
            name_to_idx.setdefault(normalize(n), i)
        aliases = load_aliases(store)
        amb = _load_ambiguous(store)
        if not man.get("roots"):
            man["roots"] = [lat.root]
        for a in new_attrs:
            man["attrs"].append(a)
            man["vocab"][a] = []
        for nm in new_entities:
            name_to_idx[normalize(nm)] = len(names)
            names.append(nm)
        root_index = len(man["roots"])
        events = []
        added = 0
        for (ent, attr), vals in wanted.items():
            idx = name_to_idx.get(normalize(ent))
            if idx is None:
                continue
            try:
                canon = _canonical_attr(man, attr, aliases)
            except ValueError:
                continue
            ai = man["attrs"].index(canon)
            key = (ai << man["ent_bits"]) | int(idx)
            old = do_lookup(man, lat, idx, canon)
            uniq = sorted({str(v) for v in vals})
            if old is not None and (len(uniq) > 1 or uniq[0] != old):
                # never overwrite, never drop: the fact holds both values
                amb.add(key)
                both = [old] + [v for v in uniq if v != old]
                events.append({"ts": _now_iso(), "op": "conflict", "entity": names[idx],
                               "attribute": canon, "value": uniq[0], "previous_value": old,
                               "values": both, "source": None, "extractor": label,
                               "root_index": root_index})
                stored += 1
                continue
            try:
                if canon == "dob":
                    code = _parse_year(uniq[0], names[idx]) + int(man.get("dob_offset", 0))
                else:
                    vocab = man["vocab"][canon]
                    code = vocab.index(uniq[0]) if uniq[0] in vocab else len(vocab)
                    if code == len(vocab):
                        vocab.append(uniq[0])
            except (ValueError, KeyError):
                continue
            lat.root = lat.update(lat.root, key, int(code))
            amb.discard(key)
            if old is None:
                added += 1
            events.append({"ts": _now_iso(), "op": "update", "entity": names[idx],
                           "attribute": canon, "value": uniq[0], "previous_value": old,
                           "source": None, "extractor": label, "root_index": root_index})
            stored += 1
        if not events:
            return 0
        man["roots"].append(lat.root)
        man["nodes"] = lat.n_nodes
        man["n_facts"] = int(man.get("n_facts", 0)) + added
        if new_entities and not man.get("index"):
            man["n_persons"] = len(names)
            _write_linker_files(store, names)
            man["format"] = max(3, int(man.get("format", 3)))
            man["persons_file"] = "persons.npz"
            man["linker_file"] = "linker.npz"
        lat.save(os.path.join(store, man.get("lattice_file", "lattice.npz")))
        apath = os.path.join(store, "ambiguous.npy")
        np.save(apath + ".tmp.npy", np.array(sorted(amb), dtype=np.uint64))
        os.replace(apath + ".tmp.npy", apath)
        _write_manifest(store, man)
        _append_provenance_many(store, events)
        _invalidate_cache(store)
    return stored
