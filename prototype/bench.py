"""End-to-end benchmark: LOOM lattice vs sorted-array exact index vs
Python dict vs brute-force embedding retrieval (traditional RAG shape).

The embedding baseline uses hashed-token embeddings (no external model in
this environment). Brute-force cosine is the exact-search upper bound for
that encoder: ANN indexes can only approach it slower-or-equal in recall.
Caveat is recorded in results/RESULTS.md.
"""
import argparse, json, sys, time, zlib
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from loom import Lattice, RadixLattice, BucketPerfectHash

ATTR_NAMES = ["city", "employer", "salary", "birthdate"]
ATTR_KEYWORDS = {
    0: ["city", "live", "lives", "located", "resides", "hometown", "town"],
    1: ["work", "works", "employ", "employer", "job", "company", "employed"],
    2: ["salary", "pay", "paid", "earnings", "income", "earn", "wage", "compensation"],
    3: ["born", "birth", "birthdate", "birthday", "date of birth"],
}
SYNONYMS = {"salary": "earnings", "employer": "company", "city": "town",
            "born": "birthdate", "works": "employed"}


def syllable_names(rng, n, tag=""):
    cons = "bcdfghklmnprstvz"; vow = "aeiou"
    out = []
    seen = set()
    while len(out) < n:
        w = "".join(rng.choice(list(cons)) + rng.choice(list(vow)) +
                    rng.choice(list(cons)) for _ in range(rng.integers(2, 4)))
        w = w[:1].upper() + w[1:] + tag
        if w not in seen:
            seen.add(w); out.append(w)
    return out


def gen_data(rng, n_ent):
    firsts = syllable_names(rng, 300)
    lasts = syllable_names(rng, 300)
    names, seen = [], set()
    while len(names) < n_ent:
        nm = f"{firsts[rng.integers(300)]} {lasts[rng.integers(300)]}"
        if nm not in seen:
            seen.add(nm); names.append(nm)
    cities = [f"{w}ville" for w in syllable_names(rng, 500)]
    employers = [f"{w} Labs" for w in syllable_names(rng, 2000)]
    ent_city = rng.integers(0, 500, n_ent)
    ent_emp = rng.integers(0, 2000, n_ent)
    emp_base = rng.integers(40000, 250000, 2000)
    ent_salary = (emp_base[ent_emp] + rng.integers(-8000, 8000, n_ent)).clip(20000, 900000)
    ent_birth = rng.integers(0, 365 * 70, n_ent)  # days offset
    aliases = {}
    for i, nm in enumerate(names):
        f, l = nm.split()
        aliases.setdefault(f"{f[:3].lower()} {l.lower()}", []).append(i)
    return dict(names=names, cities=cities, employers=employers, aliases=aliases,
                city=ent_city, emp=ent_emp, salary=ent_salary.astype(np.int32),
                birth=ent_birth.astype(np.int32))


def fact_value(d, ent, attr):
    return [int(d["city"][ent]), int(d["emp"][ent]),
            int(d["salary"][ent]), int(d["birth"][ent])][attr]


def render_fact(d, ent, attr):
    nm = d["names"][ent]
    if attr == 0: return f"{nm} lives in {d['cities'][d['city'][ent]]}."
    if attr == 1: return f"{nm} works at {d['employers'][d['emp'][ent]]}."
    if attr == 2: return f"{nm} earns a salary of {int(d['salary'][ent])} dollars per year."
    return f"{nm} was born {int(d['birth'][ent])} days after 1950-01-01."


def render_query(d, ent, attr, rng, mention=None):
    nm = mention or d["names"][ent]
    if attr == 0: t = rng.choice([f"Which city does {nm} live in?", f"Where is {nm} located?", f"What town is {nm} from?"])
    elif attr == 1: t = rng.choice([f"Where does {nm} work?", f"Who employs {nm}?", f"What company is {nm} employed by?"])
    elif attr == 2: t = rng.choice([f"What salary does {nm} earn?", f"How much is {nm} paid?", f"What income does {nm} have?"])
    else: t = rng.choice([f"When was {nm} born?", f"What is {nm}'s birthdate?", f"What birthday does {nm} have?"])
    return str(t)


