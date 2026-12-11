r"""Hard real-world evaluation v9: IMDb names (200k people sample).

Real messiness: duplicate primary names (many different people share a
name), missing years (\N), multi-valued professions, unicode names.
Adversarial queries: surname-only, initial+surname, keyboard-adjacent
typos, swapped names, unknown entities, unknown attributes, negation.

Systems: LOOM (store + linker), BM25, hashed-embedding cosine,
SQLite exact-match (naive first-row), SQLite FTS5 ranking.
Gold: entity-id level. Abstain-gold items score correct only on abstention
(LOOM can abstain; BM25/FTS/embed always answer and lose those points).

Run: python3 prototype/hard_eval.py   (needs data/imdb_names_sample.tsv)
"""
import csv, json, math, os, random, re, sqlite3, sys, time
from collections import Counter, defaultdict
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loom_core
from linkutil import Linker2, capital_spans, find_entity, normalize
from bench import HashEmbedder

rng = random.Random(99)
STORE = "/tmp/opencode/hard_imdb_store"
DB = "/tmp/opencode/hard_imdb.sqlite"
os.makedirs("/tmp/opencode", exist_ok=True)

# ---------- load IMDb names ----------
people = {}   # nconst -> {name, birthYear:{}, deathYear:{}, primaryProfession:{}}
with open("data/imdb_names_sample.tsv", encoding="utf-8") as f:
    rd = csv.DictReader(f, delimiter="\t")
    for r in rd:
        e = people.setdefault(r["nconst"], {"name": r["primaryName"], "birthYear": set(),
                                            "deathYear": set(), "primaryProfession": set()})
        for a in ("birthYear", "deathYear", "primaryProfession"):
            v = r.get(a) or ""
            if v and v != "\\N":
                e[a].add(v)
ATTRS = ["birthYear", "deathYear", "primaryProfession"]
persons = list(people.values())
ids = list(people.keys())
id_to_idx = {pid: i for i, pid in enumerate(ids)}
name_counts = Counter(normalize(p["name"]) for p in persons)
dup_names = sum(1 for n, c in name_counts.items() if c > 1)
sorted_ids = [pid for pid, _e in sorted(people.items(), key=lambda kv: normalize(kv[1]["name"]))]
print(f"people={len(persons)} duplicate normalized name strings={dup_names}")

t0 = time.time()
summary = loom_core.ingest_people(people, ATTRS, STORE)
print(f"LOOM ingest: {summary} in {time.time()-t0:.1f}s")

# ---------- query generation ----------
KB_ADJ = {"a":"qwsz","b":"vghn","c":"xdfv","d":"serfcx","e":"wsdr","f":"drtg","g":"ftyh","h":"gyuj",
          "i":"ujko","j":"uhki","k":"ijol","l":"kop","m":"njk","n":"bmhj","o":"iklp","p":"ol",
          "q":"wa","r":"edft","s":"awedxz","t":"rfgy","u":"yhji","v":"cfgb","w":"qase","x":"zsdc",
          "y":"tghu","z":"asx"}
def kb_typo(name):
    cand = [i for i, c in enumerate(name) if c.lower() in KB_ADJ]
    if not cand: return name
    i = rng.choice(cand)
    repl = rng.choice(KB_ADJ[name[i].lower()])
    return name[:i] + (repl.upper() if name[i].isupper() else repl) + name[i+1:]

def mention(name, r):
    toks = name.split()
    if r < 0.35: return name, "exact"
    if r < 0.50 and len(toks) >= 2: return toks[-1], "surname"
    if r < 0.60 and len(toks) >= 2: return toks[0][0] + " " + toks[-1], "initial"
    if r < 0.70: return name.lower(), "stated-lower"
    if r < 0.85: return kb_typo(name), "typo"
    if r < 0.90 and len(toks) >= 2: return " ".join(reversed(toks)), "reversed"
    return name, "exact"

TEMPLATES = {
    "birthYear": ["When was {m} born?", "In what year was {m} born?", "What birth year is listed for {m}?"],
    "deathYear": ["When did {m} die?", "In what year did {m} die?"],
    "primaryProfession": ["What is {m}'s primary profession?", "What does {m} do for a living?"],
}
STORE_T = {
    "birthYear": "{n}'s birth year is {v}.",
    "deathYear": "{n}'s death year is {v}.",
    "primaryProfession": "{n}'s primary profession is {v}.",
}

