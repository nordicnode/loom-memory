"""Shared name-linking utilities for LOOM (extracted from realworld.py v3).

Unicode-normalising entity linker with abstention: exact normalised match,
token/subset matching, single-token (surname) and initial+surname forms,
then trigram fuzzy fallback. Ambiguous mentions return (None, "ambiguous")
-- callers must treat that as abstention, never guess.
"""
import re, unicodedata
from collections import Counter, defaultdict


def normalize(s):
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def trigrams(s):
    s = " " + s + " "
    return {s[i:i+3] for i in range(len(s)-2)} or {s}


class Linker2:
    def __init__(self, persons, prebuilt=None):
        self.names = [e["name"] for e in persons]
        self.norm = [normalize(e["name"]) for e in persons]
        if prebuilt is not None:  # dict with exact/token/tri mappings (persisted indexes)
            self.exact = defaultdict(list, {k: list(v) for k, v in prebuilt["exact"].items()})
            self.token_idx = defaultdict(list, {k: list(v) for k, v in prebuilt["token"].items()})
            self.tri_idx = defaultdict(list, {k: list(v) for k, v in prebuilt["tri"].items()})
            return
        self.exact = defaultdict(list)
        self.token_idx = defaultdict(list)
        self.tri_idx = defaultdict(list)
        for i, nm in enumerate(self.norm):
            self.exact[nm].append(i)
            for tok in sorted(set(nm.split())):
                self.token_idx[tok].append(i)
            for t in sorted(trigrams(nm)):
                self.tri_idx[t].append(i)

    # lookup interface (PersistedLinker implements the same three methods)
    def exact_lookup(self, norm_name):
        return self.exact.get(norm_name, [])

    def token_persons(self, tok):
        return self.token_idx.get(tok, [])

    def tri_persons(self, t):
        return self.tri_idx.get(t, [])

    def link(self, mention):
        """-> (person_idx or None, how) ; how in exact/token/fuzzy/ambiguous/abstain"""
        m = normalize(mention)
        lst = self.exact_lookup(m)
        if lst:
            return (lst[0], "exact") if len(lst) == 1 else (None, "ambiguous")
        toks = m.split()
        if len(toks) == 2 and len(toks[0]) == 1:
            cand = [i for i in self.token_persons(toks[1]) if self.norm[i].split() and self.norm[i].split()[0].startswith(toks[0])]
            if len(cand) == 1: return cand[0], "token"
            if len(cand) > 1: return None, "ambiguous"
        if len(toks) == 1:
            lst = self.token_persons(toks[0])
            if lst:
                return (lst[0], "token") if len(lst) == 1 else (None, "ambiguous")
        if toks:
            tok_lists = [self.token_persons(t) for t in toks]
            if all(tok_lists):
                cand = set(tok_lists[0])
                for tl in tok_lists[1:]: cand &= set(tl)
                if len(cand) == 1: return cand.pop(), "token"
                if len(cand) > 1: return None, "ambiguous"
        tg = trigrams(m)
        cand = Counter()
        for t in sorted(tg):
            for i in self.tri_persons(t): cand[i] += 1
        best, bestj = None, 0.0
        for i, _ in cand.most_common(200):
            tn = trigrams(self.norm[i])
            j = len(tg & tn) / max(1, len(tg | tn))
            if j > bestj: bestj, best = j, i
        return (best, "fuzzy") if bestj >= 0.45 else (None, "abstain")

def link_exact_token(linker, mention):
    m = normalize(mention)
    lst = linker.exact_lookup(m)
    if lst:
        return (lst[0], "exact") if len(lst) == 1 else (None, "ambiguous")
    toks = m.split()
    if toks:
        tok_lists = [linker.token_persons(t) for t in toks]
        if all(tok_lists):
            cand = set(tok_lists[0])
            for tl in tok_lists[1:]: cand &= set(tl)
            if len(cand) == 1: return cand.pop(), "token"
            if len(cand) > 1: return None, "ambiguous"
    return None, "abstain"