def build_keys(d, regime, rng):
    n = len(d["names"])
    if regime == "structured":
        order = np.lexsort((d["emp"], d["city"]))       # entity code grouped by city/employer
    else:  # random: simulates hashed-name keys with no prefix structure
        order = rng.permutation(n)
    code = np.empty(n, dtype=np.int64)
    code[order] = np.arange(n)
    ent_bits = 18
    keys, vals, owners = [], [], []
    for attr in range(4):
        for ent in range(n):
            keys.append((attr << ent_bits) | int(code[ent]))
            vals.append(fact_value(d, ent, attr)); owners.append((ent, attr))
    keys = np.array(keys, dtype=np.uint64); vals = np.array(vals, dtype=np.int32)
    s = np.argsort(keys)
    return keys[s], vals[s], code, owners


# ---------------- linker / canonicalizer ----------------
def trigrams(s):
    s = s.lower()
    return {s[i:i + 3] for i in range(len(s) - 2)} or {s}


class Linker:
    def __init__(self, d):
        self.d = d
        self.exact = {nm.lower(): i for i, nm in enumerate(d["names"])}
        self.tri_index = {}
        for i, nm in enumerate(d["names"]):
            for t in trigrams(nm):
                self.tri_index.setdefault(t, []).append(i)

    def link(self, mention):
        m = mention.lower().strip()
        if m in self.exact: return self.exact[m], "exact"
        lst = self.d["aliases"].get(m)
        if lst:
            return (lst[0], "alias") if len(lst) == 1 else (None, "ambiguous")
        tg = trigrams(m)
        cand = {}
        for t in tg:
            for i in self.tri_index.get(t, []):
                cand[i] = cand.get(i, 0) + 1
        best, bestj = None, 0.0
        for i, _ in cand.items():
            tn = trigrams(self.d["names"][i])
            j = len(tg & tn) / max(1, len(tg | tn))
            if j > bestj: bestj, best = j, i
        return (best, "fuzzy") if bestj >= 0.35 else (None, "abstain")

    def parse(self, query):
        q = query.lower()
        attr = max(range(4), key=lambda a: sum(k in q for k in ATTR_KEYWORDS[a]))
        toks = query.replace("?", " ").split()
        # pass 1: exact / unique-alias over all windows (dict lookups only);
        # an ambiguous alias is an abstention, never a guess
        ambiguous = False
        for L in (2, 1):
            for i in range(len(toks) - L + 1):
                w = " ".join(toks[i:i + L])
                if w in self.exact: return self.exact[w], attr, "exact"
                lst = self.d["aliases"].get(w)
                if lst:
                    if len(lst) == 1: return lst[0], attr, "alias"
                    ambiguous = True
        if ambiguous: return None, attr, "ambiguous"
        # pass 2: fuzzy only on capitalized windows (name-shaped spans)
        raw = query.replace("?", " ").split()
        for L in (2, 1):
            for i in range(len(raw) - L + 1):
                if not raw[i][:1].isupper(): continue
                ent, how = self.link(" ".join(raw[i:i + L]))
                if ent is not None: return ent, attr, how
        return None, attr, "abstain"


# ---------------- embedding baseline ----------------
class HashEmbedder:
    def __init__(self, dim=256):
        self.dim = dim; self.cache = {}

    def tokvec(self, tok):
        v = self.cache.get(tok)
        if v is None:
            rng = np.random.default_rng(zlib.crc32(tok.encode()) & 0xffffffff)
            v = rng.standard_normal(self.dim).astype(np.float32)
            v /= (np.linalg.norm(v) + 1e-9)
            self.cache[tok] = v
        return v

    def embed(self, text):
        toks = [t.strip(".,?").lower() for t in text.split() if t.strip(".,?")]
        toks = [SYNONYMS.get(t, t) for t in toks]
        if not toks: return np.zeros(self.dim, np.float32)
        v = np.mean([self.tokvec(t) for t in toks], axis=0)
        return (v / (np.linalg.norm(v) + 1e-9)).astype(np.float32)


