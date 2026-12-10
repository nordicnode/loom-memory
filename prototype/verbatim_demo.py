"""Verbatim tier demo: same lattice substrate, keys = token-prefix bits,
value = next token id. Exact continuation retrieval for stored passages
(passes are generated so prefix -> next token is a function)."""
import sys, time
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from loom import RadixLattice, Lattice

rng = np.random.default_rng(7)
firsts = [f"Name{i}" for i in range(400)]
verbs = ["Lives", "Works", "Born"]
cities = [f"City{i}" for i in range(200)]
countries = [f"Country{i}" for i in range(50)]
city_country = {c: countries[i % 50] for i, c in enumerate(cities)}
sentences = []
for i in range(5000):
    c = cities[rng.integers(200)]
    sentences.append([firsts[rng.integers(400)], verbs[rng.integers(3)], c, city_country[c], "."])
vocab = {}
for s in sentences:
    for t in s: vocab.setdefault(t, len(vocab))
print("vocab", len(vocab), "sentences", len(sentences))

# key: first 3 token ids x 10 bits = 30 bits, padded to radix depth 32; value = 4th token id
BITS, DEPTH = 10, 32
def key_of(prefix):
    k = 0
    for t in prefix: k = (k << BITS) | vocab[t]
    return k << (DEPTH - BITS * len(prefix))

pairs = {}
for s in sentences:
    pairs[key_of(s[:3])] = vocab[s[3]]
keys = np.array(sorted(pairs), dtype=np.uint64)
vals = np.array([pairs[int(k)] for k in keys], dtype=np.int32)
lat = RadixLattice(DEPTH).build(keys, vals).freeze()
pred = [(lat.get_one(key_of(s[:3])), vocab[s[3]]) for s in sentences]
acc = float(np.mean([p == a for p, a in pred]))
raw = sum(len(" ".join(s).encode()) for s in sentences)
print(f"unique prefixes {len(keys)} / positions {len(pred)}  exact-continuation accuracy {acc:.3f}")
print(f"radix bytes {lat.storage_bytes()}  raw text bytes {raw}  nodes {lat.n_nodes}")
binlat = Lattice(32).build(keys, vals).freeze()
print(f"binary-lattice bytes {binlat.storage_bytes()}  nodes {binlat.n_nodes}  exact {bool((binlat.get_batch(keys)==vals).all())}")
t0 = time.perf_counter()
for _ in range(20): lat.get_batch(keys[:2000])
print(f"batch walk per 1000 prefixes: {(time.perf_counter()-t0)/20/2:.6f}s")
