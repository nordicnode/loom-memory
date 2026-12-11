"""LOOM writes: persistent single-fact update/delete (path-copying),
schema growth (add_entity/add_attribute, rebuild only at bit
capacity), and bulk CSV merge into an existing store.

Split out of loom_core (round 16); loom_core re-exports these names.
"""
import csv, json, os

import numpy as np
from linkutil import load_persisted_linker, normalize
from loom_build import _build_store, _headerless_triple_rows, _parse_year
from loom_store import (DOB_OFFSET, _append_provenance, _append_root,
                        _canonical_attr, _invalidate_cache, _latest_root_id,
                        _load_ambiguous, _now_iso, _people_from_live,
                        _store_lock, _store_names, _write_linker_files,
                        _write_manifest, decode_value, do_lookup, load_store)


def _mutate(store, entity, attr, code, expect_present=False, source=None, confidence=None, extractor=None, vocab_value=None):
    """Locked load-modify-save shared by update/delete. code=-1 deletes.
    With expect_present, a missing fact returns how='missing-fact' unmutated.
    With vocab_value (non-dob update), the vocab entry is resolved/extended
    inside this same lock and code is derived from it (code may be None)."""
    with _store_lock(store):
        man, lat = load_store(store, writable=True)
        attr = _canonical_attr(man, attr)
        if vocab_value is not None:
            vocab = man["vocab"].setdefault(attr, [])
            if vocab_value in vocab:
                code = vocab.index(vocab_value)
            else:
                code = len(vocab); vocab.append(vocab_value)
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
        elif old_value is not None and int(code) < 0:
            man["n_facts"] = max(0, int(man.get("n_facts", 0)) - 1)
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
                                   "extractor": extractor,
                                   "root_index": len(man["roots"]) - 1})
        _invalidate_cache(store)
        return result, man, lat, ent, attr, key


def update_fact(store, entity, attr, value, create_entity=False, create_attribute=False, source=None, confidence=None, extractor=None):
    man0, _ = load_store(store)
    _rebuilt = False
    try:
        attr = _canonical_attr(man0, attr)
    except ValueError:
        if not create_attribute:
            raise
        _rebuilt = bool(add_attribute(store, attr).get("rebuilt"))
        man0, _ = load_store(store)
        attr = _canonical_attr(man0, attr)
    if create_entity:
        linker0 = load_persisted_linker(store, man0)
        ent0, how0 = linker0.exact_only(entity)
        if ent0 is None and how0 == "abstain":
            _rebuilt = _rebuilt or bool(add_entity(store, entity).get("rebuilt"))
    if attr == "dob":
        year = _parse_year(value, entity)
        code = year + int(man0.get("dob_offset", 0))
        result, *_ = _mutate(store, entity, attr, code, source=source, confidence=confidence, extractor=extractor)
        if "entity" not in result:
            return {"updated": False, "how": result["how"], "entity": entity, "attribute": attr}
        result = {"updated": True, **result}
        result["value"] = str(year)  # the year, not the offset-encoded code
        if _rebuilt:
            result["rebuilt"] = True; result["history_reset"] = True
        return result
    # vocab is resolved/extended inside _mutate's lock (single locked pass)
    result, *_ = _mutate(store, entity, attr, None, source=source, confidence=confidence,
                         extractor=extractor, vocab_value=value)
    if "entity" not in result:
        return {"updated": False, "how": result["how"], "entity": entity, "attribute": attr}
    result = {"updated": True, **result}
    result["value"] = value
    if _rebuilt:
        result["rebuilt"] = True; result["history_reset"] = True
    return result


def delete_fact(store, entity, attr, source=None, extractor=None):
    result, *_ = _mutate(store, entity, attr, -1, expect_present=True, source=source, extractor=extractor)
    if result.get("how") == "missing-fact":
        return {"deleted": False, "how": "missing-fact", "entity": result.get("entity", entity), "attribute": result.get("attribute", attr)}
    if "entity" not in result:
        return {"deleted": False, "how": result["how"], "entity": entity, "attribute": attr}
    out = {"deleted": True, "how": result["how"], "entity": result["entity"],
           "attribute": result["attribute"], "previous_value": result.get("previous_value"),
           "nodes_added": result["nodes_added"], "root_index": result.get("root_index")}
    return out


