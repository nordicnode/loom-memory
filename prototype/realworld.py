"""Real-world evaluation on Wikidata people (data/wikidata_people.csv).

Messy properties of real data exercised here:
- duplicate name strings for different people (361 in the sample)
- multiple values per (person, attribute) -- employers/birthplaces change
- unicode names (accents, Ł, etc.), surname-only and initial+surname mentions
- one-char typos in mentions
- paraphrased question templates (different wording from stored sentences)

Systems compared on identical queries:
  LOOM      : unicode linker (+abstention) -> lattice lookup
  BM25      : classic sparse retrieval over per-fact sentences
  EMBED     : hashed-token embeddings, brute-force cosine (weak-encoder caveat)
Multi-hop: "In which country was X born?" via person->birthplace->country.
"""
import csv, json, math, random, re, sys, time, unicodedata
from collections import Counter, defaultdict
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from loom import Lattice, RadixLattice
from linkutil import Linker2, find_entity, normalize, capital_spans
from bench import HashEmbedder

rng = random.Random(42)
np_rng = np.random.default_rng(42)

# ---------- load real data ----------
people = {}
with open("data/wikidata_people.csv", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        pid = r["person"].rsplit("/", 1)[-1]
        e = people.setdefault(pid, {"name": r["personLabel"], "birthplace": set(), "employer": set(), "dob": set()})
        if r["birthPlaceLabel"]: e["birthplace"].add(r["birthPlaceLabel"])
        if r["employerLabel"]: e["employer"].add(r["employerLabel"])
        if r["dob"] and r["dob"][:1].isdigit(): e["dob"].add(int(r["dob"][:4]))
persons = sorted(people.values(), key=lambda e: normalize(e["name"]))
N = len(persons)
ATTRS = ["birthplace", "employer", "dob"]
vocab = {}
for a in ATTRS[:2]:
    vals = sorted({v for e in persons for v in e[a]})
    vocab[a] = {v: i for i, v in enumerate(vals)}
def val_code(attr, v):
    return int(v) if attr == "dob" else vocab[attr][v]

ent_bits = max(1, math.ceil(math.log2(N)))
depth = 2 + ent_bits
keys, vals = [], []
ambiguous_facts = set()
for idx, e in enumerate(persons):
    for ai, a in enumerate(ATTRS):
        if not e[a]: continue
        vs = sorted(e[a])
        if len(vs) > 1: ambiguous_facts.add((idx, ai))
        keys.append((ai << ent_bits) | idx)
        vals.append(val_code(a, vs[0]))
keys = np.array(keys, dtype=np.uint64); vals = np.array(vals, dtype=np.int32)
order = np.argsort(keys); keys, vals = keys[order], vals[order]
t0 = time.time()
lat = Lattice(depth).build(keys, vals).freeze()
build_s = time.time() - t0
print(f"persons={N} facts={len(keys)} depth={depth} build={build_s:.2f}s "
      f"nodes={lat.n_nodes} bytes/fact={lat.storage_bytes()/len(keys):.2f} "
      f"multi-valued facts={len(ambiguous_facts)}")

# ---------- unicode linker with abstention ----------
linker = Linker2(persons)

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

TEMPLATES = {
    0: ["Where was {m} born?", "What is {m}'s birthplace?", "Which city is {m} from originally?"],
    1: ["Who does {m} work for?", "Where is {m} employed?", "What company employs {m}?"],
    2: ["When was {m} born?", "What is {m}'s date of birth?", "On what date was {m} born?"],
}
STORE_TEMPLATES = {
    0: ["{n} was born in {v}.", "{n}'s birthplace is {v}."],
    1: ["{n} is employed by {v}.", "{n} works for {v}."],
    2: ["{n} was born in {v}."],
}

# ---------- sample queries ----------
NQ = 3000
queries = []
pool = [(i, ai) for i, e in enumerate(persons) for ai, a in enumerate(ATTRS) if e[a]]
for _ in range(NQ):
    idx, ai = pool[rng.randrange(len(pool))]
    m, kind = mention_variant(persons[idx]["name"], rng.random())
    q = rng.choice(TEMPLATES[ai]).format(m=m)
    queries.append((idx, ai, q, kind))

def gold_set(idx, ai):
    return {val_code(ATTRS[ai], v) for v in persons[idx][ATTRS[ai]]}

# ---------- LOOM path ----------
def loom_answer(q):
    return find_entity(q, linker)

res = {"loom": [], "loom_how": []}
t0 = time.time()
for idx, ai, q, kind in queries:
    ent, pai, how = loom_answer(q)
    if ent is None or pai != ai:
        res["loom"].append(None)
    else:
        v = lat.get_one((ai << ent_bits) | ent)
        res["loom"].append(int(v) if int(v) in gold_set(idx, ai) and ent == idx else
                           (int(v) if ent == idx else -999))
        # correct only if linked to the right person AND value acceptable;
        # (value check above already restricted to acceptable set for idx)
        if ent == idx and int(v) not in gold_set(idx, ai):
            res["loom"][-1] = -999
    res["loom_how"].append(how)
loom_s = time.time() - t0
corr = [x is not None and x >= 0 for x in res["loom"]]
answered = [x is not None for x in res["loom"]]
print(f"LOOM: acc={np.mean(corr):.4f} coverage={np.mean(answered):.4f} "
      f"answered_precision={np.mean([c for c,a in zip(corr,answered) if a]):.4f} time/query={(loom_s/NQ)*1000:.3f}ms")
for kind in sorted({k for *_, k in queries}):
    idxs = [i for i, (*_, k) in enumerate(queries) if k == kind]
    print(f"  mention={kind}: acc={np.mean([corr[i] for i in idxs]):.3f} n={len(idxs)}")

# ---------- BM25 over per-fact sentences ----------
docs, doc_fact = [], []
for idx, e in enumerate(persons):
    for ai, a in enumerate(ATTRS):
        for v in sorted(e[a])[:1]:
            docs.append(rng.choice(STORE_TEMPLATES[ai]).format(n=e["name"], v=v))
            doc_fact.append((idx, ai, val_code(a, v)))
def toks(s): return re.findall(r"[a-z0-9]+", normalize(s))
doc_toks = [toks(d) for d in docs]
Ndoc = len(docs)
df = Counter()
for dt in doc_toks:
    for t in set(dt): df[t] += 1
avgdl = np.mean([len(d) for d in doc_toks])
inv = defaultdict(list)
for di, dt in enumerate(doc_toks):
    for t, c in Counter(dt).items(): inv[t].append((di, c))
def bm25_top(qtext, k1=1.5, b=0.75):
    scores = defaultdict(float)
    for t in set(toks(qtext)):
        if t not in inv: continue
        idf = math.log(1 + (Ndoc - df[t] + 0.5) / (df[t] + 0.5))
        for di, c in inv[t]:
            dl = len(doc_toks[di])
            scores[di] += idf * c * (k1+1) / (c + k1*(1-b+b*dl/avgdl))
    return max(scores, key=scores.get) if scores else -1

bm_ok = 0
for idx, ai, q, kind in queries:
    di = bm25_top(q)
    ok = di >= 0 and doc_fact[di][0] == idx and doc_fact[di][1] == ai
    bm_ok += ok
print(f"BM25: acc={bm_ok/NQ:.4f} (docs={Ndoc})")

# ---------- hashed-embedding baseline ----------
emb = HashEmbedder(256)
M = np.stack([emb.embed(d) for d in docs]).astype(np.float32)
qv = np.stack([emb.embed(q) for _, _, q, _ in queries])
pred = np.argmax(qv @ M.T, axis=1)
em_ok = float(np.mean([doc_fact[p][0] == qi and doc_fact[p][1] == qa
                       for p, (qi, qa, _, _) in zip(pred, queries)]))
print(f"EMBED(hashing): acc={em_ok:.4f}")

# ---------- multi-hop: person -> birthplace -> country ----------
places = {}
with open("data/wikidata_places.csv", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        if r["placeLabel"] and r["countryLabel"]:
            places.setdefault(r["placeLabel"], set()).add(r["countryLabel"])
place_names = sorted(places)
pidx = {n: i for i, n in enumerate(place_names)}
countries = sorted({c for s in places.values() for c in s})
cidx = {c: i for i, c in enumerate(countries)}
pk = np.array([pidx[n] for n in place_names], dtype=np.uint64)
pv = np.array([cidx[sorted(places[n])[0]] for n in place_names], dtype=np.int32)
# key depth for places: ent_bits_p bits, value country code; depth = ent_bits_p (values via lattice)
epb = max(1, math.ceil(math.log2(len(place_names))))
plat = Lattice(epb).build(pk, pv).freeze()
mh_pool = [i for i, e in enumerate(persons) if e["birthplace"]]
n_mh = cov = ok = ok1 = 0
for _ in range(2000):
    idx = mh_pool[rng.randrange(len(mh_pool))]
    e = persons[idx]
    gold_countries = set()
    for bp in e["birthplace"]:
        gold_countries |= places.get(bp, set())
    if not gold_countries: continue
    n_mh += 1
    # stage 1: birthplace via LOOM (direct link, oracle mention = name)
    bp_code = lat.get_one((0 << ent_bits) | idx)
    bp_name = [v for v, c in vocab["birthplace"].items() if c == bp_code]
    # stage 2: country via places lattice by exact label index
    if bp_name and bp_name[0] in pidx:
        cov += 1
        cc = plat.get_one(pidx[bp_name[0]])
        if countries[int(cc)] in gold_countries: ok += 1
    ok1 += int(bp_code) in {vocab["birthplace"][b] for b in e["birthplace"] if b in vocab["birthplace"]}
print(f"MULTIHOP country: n={n_mh} places-coverage={cov/max(1,n_mh):.3f} "
      f"country_acc={ok/max(1,n_mh):.4f} stage1_birthplace_acc={ok1/max(1,n_mh):.4f}")

# end-to-end multi-hop through the linker (exact mentions)
mh2_pool = [i for i, e in enumerate(persons) if e["birthplace"]]
mh2_n = mh2_cov = mh2_ok = 0
for _ in range(1000):
    idx = mh2_pool[rng.randrange(len(mh2_pool))]
    e = persons[idx]
    gold_countries = set()
    for bp in e["birthplace"]: gold_countries |= places.get(bp, set())
    if not gold_countries: continue
    mh2_n += 1
    q = f"In which country was {e['name']} born?"
    ent = None
    for sp in capital_spans(q):
        e2, how = linker.link(sp)
        if e2 is not None and how in ("exact", "token"): ent = e2; break
    if ent is None or ent != idx: continue
    mh2_cov += 1
    bp_code = lat.get_one((0 << ent_bits) | ent)
    bp_name = [v for v, c in vocab["birthplace"].items() if c == bp_code]
    if bp_name and bp_name[0] in pidx:
        cc = plat.get_one(pidx[bp_name[0]])
        if countries[int(cc)] in gold_countries: mh2_ok += 1
print(f"MULTIHOP-E2E country: n={mh2_n} linked={mh2_cov/max(1,mh2_n):.3f} acc={mh2_ok/max(1,mh2_n):.4f}")

out = {"persons": N, "facts": int(len(keys)), "loom_acc": float(np.mean(corr)),
       "loom_coverage": float(np.mean(answered)),
       "loom_answered_precision": float(np.mean([c for c, a in zip(corr, answered) if a])),
       "bm25_acc": bm_ok / NQ, "embed_acc": em_ok,
       "multihop": {"n": n_mh, "coverage": cov / max(1, n_mh), "country_acc": ok / max(1, n_mh)},
       "multihop_e2e": {"n": mh2_n, "acc": mh2_ok / max(1, mh2_n)}}
with open("results/realworld.json", "w") as f: json.dump(out, f, indent=1)
print(json.dumps(out, indent=1))
