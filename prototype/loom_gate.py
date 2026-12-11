"""LOOM gate: validate extractor candidates against source text.

Pure stdlib. No model imports. A candidate is stored only when its quote
is an exact substring of the source text, the entity and value sit
verbatim inside that quote, the line is not negated, hedged or a
question, the entity is not a pronoun, the attribute is known, and the
confidence clears the threshold. Rejected candidates are never repaired.

Checks in order: missing-field, quote-not-in-text, entity-not-in-quote,
value-not-in-quote, question, negated, hedged, pronoun,
unknown-attribute, low-confidence.
"""
import re

PRONOUNS = {"she", "he", "it", "they", "her", "his", "hers", "their",
            "theirs", "this", "that"}

NEGATED_TOKENS = {"never", "not", "no", "formerly", "former"}
NEGATED_PHRASES = ("no longer", "never worked", "never employed",
                   "formerly worked", "former employer")

HEDGED = {"may", "might", "could", "perhaps", "possibly", "probably",
          "maybe", "seems", "appears", "allegedly", "reportedly",
          "unconfirmed", "uncertain"}

_TOKEN_RE = re.compile(r"[a-z]+(?:'[a-z]+)?")


def _tokens(text):
    return _TOKEN_RE.findall(text.lower())


def _has_negation(quote):
    low = quote.lower().replace(chr(8217), "'")
    toks = _tokens(low)
    if "n't" in low:
        return True
    if any(t.endswith("n't") for t in toks):
        return True
    for phrase in NEGATED_PHRASES:
        if phrase in low:
            return True
    return bool(set(toks) & NEGATED_TOKENS)


_HEDGE_SENTENCE_INITIAL = {"probably", "perhaps", "maybe", "reportedly",
                           "allegedly", "possibly"}


def _has_hedge(quote):
    # Case-aware: a capitalised "May" mid-sentence is a surname or month,
    # not the modal hedge. Lowercase hedges always count; capitalised
    # adverbs count only sentence-initially.
    for idx, m in enumerate(re.finditer(r"[A-Za-z]+", quote)):
        w = m.group(0)
        lw = w.lower()
        if lw in HEDGED and (w.islower()
                             or (idx == 0 and lw in _HEDGE_SENTENCE_INITIAL)):
            return True
    return False


def check_quote(text, quote, entity, value, attribute, known_attrs=None,
                confidence=None, threshold=0.5):
    """Return (ok, reason, detail). reason is None when ok."""
    if quote is None or entity is None or value is None or attribute is None:
        return False, "missing-field", "missing required field"
    q = str(quote)
    e = str(entity).strip()
    v = str(value).strip()
    a = str(attribute).strip()
    if not q.strip() or not e or not v or not a:
        return False, "missing-field", "empty required field"
    src = "" if text is None else str(text)
    if q not in src:
        return False, "quote-not-in-text", "quote is not an exact substring of text"
    if e not in q:
        return False, "entity-not-in-quote", "entity %r not verbatim in quote" % e
    if v not in q:
        return False, "value-not-in-quote", "value %r not verbatim in quote" % v
    if q.strip().endswith("?"):
        return False, "question", "quote is a question"
    if _has_negation(q):
        return False, "negated", "quote is negated"
    if _has_hedge(q):
        return False, "hedged", "quote is hedged"
    if e.lower() in PRONOUNS:
        return False, "pronoun", "entity %r is a pronoun" % e
    if known_attrs is not None:
        known_lower = {str(x).lower() for x in known_attrs}
        if a.lower() not in known_lower:
            hint = ", ".join(sorted(str(x) for x in known_attrs))
            return False, "unknown-attribute", (
                "unknown attribute %r; known attributes: %s" % (a, hint))
    conf = 1.0 if confidence is None else confidence
    try:
        conf_f = float(conf)
    except (TypeError, ValueError):
        return False, "low-confidence", "invalid confidence %r" % (confidence,)
    if conf_f < threshold:
        return False, "low-confidence", (
            "confidence %s below threshold %s" % (conf_f, threshold))
    return True, None, ""


