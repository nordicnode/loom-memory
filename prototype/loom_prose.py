"""LOOM prose extraction: built-in grammar patterns for simple fact
sentences, plus the entity/value cleaners used by every extractor.

Pure stdlib (re only). Moved out of loom_core (round 16) with
loom_core re-exporting the names other modules import from it
(extract_text_facts, _clean_entity, _clean_value,
NEGATION_PHRASES), so no caller changed.
"""
import re


TEXT_PATTERNS = [
    (r"(?P<e>.+?) was founded in (?P<v>\d{4})", "founded"),
    (r"(?P<e>.+?) is headquartered in (?P<v>.+?)\.\s*$", "headquarters"),
    (r"(?P<e>.+?)'s headquarters (?:is|are) in (?P<v>.+?)\.\s*$", "headquarters"),
    (r"(?P<e>.+?) has a population of (?P<v>[\d,]+)", "population"),
    (r"(?:The )?population of (?P<e>.+?) is (?P<v>[\d,]+)", "population"),
    (r"The capital of (?P<e>.+?) is (?P<v>[A-Z].+?)\.\s*$", "capital"),
    (r"(?P<e>.+?), (?:the )?CEO of (?P<v>[^.,]+?)(?:,|\.)", "employer"),
    (r"(?P<e>.+?) was born in (?P<v>.+?)\.\s*$", "birthplace"),
    (r"(?P<v>.+?) is the birthplace of (?P<e>.+?)\.\s*$", "birthplace"),
    (r"Born in (?P<v>.+),\s+(?P<e>.+?)\.\s*$", "birthplace"),
    (r"(?P<e>.+?) works at (?P<v>.+?)\.\s*$", "employer"),
    (r"(?P<e>.+?) works for (?P<v>.+?)\.\s*$", "employer"),
    (r"(?P<e>.+?) is employed by (?P<v>.+?)\.\s*$", "employer"),
    (r"(?P<e>.+?) joined (?P<v>.+?) in \d{4}\.\s*$", "employer"),
    (r"(?P<v>.+?) employs (?P<e>.+?)\.\s*$", "employer"),
    (r"(?P<e>.+?)'s (?P<a>birthplace|employer|occupation|capital|population) is (?P<v>.+?)\.\s*$", None),
    (r"(?P<e>.+?) is a (?P<v>[^.]+?)\.", "occupation"),
]

# Lines that assert nothing extractable (mirrors loom_gate's checks).
# extract_text_facts feeds the direct ingest-text path, which has no
# gate downstream, so these lines must never produce facts here either.
_PRONOUN_ENTITIES = {"she", "he", "it", "they", "her", "his", "hers",
                     "their", "theirs", "this", "that"}
_HEDGE_WORDS = {"may", "might", "could", "perhaps", "possibly", "probably",
                "maybe", "seems", "appears", "allegedly", "reportedly",
                "unconfirmed", "uncertain"}
_NEGATION_RE = re.compile(r"\b(?:never|not|no|formerly|former)\b|n't", re.IGNORECASE)
_BORN_YEAR_IN_RE = re.compile(r"\bborn in .+?\bin\s+(\d{4})\b", re.IGNORECASE)
# Hedging adverbs that still hedge when capitalised sentence-initially;
# modal "May/Might/Could" capitalised mid-sentence are usually names
# (surname May) or months, not hedges.
_HEDGE_SENTENCE_INITIAL = {"probably", "perhaps", "maybe", "reportedly",
                           "allegedly", "possibly"}
_ABBREV_TOKENS = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs",
                  "etc", "inc", "corp", "ltd", "co", "ave", "blvd", "mt",
                  "ft", "est", "fig", "no", "jan", "feb", "mar", "apr",
                  "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}


def _line_asserts_nothing(ln):
    if ln.rstrip().endswith("?"):
        return True
    if _NEGATION_RE.search(ln):
        return True
    for idx, m in enumerate(re.finditer(r"[A-Za-z]+", ln)):
        w = m.group(0)
        lw = w.lower()
        if lw in _HEDGE_WORDS and (w.islower()
                                   or (idx == 0 and lw in _HEDGE_SENTENCE_INITIAL)):
            return True
    return False