pool = [(pid, a) for pid, e in people.items() for a in ATTRS if e[a]]
NQ = 4000
queries = []  # (gold_person_id or None, gold_attr or None, gold_values set, question, kind, abstain_gold)
for _ in range(NQ):
    r = rng.random()
    if r < 0.05:  # unknown entity
        fake = rng.choice(["Zorblax Fnord", "Xyzzy Plugh", "Nobody McNobodyface"])
        queries.append((None, None, set(), f"When was {fake} born?", "unknown-entity", True))
        continue
    if r < 0.10:  # unknown attribute for a real entity
        pid, a = pool[rng.randrange(len(pool))]
        m, _k = mention(people[pid]["name"], rng.random())
        queries.append((pid, None, set(), f"What is {m}'s favorite color?", "unknown-attr", True))
        continue
    if r < 0.14:  # negation (unsupported -> abstain expected)
        pid, a = pool[rng.randrange(len(pool))]
        if a != "primaryProfession": continue
        m, _k = mention(people[pid]["name"], rng.random())
        queries.append((pid, a, set(), f"What profession does {m} no longer have?", "negation", True))
        continue
    pid, a = pool[rng.randrange(len(pool))]
    m, kind = mention(people[pid]["name"], rng.random())
    q = rng.choice(TEMPLATES[a]).format(m=m)
    queries.append((pid, a, set(people[pid][a]), q, kind, False))
print(f"queries={len(queries)}")

def person_idx(pid):
    return id_to_idx[pid]

# ---------- LOOM system (warm: load once) ----------
man, lat = loom_core.load_store(STORE)
linker = loom_core.load_persisted_linker(STORE, man)
def loom_solve(q):
    if any(ph in q.lower() for ph in loom_core.NEGATION_PHRASES):
        return None, "negation-unsupported"
    ent, ai, how = find_entity(q, linker, attrs=man["attrs"])
    if ent is None and how == "ambiguous":
        ent2, how2 = loom_core._contextual_resolve(linker, man, lat, q)
        if ent2 is not None: ent, how = ent2, how2
    if ent is None or ai < 0 or ai >= len(man["attrs"]):
        return None, how
    attr = man["attrs"][ai]
    v = loom_core.do_lookup(man, lat, ent, attr)
    if v is None:
        return None, "missing-fact"
    return (sorted_ids[ent], attr, v), how

# ---------- documents for BM25 / FTS / embed ----------
docs, doc_fact = [], []
for pid, e in people.items():
    for a in ATTRS:
        for v in sorted(e[a])[:1]:
            docs.append(STORE_T[a].format(n=e["name"], v=v))
            doc_fact.append((pid, a, v))
print(f"docs={len(docs)}")

def toks(s): return re.findall(r"[a-z0-9]+", normalize(s))
doc_toks = [toks(d) for d in docs]
Ndoc = len(docs)
df = Counter()
for dt in doc_toks:
    for t in set(dt): df[t] += 1
avgdl = float(np.mean([len(d) for d in doc_toks]))
inv = defaultdict(list)
for di, dt in enumerate(doc_toks):
    for t, c in Counter(dt).items(): inv[t].append((di, c))
def bm25_top(qtext):
    scores = defaultdict(float); k1, b = 1.5, 0.75
    for t in set(toks(qtext)):
        if t not in inv or df[t] > 0.2 * Ndoc: continue  # skip ultra-common tokens (attr words)
        idf = math.log(1 + (Ndoc - df[t] + 0.5) / (df[t] + 0.5))
        for di, c in inv[t]:
            dl = len(doc_toks[di])
            scores[di] += idf * c * (k1+1) / (c + k1*(1-b+b*dl/avgdl))
    return max(scores, key=scores.get) if scores else -1

# ---------- SQLite exact + FTS5 ----------
if os.path.exists(DB): os.remove(DB)
con = sqlite3.connect(DB)
con.execute("CREATE TABLE facts(person_id TEXT, name TEXT, attr TEXT, value TEXT)")
con.execute("CREATE INDEX idx_facts ON facts(name, attr)")
con.execute("CREATE VIRTUAL TABLE fts USING fts5(sentence)")
con.executemany("INSERT INTO facts VALUES (?,?,?,?)",
                [(pid, people[pid]["name"], a, v) for pid, a, v in doc_fact])
con.executemany("INSERT INTO fts(rowid, sentence) VALUES (?,?)",
                [(i+1, d) for i, d in enumerate(docs)])
con.commit()

def sqlite_solve(q):
    # span-extract mention like a naive app would (capital spans), parse attr by keywords
    from linkutil import parse_attr_for
    ai = parse_attr_for(q, ATTRS)
    if ai < 0: return None
    attr = ATTRS[ai]
    for sp in capital_spans(q):
        rows = con.execute("SELECT person_id, value FROM facts WHERE name=? AND attr=? LIMIT 1",
                           (sp, attr)).fetchall()
        if rows: return (rows[0][0], attr, rows[0][1])
    for sp in capital_spans(q):
        rows = con.execute("SELECT person_id, value FROM facts WHERE lower(name)=lower(?) AND attr=? LIMIT 1",
                           (sp, attr)).fetchall()
        if rows: return (rows[0][0], attr, rows[0][1])
    return None

