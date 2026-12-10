"""Temporal/as-of test: persistent lattice snapshots vs latest-only store.

3,000 people change employers over 2000-2026 (1-3 stints each, gaps allowed).
A snapshot root is kept per year via path-copying updates on one Lattice.
Queries ask "employer of X in year Y?" with an oracle entity link (isolates
temporal semantics from linking). Baselines: as-of roots (correct by
construction) vs a latest-only store (answers every year with the 2026 job).
"""
import sys, time
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from loom import Lattice

rng = np.random.default_rng(11)
N, YEARS = 3000, list(range(2000, 2027))
NEMP = 400
ent_bits = int(np.ceil(np.log2(N)))  # 12
depth = 1 + ent_bits  # single attribute (employer); key = (0<<ent_bits)|idx padded below
depth = depth + (4 - depth % 4) % 4

# gold timelines: employer code per person per year, -1 = unemployed/unknown
gold = np.full((N, len(YEARS)), -1, dtype=np.int32)
changes = {}  # year -> list of (person, employer)
for p in range(N):
    y = YEARS[0]
    while y <= YEARS[-1]:
        emp = int(rng.integers(NEMP))
        dur = int(rng.integers(2, 12))
        for yy in range(y, min(y+dur, YEARS[-1]+1)):
            gold[p, yy-2000] = emp
        if y > YEARS[0]:
            changes.setdefault(y, []).append((p, emp))
        end = y + dur
        if end <= YEARS[-1]:
            changes.setdefault(end, []).append((p, -1))  # stint ended -> unemployed
        y = end + (1 if rng.random() < 0.3 else 0)

def key_of(p):
    return np.uint64(p) << np.uint64(depth - ent_bits)

keys0 = np.array([key_of(p) for p in range(N)], dtype=np.uint64)
vals0 = gold[:, 0].copy()
order = np.argsort(keys0)
lat = Lattice(depth).build(keys0[order], vals0[order])
roots = {2000: lat.root}
n_upd = 0
t0 = time.time()
for yi, y in enumerate(YEARS):
    if y == 2000: continue
    root = roots[y-1]
    for p, emp in sorted(changes.get(y, []), key=lambda t: t[1] != -1):
        root = lat.update(root, int(key_of(p)), int(emp)); n_upd += 1
    roots[y] = root
lat.freeze()
upd_s = time.time() - t0
print(f"persons={N} updates={n_upd} nodes_total={lat.n_nodes} "
      f"nodes/update={(lat.n_nodes)/max(1,n_upd):.1f} update_time={upd_s:.2f}s")

# as-of queries (oracle link)
NQ = 20000
ps = rng.integers(0, N, NQ); ys = rng.integers(0, len(YEARS), NQ)
ok_t = ok_latest = 0
latest_root = roots[YEARS[-1]]
for p, yi in zip(ps, ys):
    y = YEARS[int(yi)]
    want = int(gold[p, yi])
    got = lat.get_at_root(roots[y], int(key_of(int(p))))
    ok_t += got == want
    got_latest = lat.get_at_root(latest_root, int(key_of(int(p))))
    ok_latest += got_latest == want
print(f"as-of accuracy: temporal roots={ok_t/NQ:.4f}  latest-only baseline={ok_latest/NQ:.4f}")

# rebuild-per-year cost comparison: nodes if each snapshot built separately
rebuild_nodes = 0
for yi, y in enumerate(YEARS):
    v = gold[:, yi]
    tmp = Lattice(depth).build(keys0[order], v[order])
    rebuild_nodes += tmp.n_nodes
print(f"nodes persistent(append-only)={lat.n_nodes}  rebuild-every-year={rebuild_nodes}  "
      f"ratio={rebuild_nodes/max(1,lat.n_nodes):.1f}x")
print(f"snapshot storage if persisted per root: roots share structure; "
      f"marginal nodes per year avg={lat.n_nodes/len(YEARS):.0f}")
