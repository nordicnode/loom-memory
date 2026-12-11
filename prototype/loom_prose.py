"""The prose grammar: patterns, entity cleaning, sentence shape and documents.

Split out of `loom_core` in round 15; moved without a behaviour change.
"""
import re
from collections import defaultdict

from linkutil import normalize
from loom_countries import COUNTRY_NAMES, _is_country  # noqa: F401
from loom_schema import is_hedged, is_pronoun_subject


# Round 3: one relation has one attribute name. A date written after "born on"
# or "died on" is stored as written; the dob attribute stays a year code (see
# _match_sentence), so the full date also goes to `birthdate`.
_DATE_VALUE = (r"(?:\d{1,2}\s+[A-Za-z]+\s+\d{3,4}|[A-Za-z]+\s+\d{3,4}"
               r"|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{3,4}" + ")")


TEXT_PATTERNS = [
    # --- companies / organisations / places ---
    (r"(?P<e>.+?) (?:was |is )?founded in (?P<v>\d{4})$", "founded"),
    # Round 11: "The CEO of Airbus is Guillaume Faury" names the role, the
    # organisation and the person. The role word is the attribute.
    (r"(?:(?:The|the) )?(?P<a>CEO|CFO|CTO|COO|founder|co-founder|president|chairman"
     r"|chairwoman|director|head) of (?P<e>.+?) (?:is|was) (?P<v>[^.]+)$", None),
    # Round 14: "Barnes and Noble are headquartered in New York" is one company
    # with a plural verb, so the plural form of the verb is accepted here; the
    # subject stays whole (see the guard in _match_sentence).
    (r"(?P<e>.+?) (?:is|was|are|were|has been|have been) headquartered in (?P<v>[^.]+)$", "headquarters"),
    (r"(?P<e>.+?)'s headquarters (?:is|are) in (?P<v>[^.]+)$", "headquarters"),
    (r"(?P<e>.+?) has a population of (?P<v>[\d,]+)$", "population"),
    (r"(?:The )?population of (?P<e>.+?) is (?P<v>[\d,]+)$", "population"),
    (r"The capital of (?P<e>.+?) is (?P<v>[A-Z][^.]+)$", "capital"),
    # "Paris is the capital of France" -> Paris.capital_of = France
    (r"(?P<e>.+?) (?:is|was) the capital of (?P<v>[^.]+)$", "capital_of"),
    # Round 7: "Ada Lovelace is the CEO of Y" is employment. The person is the
    # entity and the organisation is the value, the same direction as
    # "X worked for Y". The role word is not stored.
    (r"(?P<e>.+?) (?:is|was) (?:the )?(?:CEO|CFO|CTO|COO|founder|co-founder|president"
     r"|chairman|chairwoman|director|head) of (?P<v>[^.]+)$", "employer"),
    (r"(?P<e>.+?), (?:the )?CEO of (?P<v>[^.,]+)$", "employer"),
    # --- people ---
    (r"(?P<e>.+?) (?:was |is )?born on (?P<v>" + _DATE_VALUE + r")$", "dob_on"),
    (r"(?P<e>.+?) (?:died|dies|passed away) on (?P<v>" + _DATE_VALUE + r")$", "dod_on"),
    (r"(?P<e>.+?) (?:was |is )?born in (?P<v>[^.]+)$", "birthplace"),
    # Reversed/fronted birthplace forms state the same fact.
    (r"(?P<v>.+?) (?:is|was) the birthplace of (?P<e>.+)$", "birthplace"),
    (r"Born in (?P<v>.+),\s+(?P<e>.+)$", "birthplace"),
    (r"(?P<e>.+?) (?:died|dies|passed away) in (?P<v>[^.]+)$", "deathplace"),
    (r"(?P<e>.+?) (?:worked|works|work|working) (?:for|at) (?P<v>[^.]+)$", "employer"),
    (r"(?P<e>.+?) (?:is |was )?(?:employed by|employed at) (?P<v>[^.]+)$", "employer"),
    (r"(?P<e>.+?) joined (?P<v>.+?) in \d{4}$", "employer"),
    # "Sorbonne employs Marie Curie": organisation first, person second.
    (r"(?P<v>.+?) employs (?P<e>.+)$", "employer"),
    (r"(?P<e>.+?) (?:was |is )?designed by (?P<v>[^.]+)$", "designer"),
    (r"(?P<e>.+?) (?:was |is )?written by (?P<v>[^.]+)$", "author"),
    (r"(?P<e>.+?)'s (?P<a>birthplace|employer|occupation|capital|population|country|designer) is (?P<v>[^.]+)$", None),
    # --- generic location: one relation, one attribute name ---
    # "is in", "is located in", "are situated in" and their past/plural forms
    # all resolve in _match_sentence: country only when the value is a known
    # country name, otherwise the neutral located_in attribute.
    # Round 11: a parenthetical place clause is a fact of its own:
    # "The Louvre, in Paris, holds the Mona Lisa" -> Louvre.located_in = Paris
    (r"(?P<e>[^,]+), in (?P<v>[^,]+),.*$", "is_in"),
    (r"(?P<e>.+?) (?:is|was|are|were|has been|have been) (?:located|situated) in (?P<v>[^.]+)$", "is_in"),
    # Round 11: a place verb states the same relation: stands / sits / lies /
    # is based in
    (r"(?P<e>.+?) (?:stands|stood|sits|sat|lies|lay|is|was) (?:based )?in (?P<v>[^.]+)$", "is_in"),
    (r"(?P<e>.+?) (?:is|was|are|were) in (?P<v>[^.]+)$", "is_in"),
    (r"(?P<e>.+?) is an? (?P<v>[^.]+)$", "occupation"),
]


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
        elif probe[:1].isupper() or t.lower() in {"de", "del", "van", "von", "der", "di", "da", "la", "le", "i", "y", "and", "&"} \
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