def fts_solve(q):
    from linkutil import parse_attr_for
    ai = parse_attr_for(q, ATTRS)
    attr_word = {"birthYear": "birth", "deathYear": "death", "primaryProfession": "profession"}
    spans = capital_spans(q)
    name_toks = []
    for sp in spans:
        name_toks += toks(sp)
    terms = list(dict.fromkeys(name_toks + ([attr_word[ATTRS[ai]]] if 0 <= ai < len(ATTRS) else [])))
    if not terms: return None
    for joiner in (" AND ", " OR "):
        q_fts = joiner.join(f'"{t}"' for t in terms)
        try:
            rows = con.execute("SELECT rowid FROM fts WHERE fts MATCH ? ORDER BY bm25(fts) LIMIT 1",
                               (q_fts,)).fetchall()
        except sqlite3.Error:
            continue
        if rows: return doc_fact[rows[0][0]-1]
    return None

# ---------- hashed embedding ----------
emb = HashEmbedder(256)
# fast doc embedding: token-vector matrix + segment sums (avoids 550k embed() calls)
_tok_index = {}
def _tok_id(t):
    if t not in _tok_index: _tok_index[t] = len(_tok_index)
    return _tok_index[t]
_doc_tok_ids = [[_tok_id(t) for t in dt] for dt in doc_toks]
_TM = np.stack([emb.tokvec(t) for t, _ in sorted(_tok_index.items(), key=lambda kv: kv[1])]).astype(np.float32)
M = np.zeros((len(docs), 256), dtype=np.float32)
for _di, _ids in enumerate(_doc_tok_ids):
    if _ids: M[_di] = _TM[_ids].mean(axis=0)
_n = np.linalg.norm(M, axis=1, keepdims=True); M = (M / np.maximum(_n, 1e-9)).astype(np.float32)
qv = np.stack([emb.embed(q) for *_, q, _k, _ab in [(qq[0], qq[1], qq[3], qq[4], qq[5]) for qq in queries]] ) if False else None

systems = {}
# LOOM
t0 = time.time(); loom_res, loom_times = [], []
for pid, a, gold, q, kind, abstain in queries:
    s0 = time.time()
    got, how = loom_solve(q)
    loom_times.append(time.time()-s0)
    if abstain:
        loom_res.append(got is None)
    else:
        # store attrs are canonicalised lowercase; gold attrs keep the
        # source CamelCase (birthYear) -- compare case-insensitively
        loom_res.append(got is not None and got[0] == pid and got[1].lower() == a.lower() and got[2] in gold)
loom_times = np.array(loom_times)
systems["LOOM"] = {"acc": float(np.mean(loom_res)),
                   "lat_ms_p50": float(np.percentile(loom_times, 50)*1000),
                   "lat_ms_p99": float(np.percentile(loom_times, 99)*1000)}
print("LOOM", systems["LOOM"])

def eval_solver(solver, name):
    res = []
    for pid, a, gold, q, kind, abstain in queries:
        got = solver(q)
        if abstain:
            res.append(got is None)
        else:
            res.append(got is not None and got[0] == pid and got[1].lower() == a.lower() and got[2] in gold)
    systems[name] = {"acc": float(np.mean(res))}
    by_kind = {}
    for kind in sorted({qq[4] for qq in queries}):
        idxs = [i for i, qq in enumerate(queries) if qq[4] == kind]
        by_kind[kind] = round(float(np.mean([res[i] for i in idxs])), 4)
    systems[name]["by_kind"] = by_kind
    print(name, systems[name])

eval_solver(lambda q: (doc_fact[bm25_top(q)] if bm25_top(q) >= 0 else None), "BM25")
eval_solver(sqlite_solve, "SQLite-exact")
eval_solver(fts_solve, "SQLite-FTS5")
# embedding
qv = np.stack([emb.embed(qq[3]) for qq in queries])
pred = np.argmax(qv @ M.T, axis=1)
def embed_solve_idx(i):
    return doc_fact[int(pred[i])]
res = []
for i, (pid, a, gold, q, kind, abstain) in enumerate(queries):
    got = embed_solve_idx(i)
    res.append(False if abstain else (got[0] == pid and got[1].lower() == a.lower() and got[2] in gold))
systems["EMBED"] = {"acc": float(np.mean(res))}
print("EMBED", systems["EMBED"])

# per-kind LOOM breakdown
by_kind = {}
for kind in sorted({qq[4] for qq in queries}):
    idxs = [i for i, qq in enumerate(queries) if qq[4] == kind]
    by_kind[kind] = round(float(np.mean([loom_res[i] for i in idxs])), 4)
systems["LOOM"]["by_kind"] = by_kind
print("LOOM by_kind", by_kind)

store_bytes = sum(os.path.getsize(os.path.join(STORE, f)) for f in os.listdir(STORE))
out = {"people": len(persons), "facts": len(doc_fact), "duplicate_names": dup_names,
       "queries": len(queries), "systems": systems,
       "loom_store_bytes": store_bytes, "sqlite_db_bytes": os.path.getsize(DB),
       "doc_bytes": sum(len(d.encode()) for d in docs)}
with open("results/hard_eval.json", "w") as f: json.dump(out, f, indent=1)
print(json.dumps(out, indent=1))