def _sentence_segments(line):
    """Split one line into sentence segments (terminal punctuation kept),
    with an abbreviation/initial guard so "Dr. Dre", "Martin M. X" and
    "Washington, D.C." stay in one segment. Pattern anchors ($-ended)
    rely on this to allow internal periods in names and places."""
    segs, start, i, n = [], 0, 0, len(line)
    while i < n:
        if line[i] in ".!?":
            j = i + 1
            while j < n and line[j] in ".!?":
                j += 1
            is_boundary = j >= n or line[j].isspace()
            if line[i] == "." and j == i + 1 and is_boundary:
                k = i
                while k > start and line[k - 1].isalpha():
                    k -= 1
                tok = line[k:i].lower()
                if tok in _ABBREV_TOKENS:
                    is_boundary = False
                elif len(tok) == 1:
                    # Initial ("Martin M. Wattenberg") vs sentence-final
                    # single letter ("...worked for Y. Marie..."): only
                    # an initial when preceded by sentence start or a
                    # capitalised word, not by a lowercase function word.
                    p = k - 1
                    while p >= start and not line[p].isalpha():
                        p -= 1
                    prev_end = p + 1
                    while p >= start and line[p].isalpha():
                        p -= 1
                    prev = line[p + 1:prev_end]
                    if not prev or prev[:1].isupper():
                        is_boundary = False
            if is_boundary:
                segs.append(line[start:j])
                start = i = j
                continue
            i = j
            continue
        i += 1
    if start < n:
        segs.append(line[start:])
    return [s.strip() for s in segs if s.strip()]

_HONORIFICS = {"dr", "mr", "mrs", "ms", "prof", "professor", "sir", "dame", "rev"}


def _clean_entity(raw):
    """Reduce a greedy captured prefix to its main proper-noun span."""
    toks = [t.strip(",") for t in raw.strip().split()]
    spans, cur = [], []
    for t in toks:
        probe = t.lstrip("([{")
        if t.lower() in {"the", "a", "an"}:
            # sentence-initial article is never part of the entity span
            # ("The population of Lyon..." must not yield entity "The")
            if cur: spans.append(cur)
            cur = []
        elif probe[:1].isupper() or t.lower() in {"de", "del", "van", "von", "der", "di", "da", "la", "le", "i", "y", "of"} \
                or ("'" in t and any(c.isupper() for c in t)):
            cur.append(t)
        else:
            if cur: spans.append(cur)
            cur = []
    if cur: spans.append(cur)
    if not spans:
        return raw.strip().strip(",")
    best = max(spans, key=lambda sp: (sum(1 for t in sp if t[:1].isupper()), len(sp)))
    while best and best[0].strip(".").lower() in _HONORIFICS:
        best = best[1:]
    return " ".join(best).strip(", ")


def _clean_value(v):
    v = v.strip().strip(",")
    v = re.split(r"\s+in\s+\d{4}\b.*$", v)[0]
    v = re.split(r"\s+since\s+\d{4}\b.*$", v)[0]
    v = re.split(r",?\s+and\s+(?:previously|formerly|later)\b.*$", v)[0]
    return v.strip().rstrip(",").strip()


def extract_text_facts(text):
    rows, matched = [], 0
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        if " | " in ln:
            parts = [x.strip() for x in ln.split(" | ")]
            if len(parts) == 3:
                rows.append({"entity": parts[0], "attribute": parts[1], "value": parts[2]}); matched += 1; continue
        hit = False
        for seg in _sentence_segments(ln):
            if _line_asserts_nothing(seg):
                continue
            for pat, attr in TEXT_PATTERNS:
                m = re.match(pat, seg)
                if m:
                    a = attr or m.group("a")
                    v = _clean_value(m.group("v"))
                    ent = _clean_entity(m.group("e"))
                    if not ent or ent.lower() in {"the", "a", "an"} or ent.lower() in _PRONOUN_ENTITIES:
                        continue
                    if a == "birthplace" and re.fullmatch(r"\d{4}", v):
                        a = "dob"  # "was born in 1867" is a birth year, not a place
                    if a == "occupation" and "is a (?P<v>" in pat:
                        # guard the loose is-a pattern: occupation values are
                        # short common-noun phrases ("teacher"), not proper
                        # descriptions ("famous landmark in Paris")
                        vtoks = v.split()
                        if len(vtoks) > 4 or any(t[:1].isupper() and not t.isupper() for t in vtoks[1:]):
                            continue
                    rows.append({"entity": ent, "attribute": a, "value": v})
                    if a == "birthplace":
                        # "was born in Warsaw in 1867" carries two facts; the
                        # year used to be cleaned out of the value and lost.
                        ym = _BORN_YEAR_IN_RE.search(seg)
                        if ym:
                            rows.append({"entity": ent, "attribute": "dob", "value": ym.group(1)})
                    hit = True; break
        matched += int(hit)
    return rows, {"lines": len(lines), "matched": matched, "unmatched": len(lines) - matched, "facts": len(rows)}



NEGATION_PHRASES = ["no longer", "never worked", "never employed", "does not work",
                    "did not work", "formerly worked", "former employer"]
