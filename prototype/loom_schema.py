"""Schema helpers for LOOM: attribute aliases, unknown-attribute suggestions,
the history of one fact, batch questions and the reverse lookup (which
entities hold a value).

They live here so `loom_core.py` stays the lattice and store core. The
functions reach into loom_core lazily (`_core()`), because loom_core imports
this module at load time and a top-level import back would be a cycle.
"""
import csv, difflib, json, os, re

import numpy as np

from linkutil import normalize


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

    The alias may be a name the store already uses as an attribute: that is how
    a schema written under `region` is declared to mean `located_in` (round-9
    review: the location question had to find it). A query for the stored name
    still reads the stored column; the alias only tells the relation questions
    that the two names are one relation.

    A clash is a clean error, never a silent overwrite: an alias that already
    belongs to another attribute is refused.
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
        added = []
        for a in names:
            if a == attr:
                continue
            owner = amap.get(a)
            if owner and owner != attr:
                raise ValueError(f"alias {a!r} already belongs to attribute {owner!r}; "
                                 "pick another alias")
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


def _vocab_codes(entry, man, attr, value):
    """Stored codes for a written value, or [] when the value is not stored.

    The normalize() -> codes map is built once per store version and cached
    on the store entry, so a reverse lookup never re-scans the value list.
    """
    target = normalize(str(value).strip())
    if not target:
        return []
    if attr == "dob":
        try:
            return [int(str(value).strip()) + int(man.get("dob_offset", 0))]
        except (TypeError, ValueError):
            return []
    index = entry.setdefault("vocab_index", {})
    m = index.get(attr)
    if m is None:
        m = {}
        for i, v in enumerate(man["vocab"].get(attr, [])):
            m.setdefault(normalize(str(v)), []).append(i)
        index[attr] = m
    return m.get(target, [])


# Round 10: a hedged sentence is not a fact. "According to rumours, Ada
# Lovelace worked at Google" must never become employer=Google, and no hedge
# word may end up inside an entity name ("Some sources say Paris ..." used to
# store an entity called "Some"). The whole line is skipped and counted.
_HEDGE_RE = re.compile(
    r"\b(?:according\s+to|reportedly|apparently|supposedly|allegedly|unconfirmed"
    r"|presumably|perhaps|possibly|probably|rumou?rs?"
    r"|sources?\s+(?:say|says|said|suggest|suggests|claim|claims)"
    r"|some\s+sources?|it\s+is\s+(?:claimed|said|believed|reported)"
    r"|i\s+(?:think|believe)|we\s+(?:think|believe)"
    r"|(?:may|might|must|could)\s+(?:have|be|has)\b|might|could"
    r"|seems?|there\s+may\s+be)\b",
    re.IGNORECASE,
)

# A bare pronoun names no entity. Resolving it is the caller's job, so the line
# is skipped and counted instead of storing a fact about "She" (round 10).
_PRONOUN_SUBJECTS = {"i", "you", "he", "she", "it", "we", "they", "his", "her",
                     "its", "their", "them", "him", "us", "me", "my", "our",
                     "your", "this", "that", "these", "those"}


def is_hedged(text):
    """True when the line hedges: no fact comes from it (round-10 review)."""
    return bool(_HEDGE_RE.search(str(text)))


def is_pronoun_subject(entity):
    """True when a matched relation's entity is a bare pronoun.

    "She worked for Microsoft" names no entity. A pronoun inside a longer name
    ("Sheila", "Themba Ltd") is not a match, so real names still work.
    """
    return str(entity).strip().strip(".,!?").lower() in _PRONOUN_SUBJECTS


# Other names writers give the location relation. A store that only has
# `region` answers "which cities are in France?" as well as one that has
# `located_in` (round-9 review: schema scatter hid the facts).
_LOCATION_SYNONYMS = ("region", "continent", "place", "location")