def validate_candidates(text, candidates, known_attrs=None, threshold=0.5):
    """Validate candidates against text.

    Returns {"accepted": [...], "rejected": [{"index", "reason",
    "detail", "candidate"}]}. Accepted entries are the candidate dicts
    unchanged. Missing entity/attribute/value/quote yields reason
    "missing-field".
    """
    accepted = []
    rejected = []
    for i, cand in enumerate(candidates or []):
        if not isinstance(cand, dict):
            rejected.append({"index": i, "reason": "missing-field",
                             "detail": "candidate is not an object",
                             "candidate": cand})
            continue
        entity = cand.get("entity")
        attribute = cand.get("attribute")
        value = cand.get("value")
        quote = cand.get("quote")
        if entity is None or attribute is None or value is None or quote is None:
            missing = [k for k in ("entity", "attribute", "value", "quote")
                       if cand.get(k) is None]
            rejected.append({"index": i, "reason": "missing-field",
                             "detail": "missing field(s): " + ", ".join(missing),
                             "candidate": cand})
            continue
        ok, reason, detail = check_quote(
            text, quote, entity, value, attribute, known_attrs,
            cand.get("confidence"), threshold)
        if ok:
            accepted.append(cand)
        else:
            rejected.append({"index": i, "reason": reason,
                             "detail": detail, "candidate": cand})
    return {"accepted": accepted, "rejected": rejected}


def apply_candidates(store, text, candidates, extractor="grammar",
                     threshold=0.5, source=None):
    """Validate candidates, then store the accepted ones via loom_core.

    Delegates storage to loom_core.ingest_triples (lazy import inside
    this function, so this module stays importable without the store
    stack). Rejected candidates are never repaired or stored. Returns
    {"ok", "store", "extractor", "accepted", "rejected", "stored",
    "store_result"}.
    """
    import loom_core  # lazy: keeps loom_gate importable on its own

    # Validate against the store's known attributes when it exists, so
    # the accepted set here matches what storage will gate again.
    known_attrs = None
    try:
        man0, _lat0 = loom_core.load_store(store)
        known_attrs = list(man0["attrs"])
    except Exception:
        known_attrs = None
    result = validate_candidates(text, candidates, known_attrs=known_attrs,
                                  threshold=threshold)
    accepted = result["accepted"]
    rejected = result["rejected"]
    summary = {"ok": True, "store": store, "extractor": extractor,
               "accepted": accepted, "rejected": rejected,
               "n_accepted": len(accepted), "n_rejected": len(rejected),
               "stored": 0, "store_result": None}
    if not accepted:
        return summary
    ingest_triples = getattr(loom_core, "ingest_triples", None)
    if ingest_triples is not None:
        # Pass the full accepted candidates (with quote/confidence) and
        # the source text: ingest_triples re-gates them, and conflicts
        # there store nothing -- so "stored" must come from its result,
        # not from len(accepted).
        out = ingest_triples(store, text=text, candidates=accepted,
                             extractor=extractor, threshold=threshold,
                             source=source)
        summary["store_result"] = out
        summary["stored"] = int(out.get("stored", 0)) if isinstance(out, dict) else 0
        return summary
    # No ingest_triples on this loom_core: build a fresh store when none
    # exists yet, otherwise update facts one by one.
    try:
        loom_core.load_store(store)
        store_exists = True
    except Exception:
        store_exists = False
    if not store_exists and hasattr(loom_core, "ingest_people"):
        people = {}
        attrs = []
        for c in accepted:
            people.setdefault(c["entity"], {"name": c["entity"]})
            people[c["entity"]].setdefault(c["attribute"], []).append(c["value"])
            if c["attribute"] not in attrs:
                attrs.append(c["attribute"])
        summary["store_result"] = loom_core.ingest_people(people, attrs, store)
        summary["stored"] = len({(c["entity"], c["attribute"], c["value"]) for c in accepted})
        return summary
    results = []
    stored = 0
    for c in accepted:
        try:
            r = loom_core.update_fact(
                store, c["entity"], c["attribute"], c["value"],
                create_entity=True, create_attribute=True,
                source=source, confidence=c.get("confidence"))
        except Exception as exc:
            results.append({"candidate": c, "error": str(exc)})
            continue
        results.append(r)
        stored += 1
    summary["store_result"] = results
    summary["stored"] = stored
    return summary