# Round 5: "Ada Lovelace was born in Paris in 1815." states two facts. The
# place and the year are split out, so both are stored (below they become
# birthplace + dob, or deathplace + dod).
_PLACE_YEAR = r"-?\d{3,4}"


def _place_and_year(raw):
    """'Paris in 1815' / '1815 in Paris' -> ('1815', 'Paris').

    A bare year gives ('1815', None); a place with no year gives
    (None, 'Paris'). Nothing is dropped either way.
    """
    v = raw.strip().rstrip(".").strip()
    m = re.match(r"^(?P<place>.+?)\s+in\s+(?P<year>" + _PLACE_YEAR + r")$", v)
    if m:
        return m.group("year"), m.group("place")
    m = re.match(r"^(?P<year>" + _PLACE_YEAR + r")\s+in\s+(?P<place>.+)$", v)
    if m:
        return m.group("year"), m.group("place")
    if re.fullmatch(_PLACE_YEAR, v):
        return v, None
    return None, v


def _norm_number(v):
    """'342,669' -> '342669': a thousands comma is punctuation, not a digit.

    Only a value that is nothing but digits and separators is normalised, so a
    place or a name is never changed (round-11 review: the comma used to stay
    in a population value).
    """
    if re.fullmatch(r"-?\d[\d,\s]*", v or ""):
        return re.sub(r"[,\s]", "", v)
    return v


def _clean_value(v):
    v = v.strip().strip(",")
    # Round 6: a question mark is punctuation, never part of a value.
    v = re.sub(r"[?!]+\s*$", "", v).strip()
    v = re.split(r"\s+in\s+\d{4}\b.*$", v)[0]
    v = re.split(r"\s+since\s+\d{4}\b.*$", v)[0]
    # Round 11: "worked at X from 1933" states the same year; the tail is not
    # part of the value.
    v = re.split(r"\s+from\s+\d{4}\b.*$", v)[0]
    v = re.split(r",?\s+and\s+(?:previously|formerly|later)\b.*$", v)[0]
    return _norm_number(v.strip().rstrip(",").strip())


# Round 6: a negated sentence is not a fact. "Ada Lovelace did not work at
# Google" must never become employer=Google, so the sentence is skipped and
# counted (`negations`) instead of stored. A negative claim has no stored
# representation, so skipping it is the honest answer.
_NEGATION_RE = re.compile(r"(?:n't\b|\bnot\b|\bnever\b|\bno\s+longer\b|\bneither\b|\bnor\b)",
                          re.IGNORECASE)


def _is_negated(sentence):
    return bool(_NEGATION_RE.search(sentence))


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
MAX_REPORTED_UNMATCHED = 50

_ABBREV_TOKENS = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs",
                  "etc", "inc", "corp", "ltd", "co", "ave", "blvd", "mt",
                  "ft", "est", "fig", "no", "jan", "feb", "mar", "apr",
                  "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}
# Titles precede a name, so they never end a sentence ("Dr. Dre",
# "St. Marys"). Suffixes and other abbreviations end a phrase: they
# block a boundary only before a lowercase/digit continuation
# ("Apple Inc. in 1942"), not before a capitalised new sentence
# ("Analytical Engines Ltd. Ada Lovelace died...").
_TITLE_ABBREV = {"dr", "mr", "mrs", "ms", "prof", "sr", "jr", "st", "mt", "ft"}


