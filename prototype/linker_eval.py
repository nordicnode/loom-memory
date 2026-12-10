"""Linker comparison on real Wikidata names: trigram Linker2 vs hybrid
(trigram + char-trigram embedding rescue). Entity identification only.
Run: python3 prototype/linker_eval.py
"""
import csv, random, sys, zlib
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from linkutil import Linker2, normalize, trigrams

rng = random.Random(123)
people = {}
with open("data/wikidata_people.csv", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        pid = r["person"].rsplit("/", 1)[-1]
        people[pid] = r["personLabel"]
persons = sorted(({"name": n} for n in people.values()), key=lambda e: normalize(e["name"]))
names = [p["name"] for p in persons]
base = Linker2(persons)

class CharEmbedder:
    def __init__(self, dim=256):
        self.dim = dim; self.cache = {}
    def _tv(self, tok):
        v = self.cache.get(tok)
        if v is None:
            g = np.random.default_rng(zlib.crc32(tok.encode()) & 0xffffffff)
            v = g.standard_normal(self.dim).astype(np.float32)
            v /= (np.linalg.norm(v) + 1e-9)
            self.cache[tok] = v
        return v
    def embed(self, text):
        tg = sorted(trigrams(normalize(text)))
        if not tg: return np.zeros(self.dim, np.float32)
        v = np.mean([self._tv(t) for t in tg], axis=0)
        return (v / (np.linalg.norm(v) + 1e-9)).astype(np.float32)

emb = CharEmbedder()
M = np.stack([emb.embed(n) for n in names])

class HybridLinker:
    """Base linker first; embedding rescue only on abstain/ambiguous,
    requiring high cosine and a margin over the runner-up."""
    def __init__(self, base, M):
        self.base = base; self.M = M; self.norm = base.norm; self.names = base.names
    def exact_lookup(self, m): return self.base.exact_lookup(m)
    def token_persons(self, t): return self.base.token_persons(t)
    def tri_persons(self, t): return self.base.tri_persons(t)
    def link(self, mention):
        ent, how = self.base.link(mention)
        if ent is not None: return ent, how
        v = emb.embed(mention)
        scores = self.M @ v
        top = np.argsort(-scores)[:2]
        s1, s2 = float(scores[top[0]]), float(scores[top[1]])
        if s1 > 0.80 and (s1 - s2) > 0.05:
            return int(top[0]), "embed"
        return None, how

hyb = HybridLinker(base, M)

def mention_variant(name, r):
    toks = name.split()
    if r < 0.40: return name, "exact"
    if r < 0.55: return name.lower(), "stated-lower"
    if r < 0.65 and len(toks) >= 2: return toks[0][0] + " " + toks[-1], "initial"
    if r < 0.75 and len(toks) >= 2: return toks[-1], "surname"
    if r < 0.90:
        i = rng.randrange(1, max(2, len(name)-1))
        return name[:i] + rng.choice("aeiourstn") + name[i+1:], "typo"
    return " ".join(reversed(toks)) if len(toks) >= 2 else name, "reversed"

NQ = 3000
qs = []
for _ in range(NQ):
    idx = rng.randrange(len(names))
    m, kind = mention_variant(names[idx], rng.random())
    qs.append((idx, m, kind))

for label, lk in [("base", base), ("hybrid", hyb)]:
    ok = cov = 0; per = {}
    for idx, m, kind in qs:
        ent, how = lk.link(m)
        hit = ent == idx
        ok += hit; cov += ent is not None
        a, n = per.get(kind, (0, 0)); per[kind] = (a + hit, n + 1)
    print(f"{label}: acc={ok/NQ:.4f} coverage={cov/NQ:.4f}")
    for k in sorted(per):
        a, n = per[k]; print(f"  {k}: {a/n:.3f} (n={n})")
