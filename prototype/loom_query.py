"""Queries: one exact fact, and one question in prose.

Split out of `loom_core` in round 15; moved without a behaviour change.
"""
import re

from linkutil import find_entity, normalize
from loom_schema import (entity_facts as _entity_facts, reverse_from_question,
                         suggestions as _attr_suggestions)

from loom_store import (_cached_entry, _canonical_attr, _latest_provenance,
                        _resolve_root, decode_value, do_lookup)


NEGATION_PHRASES = ["no longer", "never worked", "never employed", "does not work",
                    "did not work", "formerly worked", "former employer"]


def query_entity(store, entity, attr, root_index=None):
    entry = _cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    aliases = entry["aliases"]
    try:
        attr = _canonical_attr(man, attr, aliases)
    except ValueError:
        # an attribute the store does not have is "no answer", not an error:
        # return the same abstention shape a missing fact uses, plus close
        # names so a caller can correct itself (round-7 review).
        return {"answered": False, "how": "unknown-attribute", "entity": entity,
                "attribute": attr, "available": list(man["attrs"]),
                "suggestions": _attr_suggestions(man, attr, aliases),
                "aliases": dict(aliases),
                "hint": "use one of available/suggestions; registered aliases are accepted too"}
    ent, how = linker.exact_only(entity)  # typed path: NEVER fuzzy (v10 review)
    if ent is None:
        return {"answered": False, "how": how, "entity": entity, "attribute": attr}
    ai = man["attrs"].index(attr)
    key = (ai << man["ent_bits"]) | int(ent)
    root_id = _resolve_root(man, lat, root_index)
    v = do_lookup(man, lat, ent, attr, root_id=root_id)
    if v is None:
        return {"answered": False, "how": "missing-fact", "entity": linker.names[ent], "attribute": attr}
    if key in entry["ambiguous"]:
        # several values are stored for this fact: never present one of them
        # as "exact" (round-2 review). Same shape as a name collision.
        return {"answered": False, "how": "ambiguous", "entity": linker.names[ent],
                "attribute": attr, "multi_valued": True,
                "warning": "several values are stored for this fact; refusing to pick one"}
    out = {"answered": True, "how": how, "entity": linker.names[ent], "attribute": attr, "value": v}
    prov = _latest_provenance(entry["provenance"], linker.names[ent], attr, root_index)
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
    # a "who has Y = Z" question answers with entities, not with one value
    rev = reverse_from_question(store, question, root_index)
    if rev is not None:
        return rev
    entry = _cached_entry(store)
    man, lat, linker = entry["man"], entry["lat"], entry["linker"]
    aliases = entry["aliases"]
    # alias names take part in attribute parsing, then map back to canonical
    link_attrs = list(man["attrs"]) + [a for a in sorted(aliases) if a not in man["attrs"]]
    ent, ai, how = find_entity(question, linker, attrs=link_attrs)
    if ent is None and how == "ambiguous":
        ent2, how2 = _contextual_resolve(linker, man, lat, question)
        if ent2 is not None:
            ent, how = ent2, how2
    if ent is None:
        return {"answered": False, "how": how, "question": question}
    if 0 <= ai < len(link_attrs) and ai >= len(man["attrs"]):
        ai = man["attrs"].index(aliases[link_attrs[ai]])
    if ai < 0 or ai >= len(man["attrs"]):
        # entity-summary fallback: "Tell me about X" / "Who is X?"
        if re.search(r"(tell me about|who is|describe|what is .+ about)", ql):
            facts, _ = _entity_facts(entry, ent, root_index)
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
    if key in entry["ambiguous"]:
        return {"answered": False, "how": "ambiguous", "entity": linker.names[ent],
                "attribute": attr, "question": question, "multi_valued": True,
                "warning": "several values are stored for this fact; refusing to pick one"}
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
            prov = _latest_provenance(entry["provenance"], linker.names[ent], attr, root_index)
            if prov: out["provenance"] = prov
            return out
    out = {"answered": True, "how": how, "entity": linker.names[ent],
           "attribute": attr, "value": v, "question": question}
    if how == "fuzzy":
        out["warning"] = "fuzzy entity match — verify the entity is correct before trusting this value"
        out["fuzzy_link"] = True
    prov = _latest_provenance(entry["provenance"], linker.names[ent], attr, root_index)
    if prov: out["provenance"] = prov
    return out
