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
    s = re.sub(r"'s\b", "", s)  # possessive: "Bryant's" -> "bryant", not "bryant s"
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def trigrams(s):
    s = " " + s + " "
    return {s[i:i+3] for i in range(len(s)-2)} or {s}


def _exact_only(linker, mention):
    """Typed-path identity: normalized full-name equality, or token-set
    equality (order-free). NEVER fuzzy/subsequence/surname guesses beyond
    unique token-set matches. Returns (idx|None, how)."""
    m = normalize(mention)
    lst = linker.exact_lookup(m)
    if len(lst) == 1:
        return lst[0], "exact"
    if len(lst) > 1:
        return None, "ambiguous"
    toks = m.split()
    if toks:
        tok_lists = [linker.token_persons(t) for t in toks]
        if all(tok_lists):
            cand = set(tok_lists[0])
            for tl in tok_lists[1:]:
                cand &= set(tl)
            cand = [i for i in cand if set(linker.norm[i].split()) == set(toks)]
            if len(cand) == 1:
                return cand[0], "token-set"
            if len(cand) > 1:
                return None, "ambiguous"
    return None, "abstain"


def _tok_match(mtoks, ptoks):
    """Token-set link acceptance: mention tokens must equal the person's
    token set, or appear as an in-order subsequence (dropped middle names).
    Bare subset intersection false-matches (v9: 'reginald bryant s' ->
    a different Bryant)."""
    if set(mtoks) == set(ptoks):
        return True
    it = iter(ptoks)
    return all(any(t == x for x in it) for t in mtoks)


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

    def exact_only(self, mention):
        return _exact_only(self, mention)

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
                cand = [i for i in cand if _tok_match(toks, self.norm[i].split())]
                if len(cand) == 1: return cand[0], "token"
                if len(cand) > 1: return None, "ambiguous"
        return _fuzzy_pick(m, self.tri_persons, self.norm)

FUZZY_MIN = 0.45   # below this the mention is not close to anything
FUZZY_MARGIN = 1   # edits the winner must lead the runner-up by (inclusive)