def relation_candidates(man, aliases, names, synonyms=()):
    """Stored attributes that mean one of `names` (a relation, under any of
    its spellings).

    A store may call the location relation `located_in`, `country`, a known
    synonym such as `region`, or a name that is registered as an alias of one
    of them — writers scatter one relation over several names. Exact and
    synonym names come first, in the order given; stored names that alias to
    one of them come after (round-9 review: a `region` store abstained on
    "which cities are in France?").
    """
    bases = [str(n).strip().lower() for n in list(names) + list(synonyms)]
    stored = list(man["attrs"])
    out = []
    for b in bases:
        for a in stored:
            if a.lower() == b and a not in out:
                out.append(a)
    for a in stored:
        canon = str(aliases.get(a.lower(), a.lower())).lower()
        if canon in bases and a not in out:
            out.append(a)
    return out


def _reverse_rows(entry, man, lat, attr, root_id=None):
    """One attribute column as (sorted value codes, entity order behind them).

    Built with a single batched walk and cached per store version and root, so
    the first reverse lookup pays the walk and every later one is a binary
    search (round-9 review: a full column walk is 212 ms at 1M facts). An old
    root is cached the same way, keyed by its root id, so a repeated lookup at
    one old root does not walk the column again (round-10 review).
    """
    cache = entry.setdefault("rev_index", {})
    key = (attr, root_id)
    hit = cache.get(key)
    if hit is None:
        n = int(man.get("n_persons", 0) or 0)
        ai = man["attrs"].index(attr)
        keys = ((np.uint64(ai) << np.uint64(int(man["ent_bits"])))
                | np.arange(n, dtype=np.uint64))
        if root_id is None:
            vals = np.asarray(np.atleast_1d(lat.get_batch(keys)), dtype=np.int32)
        else:
            vals = np.asarray(np.fromiter((lat.get_at_root(int(root_id), int(k)) for k in keys),
                                          dtype=np.int32, count=n), dtype=np.int32)
        order = np.argsort(vals, kind="stable")
        hit = (vals[order], order)
        if len(cache) < 8:
            cache[key] = hit
    return hit


def _reverse_hits(entry, man, lat, attr, codes, root_id=None):
    """Entity indexes holding one of `codes` at one root (latest by default)."""
    svals, order = _reverse_rows(entry, man, lat, attr, root_id)
    parts = []
    for c in codes:
        lo = int(np.searchsorted(svals, int(c), "left"))
        hi = int(np.searchsorted(svals, int(c), "right"))
        if hi > lo:
            parts.append(order[lo:hi])
    if not parts:
        return np.array([], dtype=np.int64)
    return np.concatenate(parts) if len(parts) > 1 else parts[0]


def reverse_lookup(store, attribute, value, root_index=None):
    """Entities that hold one value: the answer to "who has employer = Google".

    The column is read once per store version and kept as a sorted code array,
    so an answer is a binary search, not a scan of every value. The value
    match uses normalize(), the same rule as entity and attribute matching
    (round-8 review: an agent also asks the question backwards).
    """
    core = _core()
    entry = core._cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    aliases = entry["aliases"]
    out = {"answered": False, "attribute": attribute, "value": value, "entities": []}
    try:
        attr = core._canonical_attr(man, attribute, aliases)
    except ValueError:
        out["how"] = "unknown-attribute"
        out["available"] = list(man["attrs"])
        out["suggestions"] = suggestions(man, attribute, aliases)
        return out
    out["attribute"] = attr
    codes = _vocab_codes(entry, man, attr, value)
    n = int(man.get("n_persons", 0) or 0)
    if not codes or n <= 0:
        out["how"] = "missing-value"
        return out
    root_id = None if root_index is None else core._resolve_root(man, lat, root_index)
    idxs = _reverse_hits(entry, man, lat, attr, codes, root_id)
    names = sorted(linker.names[int(i)] for i in idxs)
    out["value"] = core.decode_value(man, attr, codes[0]) or value
    if not names:
        out["how"] = "missing-value"
        return out
    out["answered"] = True
    out["how"] = "reverse"
    out["entities"] = names
    out["count"] = len(names)
    return out


