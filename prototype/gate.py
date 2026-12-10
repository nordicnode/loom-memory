"""The verification gate: a fact may enter the store only when the text proves it.

A smarter parser proposes candidates; this module decides. A candidate carries
the entity, the attribute, the value, and the `quote` of the source text it was
read from. The gate accepts it only when every rule below holds, and rejects it
with a reason when one does not:

  quote-not-in-text   the quote, compared after whitespace and case
                      normalisation, is not a substring of the source
  entity-not-in-quote the entity text is not inside the quote
  value-not-in-quote  the value text is not inside the quote
  negated             the quote denies the fact ("is not", "no longer")
  hedged              the quote hedges ("reportedly", "perhaps")
  question            the quote asks instead of stating
  pronoun             the subject is a bare pronoun ("She worked for ...")
  unknown-attribute   the store and the grammar do not know this relation
  low-confidence      the candidate's own confidence is below the threshold
  incomplete-candidate the candidate has no entity, attribute, value or quote

The comparison is deliberately narrow: whitespace and case only. A quote that
differs in a word, a digit or a diacritic is not the source, so it proves
nothing. A rejection is reported and the candidate is thrown away -- it is
never repaired, and no rejected candidate reaches the store (round-15 review).

Nothing here writes: `loom_core.ingest_triples` calls the gate and stores what
it accepted.
"""
import re

REASONS = ("incomplete-candidate", "quote-not-in-text", "entity-not-in-quote",
           "value-not-in-quote", "negated", "hedged", "question", "pronoun",
           "unknown-attribute", "low-confidence")

# Round 15: the same idea as the store's negation rule, kept local so the gate
# can be read, tested and changed on its own.
_NEGATION_RE = re.compile(r"(?:n't\b|\bnot\b|\bnever\b|\bno\s+longer\b|\bneither\b|\bnor\b)",
                          re.IGNORECASE)
_HEDGE_RE = re.compile(
    r"\b(?:according\s+to|reportedly|apparently|supposedly|allegedly|unconfirmed"
    r"|presumably|perhaps|possibly|probably|rumou?rs?"
    r"|sources?\s+(?:say|says|said|suggest|suggests|claim|claims)"
    r"|some\s+sources?|it\s+is\s+(?:claimed|said|believed|reported)"
    r"|i\s+(?:think|believe)|we\s+(?:think|believe)"
    r"|(?:may|might|must|could)\s+(?:have|be|has)\b|might|could"
    r"|seems?|there\s+may\s+be)\b", re.IGNORECASE)
_PRONOUNS = {"i", "you", "he", "she", "it", "we", "they", "his", "her", "its",
             "their", "them", "him", "us", "me", "my", "our", "your", "this",
             "that", "these", "those"}


def normalise(s):
    """Case and whitespace only: the one comparison the gate allows."""
    return re.sub(r"\s+", " ", str(s or "").lower()).strip()


class Source(object):
    """The source text, indexed so a 20k-line check stays cheap.

    A quote is usually a whole line, so the lines are held as a set of
    normalised strings: a hit is one dictionary lookup. A quote that is only
    part of a line falls back to a substring search over the whole text, which
    is the rare case and still exact.
    """

    def __init__(self, text):
        self.text = str(text or "")
        self.norm = normalise(self.text)
        self.lines = {}
        for line in self.text.splitlines():
            n = normalise(line)
            if n:
                self.lines.setdefault(n, line)

    def has(self, quote):
        q = normalise(quote)
        if not q:
            return False
        if q in self.lines:
            return True
        return q in self.norm


def _inside(needle, haystack_norm):
    n = normalise(needle)
    return bool(n) and n in haystack_norm


def _confidence(cand):
    try:
        return float(cand.get("confidence", 1.0))
    except (TypeError, ValueError):
        return 0.0


def check(cand, source, known_attrs, aliases=None, min_confidence=0.6,
          create_attribute=False):
    """-> (reason, detail) for a rejected candidate, or (None, None) to accept.

    The order is the order in the docstring and in docs/CLI.md: the text proof
    first, then the sentence form, then the schema, then confidence. The first
    rule that fails is the reason, so a rejection is one clear message.
    """
    if not isinstance(cand, dict):
        return "incomplete-candidate", "candidate is not a JSON object"
    entity = str(cand.get("entity") or "").strip()
    attr = str(cand.get("attribute") or "").strip()
    value = "" if cand.get("value") is None else str(cand.get("value")).strip()
    quote = str(cand.get("quote") or "").strip()
    missing = [k for k, v in (("entity", entity), ("attribute", attr),
                              ("value", value), ("quote", quote)) if not v]
    if missing:
        return "incomplete-candidate", "missing " + ", ".join(missing)

    if not source.has(quote):
        return "quote-not-in-text", f"quote is not in the source text: {quote[:120]!r}"
    qn = normalise(quote)
    if not _inside(entity, qn):
        return "entity-not-in-quote", f"entity {entity!r} is not inside the quote"
    if not _inside(value, qn):
        return "value-not-in-quote", f"value {value!r} is not inside the quote"

    if _NEGATION_RE.search(quote):
        return "negated", "the quote denies the fact, so there is nothing to store"
    if _HEDGE_RE.search(quote):
        return "hedged", "the quote hedges, so the fact is not certain enough to store"
    if quote.rstrip().endswith("?"):
        return "question", "the quote asks a question, it does not state the fact"
    first = quote.split()[0].strip(".,!?\"'").lower()
    if first in _PRONOUNS:
        return "pronoun", (f"the subject {first!r} is a bare pronoun; name the entity "
                           f"in the quote")

    key = attr.lower()
    canon = str((aliases or {}).get(key, key)).lower()
    known = {str(a).lower() for a in (known_attrs or ())}
    known |= {str(a).lower() for a in (aliases or {})}
    if canon not in known and not create_attribute:
        close = _close_attributes(canon, known)
        if close:
            hint = "did you mean: " + ", ".join(close) + "?"
        else:
            some = sorted(known)[:6]
            hint = "known attributes: " + ", ".join(some) + (" ..." if len(known) > len(some) else "")
        return "unknown-attribute", (f"attribute {attr!r} is not known here; {hint} "
                                     f"pass --create-attribute to add it")

    if _confidence(cand) < float(min_confidence):
        return "low-confidence", (f"confidence {_confidence(cand):.2f} is below the "
                                  f"threshold {float(min_confidence):.2f}")
    return None, None


def _close_attributes(name, known, limit=4):
    """The known attributes closest to a mistyped one, so a hint is useful."""
    import difflib
    hits = difflib.get_close_matches(name, sorted(known), n=limit, cutoff=0.6)
    if not hits and name:
        hits = [k for k in sorted(known) if k.startswith(name[:4])][:limit]
    return hits