def edit_distance(a, b):
    """Levenshtein distance between two short normalised names."""
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _fuzzy_pick(m, tri_persons, norms):
    """Closest name, or abstention when the winner is not clearly ahead.

    Round-3 review: "John Smyth" is close to both "John Smith" and
    "Jon Smith". Picking either presents a wrong fact, so a fuzzy match whose
    runner-up is within FUZZY_MARGIN edits abstains. A mention that is clearly
    closer to one name (a single near-miss) still resolves.
    """
    tg = trigrams(m)
    cand = Counter()
    for t in sorted(tg):
        for i in tri_persons(t):
            cand[i] += 1
    if not cand:
        return None, "abstain"
    # a candidate counts as plausible by trigram overlap or by a small edit
    # distance: short names share few trigrams, so overlap alone would hide a
    # rival ("Jon Smith" vs the mention "John Smyth")
    def _plausible(jacc, dist):
        return jacc >= FUZZY_MIN or dist <= max(1, min(3, len(m) // 4))

    scored = []
    for i, _ in cand.most_common(200):
        jacc = len(tg & trigrams(norms[i])) / max(1, len(tg | trigrams(norms[i])))
        dist = edit_distance(m, norms[i])
        if _plausible(jacc, dist):
            scored.append((dist, -jacc, i))
    if not scored:
        return None, "abstain"
    scored.sort()
    if len(scored) > 1 and scored[1][0] - scored[0][0] <= FUZZY_MARGIN:
        return None, "ambiguous"
    return scored[0][2], "fuzzy"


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
            cand = [i for i in cand if _tok_match(toks, linker.norm[i].split())]
            if len(cand) == 1: return cand[0], "token"
            if len(cand) > 1: return None, "ambiguous"
    return None, "abstain"

ATTR_SYNONYMS = {
    "birthplace": ["birthplace", "born", "from", "hometown"],
    "employer": ["employ", "work", "job", "compan"],
    "dob": ["date", "when was", "year", "born on", "how old"],
    "birthyear": ["when was", "year", "born"],
    "deathyear": ["when did", "die", "died", "death"],
    "death": ["die", "died", "death", "when did"],
    "capital": ["capital"],
    "population": ["population", "inhabitant", "residents", "how many people", "people"],
    "occupation": ["occupation", "profession", "does for a living", "job"],
    "profession": ["profession", "occupation", "does for a living", "for a living"],
    "primaryprofession": ["profession", "occupation", "for a living", "does for a living"],
    "author": ["author", "written by", "wrote"],
    "country": ["country"],
    "founded": ["founded", "founding", "established", "created"],
    "founding": ["founded", "founding", "established"],
    "headquarters": ["headquartered", "headquarters", "hq", "based"],
    "headquarter": ["headquartered", "headquarters", "hq", "based"],
    "salary": ["salary", "pay", "paid", "earn", "income", "wage"],
    "city": ["city", "live", "lives", "located", "reside", "resides"],
    "location": ["where", "located", "live", "lives", "reside", "based"],
    "home": ["where", "live", "lives", "from", "reside"],
    "residence": ["where", "live", "lives", "reside", "located"],
    "description": ["what is", "description", "about"],
    "type": ["what is", "type", "kind"],
    "kind": ["what is", "type", "kind"],
}


def _attr_tokens(attr):
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+", attr)
    toks = [t.lower() for t in parts] + [attr.lower()]
    return toks


def parse_attr_for(q, attrs):
    """Attribute selection for arbitrary store attributes.

    Intent rules first (die->death attr, when/year+born->birth-year/dob,
    where+born->birthplace, living/profession->profession attr), then
    synonym/token scoring with distinctive-token weights. Returns -1
    (abstain) on zero score or ties -- never guesses the first attribute.
    The legacy wikidata triple (birthplace/employer/dob) uses parse_attr.
    """
    ql = q.lower()
    if list(attrs) == ["birthplace", "employer", "dob"]:
        return parse_attr(q)
    qtoks = set(re.findall(r"[a-z]+", ql))
    def uniq(pred):
        hits = [i for i, a in enumerate(attrs) if pred(a)]
        return hits[0] if len(hits) == 1 else -1
    # Intent predicates match on the lowercased attribute name as a
    # substring, NOT on CamelCase tokens: stores canonicalise attributes
    # to lowercase ("birthYear" -> "birthyear"), where _attr_tokens
    # yields ["birthyear"] and token-equality predicates never fire.
    # intent rules are authoritative: if the intended attribute is not in
    # the store, abstain (-1) instead of substituting another attribute.
    if qtoks & {"die", "died", "death", "dead", "passed"}:
        return uniq(lambda a: "death" in a.lower() or "die" in _attr_tokens(a) or "died" in _attr_tokens(a))
    if "born" in qtoks:
        if qtoks & {"when", "year", "date"}:
            return uniq(lambda a: a.lower() == "dob" or ("birth" in a.lower() and "year" in a.lower()))
        if "where" in qtoks:
            return uniq(lambda a: "birthplace" in a.lower())
    if "how many" in ql:
        return uniq(lambda a: "population" in a.lower())
    if qtoks & {"living", "profession", "occupation"} or "for a living" in ql:
        return uniq(lambda a: "profession" in a.lower() or "occupation" in a.lower())
    # scoring fallback: distinctive attr tokens (shared tokens like 'year' score 0)
    all_toks = [set(_attr_tokens(a)) for a in attrs]
    scores = []
    for ai, a in enumerate(attrs):
        keys = ATTR_SYNONYMS.get(a.lower(), [])
        score = 0
        for k in keys:
            if " " in k:
                if k in ql: score += 2
            elif k in qtoks or (len(k) >= 4 and any(t.startswith(k) for t in qtoks)):
                score += 1  # stem match: employ->employs/employed, compan->company
        for t in all_toks[ai]:
            if t in qtoks and sum(1 for ts in all_toks if t in ts) == 1:
                score += 2
        scores.append(score)
    best = max(scores) if scores else 0
    if best <= 0 or scores.count(best) > 1:
        return -1
    return scores.index(best)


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
    ambiguous_span = False
    # pass 1: proper-noun spans (how names actually appear in questions)
    for sp in capital_spans(q):
        if len(sp.split()) == 1 and normalize(sp) in STOPWORDS:
            continue  # e.g. sentence-initial "Who"/"Work" -- never a person
        ent, how = linker.link(sp)
        if ent is not None and how in ("exact", "token"):
            return ent, ai, how
        if how == "ambiguous" and len(sp.split()) >= 2:
            # "John Smyth" ties two stored names: the weaker pass-2 window
            # match ("John") must not pick one of them behind our back
            ambiguous_span = True
        if ent is not None and best[0] is None and len(sp.split()) >= 2:
            best = (ent, how)
    if ambiguous_span:
        return None, ai, "ambiguous"
    if best[0] is not None:
        # a full proper-noun span that matched fuzzily beats any weaker
        # single-word window match from pass 2
        return best[0], ai, best[1]
    # pass 2: window fallback for lowercase/unusual mentions (exact/token only)
    raw = q.replace("?", "").split()
    saw_ambiguous = False
    for L in (5, 4, 3, 2, 1):
        for i in range(len(raw)-L+1):
            if L == 1 and normalize(raw[i]) in STOPWORDS:
                continue  # template words must never link ("work" -> Sahle-Work bug)
            if L == 1 and " " not in normalize(raw[i]) and not raw[i][:1].isupper():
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



class LazyStrings:
    """String sequence decoded on demand from an (offsets, bytes blob) pair.

    A 200k-name store used to decode and normalise every name at load time
    (~1 s of the first query). A query reads a handful of names, so each one
    is decoded when it is read. Behaves like a list: index, slice and len.
    """

    def __init__(self, offsets, blob, transform=None):
        self._off = list(offsets)
        self._blob = blob
        self._tf = transform
        self._cache = {}

    def __len__(self):
        return len(self._off) - 1

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        n = len(self)
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError(i)
        v = self._cache.get(i)
        if v is None:
            s = bytes(self._blob[self._off[i]:self._off[i + 1]]).decode("utf-8")
            v = self._tf(s) if self._tf else s
            if len(self._cache) >= 8192:
                self._cache.clear()
            self._cache[i] = v
        return v

    def __iter__(self):
        for i in range(len(self)):
            yield self[i]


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

    def exact_only(self, mention):
        return _exact_only(self, mention)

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
                cand = [i for i in cand if _tok_match(toks, self.norm[i].split())]
                if len(cand) == 1: return cand[0], "token"
                if len(cand) > 1: return None, "ambiguous"
        return _fuzzy_pick(m, self.tri_persons, self.norm)


def build_csr(index_dict):
    """{key: [person ids]} -> (sorted vocab, offsets, flattened ids)"""
    vocab = sorted(index_dict.keys())
    offsets = [0]
    ids = []
    for v in vocab:
        ids.extend(index_dict[v]); offsets.append(len(ids))
    return vocab, offsets, ids


def _decode_vocab(offsets, blob):
    out = []
    for i in range(len(offsets) - 1):
        out.append(bytes(blob[offsets[i]:offsets[i+1]]).decode("utf-8"))
    return out


class IndexLinker(object):
    """Linker over `names.idx`: an exact name links by binary search.

    A store above 20k names keeps no token or trigram table, so a mention that
    is not an exact name abstains instead of guessing. The names are decoded
    one at a time, so loading this linker is cheap whatever the store size
    (round-14 review).
    """

    def __init__(self, store_dir):
        self._dir = store_dir
        self._names = None
        self._norm = None
        self._fastidx = None

    @property
    def _idx(self):
        if self._fastidx is None:
            import fastidx
            self._fastidx = fastidx
        return self._fastidx

    @property
    def names(self):
        if self._names is None:
            self._names = self._idx.NamesView(self._dir)
        return self._names

    @property
    def norm(self):
        # Cached: recomputing this list normalised 200k names on every
        # access (measured ~15 ms/query on the hard-eval store path).
        if self._norm is None:
            self._norm = [normalize(n) for n in self.names]
        return self._norm

    def exact_lookup(self, norm_name):
        got = self._idx.lookup(self._dir, norm_name)
        return [got[0]] if got else []

    def token_persons(self, tok):
        return []

    def tri_persons(self, tri):
        return []

    def exact_only(self, mention):
        return _exact_only(self, mention)

    def link(self, mention):
        lst = self.exact_lookup(normalize(mention))
        if lst:
            return (lst[0], "exact") if len(lst) == 1 else (None, "ambiguous")
        return None, "abstain"


def load_persisted_linker(store_dir, man):
    """Load PersistedLinker for a v2/v3 store; fall back to Linker2 for v1."""
    import json as _json, os as _os
    import numpy as _np
    if man.get("index"):
        # Round 14: a store above 20k names keeps the binary exact index
        # (names.idx) and no token/trigram tables, which cost 22 MB of a 37 MB
        # store at 200k names. An exact name still links; a mistyped one
        # abstains instead of guessing from a fuzzy index that is not there.
        return IndexLinker(store_dir)
    linker_file = man.get("linker_file", "linker.json")
    # self-heal (v10 bug): a format-2 store appended by an older merge has
    # fresh .npz linker files but a stale manifest pointing at .tsv/.json.
    # Prefer the npz linker when it holds more persons than the tsv.
    if man.get("format", 1) == 2:
        npz_linker = _os.path.join(store_dir, "linker.npz")
        npz_persons = _os.path.join(store_dir, "persons.npz")
        tsv_path = _os.path.join(store_dir, man.get("persons_file", "persons.tsv"))
        if _os.path.exists(npz_linker) and _os.path.exists(npz_persons):
            n_tsv = 0
            if _os.path.exists(tsv_path):
                with open(tsv_path, encoding="utf-8") as _f:
                    n_tsv = sum(1 for _ in _f)
            _pd = _np.load(npz_persons)
            if len(_pd["offsets"]) - 1 > n_tsv:
                linker_file = "linker.npz"
                man = {**man, "persons_file": "persons.npz"}
    if man.get("format", 1) >= 2 and linker_file.endswith(".npz") \
            and _os.path.exists(_os.path.join(store_dir, linker_file)):
        pd = _np.load(_os.path.join(store_dir, man.get("persons_file", "persons.npz")))
        poff, pblob = pd["offsets"].tolist(), pd["bytes"]
        names = LazyStrings(poff, pblob)
        norms = LazyStrings(poff, pblob, normalize)
        ld = _np.load(_os.path.join(store_dir, linker_file))
        def csr(prefix):
            vocab = LazyStrings(ld[f"{prefix}_vocab_off"].tolist(), ld[f"{prefix}_vocab_bytes"])
            return (vocab, ld[f"{prefix}_offsets"].tolist(), ld[f"{prefix}_ids"].tolist())
        return PersistedLinker(names, norms, csr("exact"), csr("token"), csr("tri"))
    if man.get("format") == 2 and _os.path.exists(_os.path.join(store_dir, linker_file)):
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