def _split_sentences(line):
    """Split one line into sentence segments (terminal punctuation kept),
    with an abbreviation/initial guard so "Dr. Dre", "Martin M. X" and
    "Washington, D.C." stay in one segment. A plain split on ". " broke
    initials into fragments ("Wattenberg works at Google" as a sentence),
    and a sentence-final single letter ("...worked for Y. Marie...") is
    not an initial when preceded by a lowercase function word."""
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
                if tok in _TITLE_ABBREV:
                    is_boundary = False
                elif tok in _ABBREV_TOKENS:
                    k2 = j
                    while k2 < n and line[k2].isspace():
                        k2 += 1
                    nxt = line[k2] if k2 < n else ""
                    if nxt.islower() or nxt.isdigit():
                        is_boundary = False
                elif len(tok) == 1:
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


_COREF_PRONOUNS = {"he", "she", "they", "it"}


def _entity_candidates(raw, plural=None):
    """Every entity a subject names: "Lyon, Nice and Marseille" is three.

    A list in the subject expands, so a list never becomes one entity
    (round-11 review). A comma is a list by itself. Without a comma, "and"
    separates names only when the sentence's verb is plural ("are", "were",
    "have"): "Lyon and Nice are in France" is two places, while "Barnes and
    Noble was founded in 1893" keeps one name (round-13 review). When the
    agreement is unknown the name stays whole, so nothing is guessed.
    """
    raw = str(raw).strip().strip(",")
    if "," not in raw:
        if plural is True and re.search(r"\s+and\s+", raw):
            parts = [p.strip() for p in re.split(r"\s+and\s+", raw) if p.strip()]
        else:
            return [_clean_entity(raw)]
    else:
        parts = [p.strip() for p in re.split(r",\s*(?:and\s+)?|\s+and\s+", raw) if p.strip()]
    out = []
    for p in parts:
        cand = _clean_entity(p)
        if not cand or not any(t[:1].isupper() for t in cand.split()):
            continue
        if is_pronoun_subject(cand) or cand in out:
            continue
        out.append(cand)
    return out or [_clean_entity(raw)]


def _and_clauses(s):
    """"X was born in London and died in Wilmslow" offers one split.

    A split is offered only where the text after "and" starts with a lower-case
    word (a verb), so a list of names ("Lyon, Nice and Marseille") and a person
    pair ("Ada Lovelace and Charles Babbage") are never split (round 11).
    """
    out = []
    for m in re.finditer(r"\s+and\s+", s):
        head, tail = s[:m.start()].strip(), s[m.end():].strip()
        if head and tail and tail.split()[0][:1].islower():
            out.append((head, tail))
    return out