def permute_keys(keys, order, depth):
    out = np.zeros(len(keys), dtype=np.uint64)
    for i, src in enumerate(order):
        out |= ((keys >> np.uint64(src)) & np.uint64(1)) << np.uint64(depth - 1 - i)
    return out


def mi_order(keys, vals, depth):
    scores = []
    v = vals.astype(np.float64)
    for p in range(depth):
        bit = ((keys >> np.uint64(p)) & np.uint64(1)).astype(np.int64)
        nb1 = int(bit.sum()); nb0 = len(bit) - nb1
        m1 = float(v[bit == 1].mean()) if nb1 else 0.0
        m0 = float(v[bit == 0].mean()) if nb0 else 0.0
        scores.append(abs(m1 - m0) / (float(v.std()) + 1e-9))
    return sorted(range(depth), key=lambda p: -scores[p])


def timed(fn, reps=1):
    t0 = time.perf_counter()
    for _ in range(reps): fn()
    return (time.perf_counter() - t0) / reps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--entities", type=int, default=25000)
    ap.add_argument("--queries", type=int, default=2000)
    ap.add_argument("--out", default="../results/bench.json")
    args = ap.parse_args()
    rng = np.random.default_rng(42)
    R = {"config": vars(args)}
    d = gen_data(rng, args.entities)
    linker = Linker(d)
    nq = args.queries
    q_ent = rng.integers(0, args.entities, nq)
    q_attr = rng.integers(0, 4, nq)
    gold = np.array([fact_value(d, int(e), int(a)) for e, a in zip(q_ent, q_attr)], dtype=np.int32)

    # mention variants: 70% exact, 15% alias, 15% one-char typo
    mentions, mkinds = [], []
    for e in q_ent:
        nm = d["names"][int(e)]; r = rng.random()
        if r < 0.70: mentions.append(nm); mkinds.append("exact")
        elif r < 0.85:
            f, l = nm.split(); mentions.append(f"{f[:3].lower()} {l.lower()}"); mkinds.append("alias")
        else:
            i = int(rng.integers(1, len(nm) - 1)); ch = "aeiourstn"[int(rng.integers(9))]
            mentions.append(nm[:i] + ch + nm[i + 1:]); mkinds.append("typo")

    queries = [render_query(d, int(e), int(a), rng, m)
               for e, a, m in zip(q_ent, q_attr, mentions)]

    for regime in ["structured", "random"]:
        t0 = time.perf_counter()
        keys, vals, code, owners = build_keys(d, regime, rng)
        depth = 20
        lat = Lattice(depth).build(keys, vals)
        build_s = time.perf_counter() - t0
        lat.freeze()
        sec = {"build_seconds": round(build_s, 3), "n_facts": int(len(keys)),
               "nodes": lat.n_nodes, "leaves": lat.n_leaves,
               "lattice_bytes": lat.storage_bytes(),
               "bytes_per_fact": round(lat.storage_bytes() / len(keys), 2)}
        # oracle-key queries
        okeys = np.array([(int(a) << 18) | int(code[int(e)]) for e, a in zip(q_ent, q_attr)], dtype=np.uint64)
        got = lat.get_batch(okeys)
        sec["oracle_accuracy"] = float(np.mean(got == gold))
        # timings: batch walk (repeat x5 over full query set)
        sec["batch_walk_seconds_per_1000q"] = round(timed(lambda: lat.get_batch(okeys), 5) / nq * 1000, 5)
        sec["single_walk_seconds_per_query"] = round(timed(lambda: [lat.get_one(int(k)) for k in okeys], 3) / nq, 7)
        # sorted-array baseline (serious exact index)
        pos = np.searchsorted(keys, okeys)
        sec["sorted_array_accuracy"] = float(np.mean(vals[pos] == gold))
        sec["sorted_batch_seconds_per_1000q"] = round(timed(lambda: np.searchsorted(keys, okeys), 5) / nq * 1000, 5)
        sec["sorted_bytes_per_fact"] = 8  # uint32 key + int32 value (20-bit keys)
        # python dict baseline
        pyd = {int(k): int(v) for k, v in zip(keys, vals)}
        sec["dict_seconds_per_query"] = round(timed(lambda: [pyd[int(k)] for k in okeys], 3) / nq, 7)
        sec["dict_bytes_per_fact_aprox"] = round(sys.getsizeof(pyd) / len(keys), 1)
        # end-to-end LOOM: canonicalize (link+parse) then walk
        t0 = time.perf_counter(); e2e = []
        for q in queries:
            ent, attr, how = linker.parse(q)
            if ent is None: e2e.append(-999999)
            else: e2e.append(lat.get_one((attr << 18) | int(code[ent])))
        canon_s = (time.perf_counter() - t0) / nq
        e2e_arr = np.array(e2e, dtype=np.int32)
        sec["loom_e2e_accuracy"] = float(np.mean(e2e_arr == gold))
        answered = e2e_arr != -999999
        sec["abstain_rate"] = round(float(1 - answered.mean()), 4)
        sec["answered_precision"] = round(float(np.mean(e2e_arr[answered] == gold[answered])), 4) if answered.any() else None
        sec["loom_e2e_seconds_per_query"] = round(canon_s, 7)
        bykind = {}
        for kind in ["exact", "alias", "typo"]:
            idx = [i for i, k in enumerate(mkinds) if k == kind]
            bykind[kind] = round(float(np.mean(np.array(e2e)[idx] == gold[idx])), 4) if idx else None
        sec["loom_accuracy_by_mention"] = bykind
        # consolidation: Zipf popularity over entities, crystallize top-K facts
        ranks = np.arange(1, args.entities + 1)
        pop = 1.0 / ranks; pop /= pop.sum()
        for K in [100, 1000, 5000]:
            hit = float(pop[:K].sum())  # analytic Zipf mass of top-K entities
            wlat = hit * sec["dict_seconds_per_query"] + (1 - hit) * sec["single_walk_seconds_per_query"]
            sec[f"consolidation_K{K}"] = {"zipf_hit_rate": round(float(hit), 4),
                                          "weighted_seconds_per_query": round(float(wlat), 7)}
        # radix variant + large-batch throughput (the GPU-shaped regime)
        t0 = time.perf_counter()
        rad = RadixLattice(depth).build(keys, vals); rad.freeze()
        sec["radix_build_seconds"] = round(time.perf_counter() - t0, 3)
        sec["radix_nodes"] = rad.n_nodes
        sec["radix_bytes_per_fact"] = round(rad.storage_bytes() / len(keys), 2)
        sec["radix_oracle_accuracy"] = float(np.mean(rad.get_batch(okeys) == gold))
        sec["radix_batch_seconds_per_1000q"] = round(timed(lambda: rad.get_batch(okeys), 5) / nq * 1000, 5)
        big_idx = rng.integers(0, len(keys), 50000)
        big_keys = keys[big_idx]
        sec["large_batch_50k"] = {
            "binary_lattice_seconds": round(timed(lambda: lat.get_batch(big_keys), 3), 4),
            "radix_lattice_seconds": round(timed(lambda: rad.get_batch(big_keys), 3), 4),
            "sorted_array_seconds": round(timed(lambda: np.searchsorted(keys, big_keys), 3), 4),
        }
        # measured MPHF (uncompressed Python build; see loom.py docstring)
        t0 = time.perf_counter()
        mphf = BucketPerfectHash(keys, vals)
        sec["mphf_build_seconds"] = round(time.perf_counter() - t0, 3)
        mgot, mknown = mphf.get_batch_checked(okeys)
        sec["mphf_accuracy"] = float(np.mean(mgot == gold))
        sec["mphf_all_known"] = bool(mknown.all())
        sec["mphf_bytes_per_fact_uncompressed"] = round(mphf.storage_bytes() / len(keys), 2)
        sec["mphf_batch_seconds_per_1000q"] = round(timed(lambda: mphf.get_batch(okeys), 5) / nq * 1000, 5)
        # compiler bit-ordering search: build under each candidate ordering
        cand = {
            "identity": list(range(depth - 1, -1, -1)),
            "reversed": list(range(depth)),
            "mi_greedy": mi_order(keys, vals, depth),
            "attr_last": list(range(depth - 3, -1, -1)) + [depth - 1, depth - 2],
        }
        sec["orderings"] = {}
        for name, order in cand.items():
            pk = permute_keys(keys, order, depth)
            so = np.argsort(pk)
            trial = Lattice(depth).build(pk[so], vals[so])
            sec["orderings"][name] = {"nodes": trial.n_nodes,
                                      "bytes_per_fact": round(trial.storage_bytes() / len(keys), 2),
                                      "order_bits_msb_first": [int(x) for x in order]}
        sec["compiler_best_ordering"] = min(sec["orderings"], key=lambda k: sec["orderings"][k]["bytes_per_fact"])
        R[regime] = sec
        print(regime, json.dumps(sec, indent=1))

    # ---- embedding RAG baseline (once, regime-independent) ----
    emb_layer = HashEmbedder(256)
    t0 = time.perf_counter()
    sents = [render_fact(d, int(e), int(a)) for e, a in owners]  # owners order from last build_keys -- rebuild below
    # owners from random build is a permutation-sorted list; its (ent,attr) order matches vals of that build.
    # Recompute matrix aligned to `owners` (ent,attr) pairs directly:
    M = np.stack([emb_layer.embed(s) for s in sents]).astype(np.float32)
    emb_build_s = time.perf_counter() - t0
    qv = np.stack([emb_layer.embed(q) for q in queries])
    # gold fact index in owners order
    owner_index = {oa: i for i, oa in enumerate(owners)}
    gold_idx = np.array([owner_index[(int(e), int(a))] for e, a in zip(q_ent, q_attr)])
    gold_vals_owners = np.array([fact_value(d, e, a) for e, a in owners], dtype=np.int32)
    t0 = time.perf_counter()
    sims = qv @ M.T
    pred_idx = np.argmax(sims, axis=1)
    rag_s = time.perf_counter() - t0
    R["rag"] = {
        "build_seconds": round(emb_build_s, 3),
        "exact_fact_top1_accuracy": round(float(np.mean(pred_idx == gold_idx)), 4),
        "value_accuracy_top1": round(float(np.mean(gold_vals_owners[pred_idx] == gold)), 4),
        "seconds_per_1000_queries_bruteforce": round(rag_s / nq * 1000, 4),
        "bytes_per_fact_float16vec_plus_text": round(256 * 2 + float(np.mean([len(s) for s in sents])), 1),
        "matrix_dim": 256, "note": "hashed-token embeddings, brute-force exact cosine (ANN upper bound for this encoder)",
    }
    print("rag", json.dumps(R["rag"], indent=1))

    # ---- versioning demo on a small lattice ----
    keys8, vals8, code8, _ = build_keys(d, "random", rng)
    keep = keys8[:8000]
    small = Lattice(20).build(keep, vals8[:8000])
    small.freeze()
    r0 = small.root; n0 = small.n_nodes
    kk = int(keep[123]); vv = int(vals8[123]) + 777
    r1 = small.update(r0, kk, vv); small.freeze()
    R["versioning"] = {
        "nodes_before": n0, "nodes_after_1_update": small.n_nodes,
        "nodes_added_per_update": small.n_nodes - n0,
        "old_root_returns_old": small.get_at_root(r0, kk) == int(vals8[123]),
        "new_root_returns_new": small.get_at_root(r1, kk) == vv,
    }
    print("versioning", json.dumps(R["versioning"], indent=1))

    import os
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f: json.dump(R, f, indent=1)
    print("wrote", args.out)


if __name__ == "__main__":
    main()