# Round 8: an agent also asks the question backwards. These forms name an
# attribute and a value; the answer is the list of entities.
_REVERSE_PATTERNS = [
    (r"^who\s+(?:works?|worked|is working|was working|has worked|is employed|was employed"
     r"|are employed|were employed)\s+(?:at|for|by|in)\s+(?P<v>.+?)$", ["employer"]),
    (r"^who\s+(?:is|was|are|were)\s+(?:the\s+)?(?:ceo|cto|cfo|coo|founder|co-founder"
     r"|president|chairman|chairwoman|director|head)\s+of\s+(?P<v>.+?)$", ["employer"]),
    (r"^who\s+(?:founded|designed|wrote|authored|created)\s+(?P<v>.+?)$",
     ["founded", "designer", "author"]),
    (r"^who\s+has\s+(?P<a>[A-Za-z_][\w-]*)\s*=\s*(?P<v>.+?)$", None),
    (r"^which\s+(?:[a-z]+\s+)?(?:is|are|were|was)\s+(?:located\s+in|situated\s+in|in)\s+(?P<v>.+?)$",
     ["country", "located_in"], _LOCATION_SYNONYMS),
]


def reverse_from_question(store, question, root_index=None):
    """Reverse answer for a "who has Y = Z" question, or None when the form
    is not a reverse question (then the normal entity lookup decides)."""
    q = question.strip()
    core = _core()
    for spec in _REVERSE_PATTERNS:
        pat, attrs = spec[0], spec[1]
        synonyms = spec[2] if len(spec) > 2 else ()
        m = re.match(pat, q, re.IGNORECASE)
        if not m:
            continue
        value = re.sub(r"[?!]+\s*$", "", m.group("v").strip().strip("\"'")).strip()
        if not value:
            continue
        if attrs is None:
            candidates = [m.group("a")]
        else:
            entry = core._cached_entry(store)
            candidates = relation_candidates(entry["man"], entry["aliases"], attrs,
                                             synonyms) or list(attrs)
        for cand in candidates:
            r = reverse_lookup(store, cand, value, root_index=root_index)
            if r.get("entities"):
                r["question"] = question
                return r
        r = reverse_lookup(store, candidates[0], value, root_index=root_index)
        r["question"] = question
        return r
    return None


def entity_facts(entry, ent, root_index):
    """Every stored fact for one entity index, as ({attribute: value}, root)."""
    core = _core()
    man, lat = entry["man"], entry["lat"]
    root_id = core._resolve_root(man, lat, root_index)
    facts = {}
    for a in man["attrs"]:
        v = core.do_lookup(man, lat, ent, a, root_id=root_id)
        if v is not None:
            facts[a] = v
    return facts, root_id


def entity_summary(store, entity, root_index=None):
    """Every stored fact for one entity: what "tell me about X" answers.

    This is what `loom query --entity X` returns with no --attr (round-8
    review: it is the first command an agent reaches for).
    """
    core = _core()
    entry = core._cached_entry(store)
    linker = entry["linker"]
    ent, how = linker.exact_only(entity)  # typed path: NEVER fuzzy
    if ent is None:
        return {"answered": False, "how": how, "entity": entity}
    facts, _ = entity_facts(entry, ent, root_index)
    name = linker.names[ent]
    return {"answered": bool(facts), "how": "summary" if facts else "no-facts",
            "link_how": how, "entity": name, "facts": facts}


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
        # the root-0 snapshot is the ingest value; the ingest event has the
        # time and the extractor that proposed the facts (round 15)
        ingest_ev = next((ev for ev in entry["provenance"]
                          if ev.get("op") == "ingest"), {})
        item = {"op": "ingest", "value": first, "root_index": 0,
                "ts": ingest_ev.get("ts")}
        if ingest_ev.get("extractor"):
            item["extractor"] = ingest_ev["extractor"]
        history.append(item)
    for ev in entry["provenance"]:
        if ev.get("op") not in ("update", "delete", "merge", "conflict"):
            continue
        if ev.get("entity") != name or ev.get("attribute") != attr:
            continue
        item = {"op": ev["op"], "value": ev.get("value"),
                "root_index": ev.get("root_index"), "ts": ev.get("ts")}
        if "previous_value" in ev:
            item["previous_value"] = ev.get("previous_value")
        # round 15: one extractor per version, and both values of a conflict
        if ev.get("extractor"):
            item["extractor"] = ev["extractor"]
        if ev.get("values"):
            item["values"] = list(ev["values"])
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