ATTR_SYNONYMS = {
    "birthplace": ["birthplace", "born", "from", "hometown", "city"],
    "employer": ["employ", "work", "job", "compan"],
    "dob": ["date", "when", "year", "born on", "how old"],
    "capital": ["capital"],
    "population": ["population", "inhabitant", "residents"],
    "occupation": ["occupation", "job", "profession", "does for a living"],
    "author": ["author", "written by", "wrote"],
    "country": ["country"],
}


def parse_attr_for(q, attrs):
    """Attribute selection for arbitrary store attributes. Legacy wikidata
    behaviour is preserved when attrs are the default three; otherwise
    match attribute names/synonyms against question tokens."""
    ql = q.lower()
    if list(attrs) == ["birthplace", "employer", "dob"]:
        return parse_attr(q)
    best, best_score = 0, -1
    qtoks = set(re.findall(r"[a-z]+", ql))
    for i, a in enumerate(attrs):
        keys = ATTR_SYNONYMS.get(a, [a.lower()])
        score = 0
        for k in keys:
            if " " in k:
                score += 2 if k in ql else 0
            elif k in qtoks:
                score += 1
        # attribute name itself as token(s)
        for t in re.findall(r"[a-z]+", a.lower()):
            if t in qtoks: score += 2
        if score > best_score:
            best, best_score = i, score
    return best


def parse_attr(q):
    ql = q.lower()
    if "when" in ql or "date" in ql or "year" in ql or "how old" in ql or "born on" in ql: return 2
    if "employ" in ql or "work" in ql or "job" in ql or "compan" in ql: return 1
    return 0


PARTICLES = {"de", "del", "van", "von", "der", "den", "di", "da", "la", "le", "bin", "al", "ter", "ten", "i", "y", "e", "o", "a", "do", "dos", "das", "della", "du", "lo", "el"}

def capital_spans(q):
    toks = q.replace("?", "").split()
    spans, cur = [], []
    def flush():
        if cur: spans.append(" ".join(cur))
    for t in toks:
        tt = t.strip(",.\"")
        if tt.endswith("'s"): tt = tt[:-2]
        if tt[:1].isupper():
            cur.append(tt)
        elif tt.lower() in PARTICLES and cur:
            cur.append(tt)
        else:
            flush(); cur = []
    flush()
    return sorted(spans, key=lambda s: -len(s.split()))


STOPWORDS = {"who", "what", "where", "when", "which", "does", "do", "did", "work", "works",
             "born", "date", "year", "employer", "employed", "company", "city", "country",
             "name", "give", "tell", "please", "the", "is", "was", "were", "are", "on", "in", "of"}


def find_entity(q, linker, attrs=None):
    ai = parse_attr(q) if attrs is None else parse_attr_for(q, attrs)
    best = (None, "abstain")
    # pass 1: proper-noun spans (how names actually appear in questions)
    for sp in capital_spans(q):
        if len(sp.split()) == 1 and normalize(sp) in STOPWORDS:
            continue  # e.g. sentence-initial "Who"/"Work" -- never a person
        ent, how = linker.link(sp)
        if ent is not None and how in ("exact", "token"):
            return ent, ai, how
        if ent is not None and best[0] is None and len(sp.split()) >= 2:
            best = (ent, how)
    # pass 2: window fallback for lowercase/unusual mentions (exact/token only)
    raw = q.replace("?", "").split()
    saw_ambiguous = False
    for L in (5, 4, 3, 2, 1):
        for i in range(len(raw)-L+1):
            if L == 1 and normalize(raw[i]) in STOPWORDS:
                continue  # template words must never link ("work" -> Sahle-Work bug)
            if L == 1 and not raw[i][:1].isupper():
                # lowercase single token: only if a distinctive unique name token
                tok = normalize(raw[i])
                if len(tok) < 4 or len(linker.token_persons(tok)) != 1:
                    continue
            ent, how = link_exact_token(linker, " ".join(raw[i:i+L]))
            if ent is not None:
                return ent, ai, how
            if how == "ambiguous":
                saw_ambiguous = True
    if best[0] is None and saw_ambiguous:
        return None, ai, "ambiguous"
    return best[0], ai, best[1]