def _rebuild_store(store, man, lat, extra_person=None, extra_attr=None):
    """Rebuild the whole store from currently-live facts (latest root) with
    recomputed bit widths. Used when entity/attribute capacity is exceeded.
    Temporal root history resets (documented in the returned summary)."""
    names = _store_names(store, man)
    people = _people_from_live(man, lat, names)
    if extra_person:
        people[f"e{len(names)}"] = {"name": extra_person}
    attrs = list(man["attrs"]) + ([extra_attr] if extra_attr else [])
    summary = _build_store(people, attrs, store, None, source_csv=man.get("source_csv"))
    summary["rebuilt"] = True
    summary["history_reset"] = True
    return summary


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
            if man.get("format", 1) >= 2:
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
    """Parse wikidata-format or generic triples CSV into (name, attr, value_str) rows.
    Attribute names are canonicalised to lowercase; rows with empty
    entity/attribute/value are skipped and counted."""
    hl = _headerless_triple_rows(csv_path)
    if hl is not None:
        if not hl:
            raise ValueError(f"{csv_path}: no data rows")
        out_hl, skipped_hl = [], 0
        for nm, a, v in hl:
            nm, a, v = nm.strip(), a.strip().lower(), v.strip()
            if not nm or not a or not v:
                skipped_hl += 1
                continue
            out_hl.append((nm, a, v))
        return out_hl, skipped_hl
    rows_raw = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))
    if not rows_raw:
        raise ValueError(f"{csv_path}: no data rows")
    fields = set(rows_raw[0].keys())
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
    elif {"entity", "attribute", "value"} <= {str(f).strip().lower() for f in fields if f}:
        fl = {str(f).strip().lower(): f for f in fields if f}
        for r in rows_raw:
            _add(r[fl["entity"]], r[fl["attribute"]], r[fl["value"]])
    else:
        raise ValueError(f"{csv_path}: unrecognised format; expected wikidata_people columns "
                         f"(person,personLabel,...) or generic (entity,attribute,value); got {sorted(fields)}")
    return out, skipped


def merge_csv(store, csv_path, source=None, extractor=None):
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
        new_entities, new_attrs = [], []
        for nm, a, _v in rows:
            if normalize(nm) not in name_to_idx and nm not in new_entities:
                new_entities.append(nm)
            if a.lower() not in [x.lower() for x in man["attrs"]] and a not in new_attrs \
                    and a.lower() not in [x.lower() for x in new_attrs]:
                new_attrs.append(a)
        final_n = len(names) + len(new_entities)
        final_attrs = list(man["attrs"]) + new_attrs
        if final_n > (1 << int(man["ent_bits"])) or len(final_attrs) > (1 << int(man["attr_bits"])):
            people = _people_from_live(man, lat, names)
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
                                       "extractor": extractor, "facts": len(rows), "rebuilt": True})
            for nm, a, v in rows:
                _append_provenance(store, {"ts": _now_iso(), "op": "merge", "source": source or csv_path,
                                           "extractor": extractor,
                                           "entity": nm, "attribute": a, "value": v, "root_index": 0})
            _invalidate_cache(store)
            return {"merged": True, "facts": len(rows), "skipped_rows": skipped_rows, "new_entities": new_entities,
                    "new_attributes": new_attrs, "overwritten": overwritten, "rebuilt": True, "summary": summary}
        # append path: extend schema in memory, apply updates on the loaded lattice
        for a in new_attrs:
            man["attrs"].append(a); man["vocab"][a] = []
        for nm in new_entities:
            name_to_idx[normalize(nm)] = len(names); names.append(nm)
        amb = _load_ambiguous(store)
        events, overwritten = [], 0
        if "roots" not in man or not man["roots"]:
            man["roots"] = [lat.root]
        for nm, a, v in rows:
            ent = name_to_idx[normalize(nm)]
            canon = _canonical_attr(man, a)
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
            _append_provenance(store, {"ts": _now_iso(), "op": "merge", "source": source or csv_path,
                                       "extractor": extractor,
                                       "entity": ev["entity"], "attribute": ev["attribute"],
                                       "value": ev["value"], "previous_value": ev["previous_value"],
                                       "root_index": root_index})
        _invalidate_cache(store)
        return {"merged": True, "facts": len(rows), "skipped_rows": skipped_rows, "new_entities": new_entities,
                "new_attributes": new_attrs, "overwritten": overwritten, "rebuilt": False,
                "root_index": root_index}