def read_update_rows(csv_path):
    """Strict entity,attribute,value rows for a batch update.

    A row that does not have exactly three non-empty columns is malformed:
    it is returned in `bad` and never applied (round-9 review: one bad row
    must not stop the good ones).
    """
    rows_raw = []
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        for r in csv.reader(f):
            if any(str(c).strip() for c in r):
                rows_raw.append(r)
    if not rows_raw:
        raise ValueError(f"{csv_path}: no rows")
    first = [str(c).strip().lower() for c in rows_raw[0]]
    headered = first == ["entity", "attribute", "value"]
    if headered:
        rows_raw = rows_raw[1:]
    rows, bad = [], []
    for i, r in enumerate(rows_raw):
        lineno = i + (2 if headered else 1)
        if len(r) != 3 or not all(str(c).strip() for c in r):
            bad.append({"line": lineno, "error": f"expected 3 non-empty columns, got {len(r)}",
                        "text": ",".join(str(c) for c in r)[:120]})
            continue
        rows.append((str(r[0]).strip(), str(r[1]).strip().lower(), str(r[2]).strip()))
    return rows, bad


def update_batch(store, csv_path, source=None, create_entity=False, create_attribute=False):
    """Apply many single-fact updates in one process: one store load, one save.

    Each row is canonicalised through the alias map, exactly like `update` and
    `merge`. A malformed row, an unknown entity or an unknown attribute is
    skipped and counted; the good rows still apply. One new root holds the
    whole batch, so `explain` shows one write event per row with its own value
    (round-9 review: 1000 `update` calls were 1000 process starts).

    `create_entity` / `create_attribute` add an unknown name first, like
    `update --create-entity`, so the first write of an agent's memory can name
    a new entity or column (round-10 review).
    """
    core = _core()
    rows, bad = read_update_rows(csv_path)
    skipped = list(bad)
    out = {"ok": True, "store": store, "updated": 0,
           "skipped_rows": len(skipped), "skipped": skipped[:20], "root_index": None}
    if not rows:
        entry = core._cached_entry(store)
        out["root_index"] = len(entry["man"].get("roots") or [entry["lat"].root]) - 1
        return out
    # round 10: --create. A name that fits the current schema is added in the
    # locked pass below (fast, history kept). When the bit capacity is reached
    # the proven add-entity / add-attribute path rebuilds the store first, and
    # that rebuild is reported in `rebuilt`.
    added_entities, added_attributes = [], []
    if create_entity or create_attribute:
        man0, _ = core.load_store(store)
        aliases0 = load_aliases(store)
        names0 = core._store_names(store, man0)
        known = {normalize(n) for n in names0}
        have = {a.lower() for a in man0["attrs"]}
        for nm, a, _v in rows:
            if create_entity and normalize(nm) not in known and nm not in added_entities:
                added_entities.append(nm)
            if create_attribute:
                canon = str(aliases0.get(a.lower(), a.lower()))
                if canon.lower() not in have and canon not in added_attributes:
                    added_attributes.append(canon)
        room = (len(names0) + len(added_entities) <= (1 << int(man0["ent_bits"]))
                and len(man0["attrs"]) + len(added_attributes) <= (1 << int(man0["attr_bits"])))
        if not room:
            rebuilt = False
            for nm in added_entities:
                rebuilt = bool(core.add_entity(store, nm).get("rebuilt")) or rebuilt
            for a in added_attributes:
                rebuilt = bool(core.add_attribute(store, a).get("rebuilt")) or rebuilt
            out["rebuilt"] = rebuilt
            if rebuilt:
                # a rebuild compiles a new lattice, so old roots are gone: say so
                out["history_reset"] = True
            added_entities, added_attributes = [], []
    with core._store_lock(store):
        man, lat = core.load_store(store, writable=True)
        names = core._store_names(store, man)
        name_to_idx = {}
        for i, n in enumerate(names):
            name_to_idx.setdefault(normalize(n), i)
        aliases = load_aliases(store)
        amb = core._load_ambiguous(store)
        if "roots" not in man or not man["roots"]:
            man["roots"] = [lat.root]
        # round 10: a new name found with room is added in this same locked
        # pass, like merge: no separate pass, and the root history is kept
        for a in added_attributes:
            man["attrs"].append(a)
            man["vocab"][a] = []
        for nm in added_entities:
            name_to_idx[normalize(nm)] = len(names)
            names.append(nm)
        events = []
        for i, (nm, a, v) in enumerate(rows):
            ent = name_to_idx.get(normalize(nm))
            if ent is None:
                skipped.append({"line": i + 1, "error": f"unknown entity {nm!r}"})
                continue
            try:
                canon = core._canonical_attr(man, a, aliases)
            except ValueError as e:
                skipped.append({"line": i + 1, "error": str(e)})
                continue
            ai = man["attrs"].index(canon)
            key = (ai << man["ent_bits"]) | int(ent)
            old = core.do_lookup(man, lat, ent, canon)
            try:
                if canon == "dob":
                    code = core._parse_year(v, nm) + int(man.get("dob_offset", 0))
                else:
                    vocab = man["vocab"][canon]
                    code = vocab.index(v) if v in vocab else len(vocab)
                    if code == len(vocab):
                        vocab.append(v)
            except (ValueError, KeyError) as e:
                skipped.append({"line": i + 1, "error": str(e)})
                continue
            lat.root = lat.update(lat.root, key, int(code))
            amb.discard(key)
            events.append({"entity": names[ent], "attribute": canon, "value": v,
                           "previous_value": old})
        out["skipped_rows"] = len(skipped)
        out["skipped"] = skipped[:20]
        if not events:
            out["root_index"] = len(man["roots"]) - 1
            return out
        man["roots"].append(lat.root)
        man["nodes"] = lat.n_nodes
        man["n_facts"] = int(man.get("n_facts", 0)) + sum(1 for ev in events
                                                         if ev["previous_value"] is None)
        if added_entities:
            man["n_persons"] = len(names)
            if man.get("format", 1) >= 2:
                core._write_linker_files(store, names)
                man["format"] = 3
                man["persons_file"] = "persons.npz"
                man["linker_file"] = "linker.npz"
            else:
                man["persons"] = names
        out["added_entities"] = added_entities
        out["added_attributes"] = added_attributes
        lat.save(os.path.join(store, man.get("lattice_file", "lattice.npz")))
        apath = os.path.join(store, "ambiguous.npy")
        np.save(apath + ".tmp.npy", np.array(sorted(amb), dtype=np.uint64))
        os.replace(apath + ".tmp.npy", apath)
        core._write_manifest(store, man)
        root_index = len(man["roots"]) - 1
        for ev in events:
            core._append_provenance(store, {"ts": core._now_iso(), "op": "update",
                                            "entity": ev["entity"], "attribute": ev["attribute"],
                                            "value": ev["value"],
                                            "previous_value": ev["previous_value"],
                                            "source": source or csv_path,
                                            "root_index": root_index})
        core._invalidate_cache(store)
    out["updated"] = len(events)
    out["root_index"] = root_index
    return out