class PersistedLinker:
    """Linker backed by persisted CSR indexes (store format v2).

    exact/token/trigram vocabularies are sorted lists with CSR offsets;
    lookups are bisects + array slices. No index rebuilding at query time.
    Implements the same interface as Linker2 (link/exact_lookup/
    token_persons/tri_persons/norm)."""

    def __init__(self, names, norms, exact, token, tri):
        self.names = names
        self.norm = norms
        self._exact = exact   # (vocab list, offsets list, person ids list)
        self._token = token
        self._tri = tri

    @staticmethod
    def _slice(csr, key):
        import bisect
        vocab, offsets, ids = csr
        i = bisect.bisect_left(vocab, key)
        if i >= len(vocab) or vocab[i] != key:
            return []
        return ids[offsets[i]:offsets[i+1]]

    def exact_lookup(self, norm_name):
        return self._slice(self._exact, norm_name)

    def token_persons(self, tok):
        return self._slice(self._token, tok)

    def tri_persons(self, t):
        return self._slice(self._tri, t)

    def link(self, mention):
        # identical logic to Linker2.link, routed through CSR lookups
        m = normalize(mention)
        lst = self.exact_lookup(m)
        if lst:
            return (lst[0], "exact") if len(lst) == 1 else (None, "ambiguous")
        toks = m.split()
        if len(toks) == 2 and len(toks[0]) == 1:
            cand = [i for i in self.token_persons(toks[1]) if self.norm[i].split() and self.norm[i].split()[0].startswith(toks[0])]
            if len(cand) == 1: return cand[0], "token"
            if len(cand) > 1: return None, "ambiguous"
        if len(toks) == 1:
            lst = self.token_persons(toks[0])
            if lst:
                return (lst[0], "token") if len(lst) == 1 else (None, "ambiguous")
        if toks:
            tok_lists = [self.token_persons(t) for t in toks]
            if all(tok_lists):
                cand = set(tok_lists[0])
                for tl in tok_lists[1:]: cand &= set(tl)
                if len(cand) == 1: return cand.pop(), "token"
                if len(cand) > 1: return None, "ambiguous"
        tg = trigrams(m)
        cand = Counter()
        for t in sorted(tg):
            for i in self.tri_persons(t): cand[i] += 1
        best, bestj = None, 0.0
        for i, _ in cand.most_common(200):
            tn = trigrams(self.norm[i])
            jacc = len(tg & tn) / max(1, len(tg | tn))
            if jacc > bestj: bestj, best = jacc, i
        return (best, "fuzzy") if bestj >= 0.45 else (None, "abstain")


def build_csr(index_dict):
    """{key: [person ids]} -> (sorted vocab, offsets, flattened ids)"""
    vocab = sorted(index_dict.keys())
    offsets = [0]
    ids = []
    for v in vocab:
        ids.extend(index_dict[v]); offsets.append(len(ids))
    return vocab, offsets, ids


def load_persisted_linker(store_dir, man):
    """Load PersistedLinker for a v2 store; fall back to Linker2 for v1."""
    import json as _json, os as _os
    if man.get("format") == 2 and _os.path.exists(_os.path.join(store_dir, man.get("linker_file", "linker.json"))):
        names, norms = [], []
        with open(_os.path.join(store_dir, man.get("persons_file", "persons.tsv")), encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                nm, _, nm_norm = line.partition("\t")
                names.append(nm); norms.append(nm_norm)
        with open(_os.path.join(store_dir, man.get("linker_file", "linker.json")), encoding="utf-8") as f:
            lj = _json.load(f)
        def csr(d):
            return (d["vocab"], d["offsets"], d["ids"])
        return PersistedLinker(names, norms, csr(lj["exact"]), csr(lj["token"]), csr(lj["tri"]))
    return Linker2([{"name": n} for n in man.get("persons", [])])
