"""LOOM querying: typed exact lookup and natural-question lookup
(linker + attribute intent + lattice walk), abstaining on ambiguity.

Split out of loom_core (round 16); loom_core re-exports these names.
"""
import re

from linkutil import find_entity, normalize
from loom_prose import NEGATION_PHRASES
from loom_store import (_cached_entry, _canonical_attr, _latest_provenance,
                        _resolve_root, do_lookup)


def query_entity(store, entity, attr, root_index=None):
    entry = _cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    attr = _canonical_attr(man, attr)
    ent, how = linker.exact_only(entity)  # typed path: NEVER fuzzy (v10 review)
    if ent is None:
        return {"answered": False, "how": how, "entity": entity, "attribute": attr}
    ai = man["attrs"].index(attr)
    key = (ai << man["ent_bits"]) | int(ent)
    root_id = _resolve_root(man, lat, root_index)
    v = do_lookup(man, lat, ent, attr, root_id=root_id)
    if v is None:
        return {"answered": False, "how": "missing-fact", "entity": linker.names[ent], "attribute": attr}
    out = {"answered": True, "how": how, "entity": linker.names[ent], "attribute": attr, "value": v}
    if key in entry["ambiguous"]:
        out["multi_valued"] = True
        out["warning"] = "multiple values stored for this fact; returning the first (sorted)"
    prov = _latest_provenance(entry["provenance"], linker.names[ent], attr)
    if prov: out["provenance"] = prov
    return out


def _contextual_resolve(linker, man, lat, question):
    """Resolve an ambiguous mention using other question tokens: score each
    candidate person by overlap between their stored values and the rest of
    the question. Returns (ent_idx, "contextual") or (None, "ambiguous")."""
    from linkutil import capital_spans as _spans
    candidates = []
    for sp in _spans(question):
        lst = linker.exact_lookup(normalize(sp))
        if len(lst) > 1:
            candidates = list(lst); break
    if not candidates:
        return None, "ambiguous"
    qtoks = set(normalize(question).split())
    scores = []
    for ent in candidates:
        vtoks = set()
        for a in man["attrs"]:
            v = do_lookup(man, lat, ent, a)
            if v: vtoks |= set(normalize(str(v)).split())
        scores.append((len(qtoks & vtoks), ent))
    scores.sort(reverse=True)
    if scores and scores[0][0] > 0 and (len(scores) == 1 or scores[0][0] > scores[1][0]):
        return scores[0][1], "contextual"
    return None, "ambiguous"


def query_text(store, question, root_index=None):
    ql = question.lower()
    if any(ph in ql for ph in NEGATION_PHRASES):
        return {"answered": False, "how": "negation-unsupported", "question": question}
    entry = _cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    ent, ai, how = find_entity(question, linker, attrs=man["attrs"])
    if ent is None and how == "ambiguous":
        ent2, how2 = _contextual_resolve(linker, man, lat, question)
        if ent2 is not None:
            ent, how = ent2, how2
    if ent is None:
        return {"answered": False, "how": how, "question": question}
    if ai < 0 or ai >= len(man["attrs"]):
        # entity-summary fallback: "Tell me about X" / "Who is X?"
        if re.search(r"(tell me about|who is|describe|what is .+ about)", ql):
            facts = {}
            for a in man["attrs"]:
                v0 = do_lookup(man, lat, ent, a, root_id=_resolve_root(man, lat, root_index))
                if v0 is not None: facts[a] = v0
            if facts:
                out = {"answered": True, "how": "summary", "link_how": how, "entity": linker.names[ent],
                       "facts": facts, "question": question}
                if how == "fuzzy":
                    out["warning"] = "fuzzy entity match — verify the entity is correct before trusting this summary"
                    out["fuzzy_link"] = True
                return out
        return {"answered": False, "how": "unknown-attribute", "question": question}
    attr = man["attrs"][ai]
    key = (ai << man["ent_bits"]) | int(ent)
    root_id = _resolve_root(man, lat, root_index)
    v = do_lookup(man, lat, ent, attr, root_id=root_id)
    if v is None:
        return {"answered": False, "how": "missing-fact", "entity": linker.names[ent],
                "attribute": attr, "question": question}
    # verification phrasing: "Is it true X works for Y?" -> compare Y to stored value
    if ql.startswith(("is it true", "is ", "does ", "did ")):
        from linkutil import capital_spans as _caps
        ent_norm = normalize(linker.names[ent])
        others = [normalize(sp) for sp in _caps(question) if normalize(sp) != ent_norm]
        if others:
            vnorm = normalize(str(v))
            verified = any(o == vnorm or o in vnorm or vnorm in o for o in others)
            out = {"answered": True, "how": "verify", "link_how": how, "verified": verified,
                   "entity": linker.names[ent], "attribute": attr, "value": v, "question": question}
            if how == "fuzzy":
                out["warning"] = "fuzzy entity match — verify the entity is correct before trusting this value"
                out["fuzzy_link"] = True
            prov = _latest_provenance(entry["provenance"], linker.names[ent], attr)
            if prov: out["provenance"] = prov
            return out
    out = {"answered": True, "how": how, "entity": linker.names[ent],
           "attribute": attr, "value": v, "question": question}
    if how == "fuzzy":
        out["warning"] = "fuzzy entity match — verify the entity is correct before trusting this value"
        out["fuzzy_link"] = True
    prov = _latest_provenance(entry["provenance"], linker.names[ent], attr)
    if prov: out["provenance"] = prov
    if key in entry["ambiguous"]:
        out["multi_valued"] = True
        out["warning"] = "multiple values stored for this fact; returning the first (sorted)"
    return out