def _match_sentence(sentence, _depth=0):
    """-> list of (entity, attribute, value) rows for one sentence, or None.

    Usually one row. A written-out date of birth gives two: `dob` (the year,
    the lattice's year code) and `birthdate` (the date exactly as written),
    so no part of the user's text is thrown away. A birth or death that names
    both a place and a year also gives two rows (round-5 review).
    A trailing period is optional (pasted notes often omit it).

    Round 11: a subject list gives one row per entity, and two relations in one
    sentence ("was born in London and died in Wilmslow") give both rows."""
    s = sentence.strip().rstrip(".")
    if not s or s.endswith("?"):
        return None  # a question is not a fact (round-6 review)
    if _depth == 0 and " and " in s:
        # second clause keeps the subject named in the first: "X was born in
        # London and died in Wilmslow" states two facts about X
        for head, tail in _and_clauses(s):
            head_rows = _match_sentence(head, 1)
            if not head_rows:
                continue
            subjects = []
            for ent, _a, _v in head_rows:
                if ent not in subjects:
                    subjects.append(ent)
            if len(subjects) != 1:
                continue
            tail_rows = _match_sentence(subjects[0] + " " + tail, 1)
            if tail_rows:
                return list(head_rows) + list(tail_rows)
    for pat, attr in TEXT_PATTERNS:
        m = re.match(pat, s)
        if not m:
            continue
        a = str(attr or m.group("a")).strip().lower()
        v = _clean_value(m.group("v"))
        if not v:
            continue
        # Round 13: the verb tells a list from a name. A plural verb
        # (are / were / have) after an "and" subject means several subjects;
        # a singular verb (is / was / has) means one name. Look right after the
        # subject first, then in the whole sentence, because a greedy subject
        # capture can swallow the verb ("Paris and Lyon were founded in 1800").
        plural = None
        for text in (s[m.end("e"):], s):
            vm = re.search(r"\b(are|were|have|is|was|has)\b", text)
            if vm:
                plural = vm.group(1) in {"are", "were", "have"}
                break
        if plural and a in ("headquarters", "employer"):
            # Round 14: a company name holds "and" (Procter and Gamble, Barnes
            # and Noble). A headquarters or employer sentence never splits its
            # subject, even with a plural verb, so the fact is stored and the
            # name stays one entity. A list of two companies in such a sentence
            # is stored as one name: a miss, never a wrong fact.
            plural = False
        ents = [e for e in _entity_candidates(m.group("e"), plural)
                if e and e.lower() not in {"the", "a", "an"}]
        if not ents:
            continue
        if a == "is_in":
            # a country only when the object really is one, never a guess
            if _is_country(v):
                # "Lyon is located in France" states two true facts: the place
                # and the country. Both are stored, so either question answers
                # (round-11 review: the list line stored nothing).
                return ([(e, "country", v) for e in ents]
                        + [(e, "located_in", v) for e in ents])
            return [(e, "located_in", v) for e in ents]
        if a in ("dob_on", "dod_on"):
            written = m.group("v").strip()
            ym = re.search(r"\d{4}", written) or re.search(r"\d{3}", written)
            if not ym:
                continue  # a date with no year is not a date of birth/death
            if a == "dob_on":
                year = str(int(ym.group(0)))
                return ([(e, "dob", year) for e in ents]
                        + [(e, "birthdate", written) for e in ents])
            return [(e, "dod", written) for e in ents]
        if a in ("birthplace", "deathplace"):
            # "was born in 1867" is a birth year, not a place; "born in Paris
            # in 1815" is both a place and a year. Keep every fact stated.
            year, place = _place_and_year(m.group("v"))
            place = _clean_value(place) if place else None
            out = []
            for e in ents:
                if place:
                    out.append((e, a, place))
                if year:
                    out.append((e, "dob" if a == "birthplace" else "dod", str(int(year))))
            if out:
                return out
            continue
        if a in ("dob", "dod") and not re.fullmatch(r"-?\d{1,5}", v):
            continue
        if a == "occupation":
            # guard the loose is-a pattern: occupation values are short
            # common-noun phrases ("teacher"), not proper descriptions
            # ("famous landmark in Paris")
            vtoks = v.split()
            if len(vtoks) > 4 or any(t[:1].isupper() and not t.isupper() for t in vtoks[1:]):
                continue
        return [(e, a, v) for e in ents]
    return None


_MD_HEADING = re.compile(r"#{1,6}\s")
_MD_BULLET = re.compile(r"(?:[-*+]|\d{1,2}[.)])\s+")
_MD_URL = re.compile(r"(?:https?://|www\.)", re.I)
_MD_CODE = re.compile(r"^[A-Za-z_][\w.]*\s*\(.*\)\s*$")


def document_lines(text):
    """Split a document into content lines and skip the markdown blocks.

    -> (lines, skipped_blocks, kinds), where lines is [(lineno, text, para)].
    A heading, a code fence and its body, a table row and a line that carries a
    URL are not read as sentences; each is counted, so a report can say what it
    skipped instead of losing it silently. The marker of a bullet or a numbered
    item is stripped, so the sentence under it is read like any other line.
    A blank line still ends the paragraph (round-14 review).
    """
    lines, kinds = [], defaultdict(int)
    para, fence = 0, False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        ln = raw.strip()
        if not ln:
            para += 1
            continue
        if ln.startswith("```") or ln.startswith("~~~"):
            fence = not fence
            kinds["code_fence"] += 1
            para += 1
            continue
        if fence:
            kinds["code"] += 1
            continue
        if _MD_HEADING.match(ln):
            kinds["heading"] += 1
            continue
        if ln.startswith("|") or ln.endswith("|"):
            kinds["table_row"] += 1
            continue
        if _MD_CODE.match(ln):
            # a bare call line is code a fence did not cover, not a claim
            kinds["code"] += 1
            continue
        if _MD_URL.search(ln):
            kinds["url"] += 1
            continue
        m = _MD_BULLET.match(ln)
        if m:
            ln = ln[m.end():].strip()
            if not ln:
                continue
        lines.append((lineno, ln, para))
    return lines, sum(kinds.values()), dict(kinds)
