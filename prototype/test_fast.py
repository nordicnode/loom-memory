"""C library equivalence + build-speed test. Run: python3 prototype/test_fast.py"""
import sys, time
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from loom import Lattice, RadixLattice
from loom_fast import FastLattice

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    assert cond, name

rng = np.random.default_rng(5)
for depth, n in [(20, 50000), (12, 5000)]:
    keys = np.unique(rng.integers(0, 1 << depth, n)).astype(np.uint64); keys.sort()
    vals = rng.integers(-1000, 1000, len(keys)).astype(np.int32)
    py = Lattice(depth).build(keys, vals).freeze()
    with FastLattice(keys, vals, depth) as fc:
        check(f"d{depth} C binary == Python (values)", bool((fc.get_batch(keys) == vals).all()))
        check(f"d{depth} C binary == Python (nodes/bytes)", fc.n_nodes == py.n_nodes and fc.storage_bytes() == py.storage_bytes())
    if depth % 4 == 0:
        pyr = RadixLattice(depth).build(keys, vals).freeze()
        with FastLattice(keys, vals, depth, radix=True) as fc:
            check(f"d{depth} C radix == Python (values)", bool((fc.get_batch(keys) == vals).all()))
            check(f"d{depth} C radix == Python (nodes/bytes)", fc.n_nodes == pyr.n_nodes and fc.storage_bytes() == pyr.storage_bytes())

# build-speed comparison at 1M facts
n = 1_000_000
keys = np.unique(rng.integers(0, 1 << 20, n)).astype(np.uint64); keys.sort()
vals = rng.integers(0, 10**6, len(keys)).astype(np.int32)
t0 = time.time(); Lattice(20).build(keys, vals); t_py = time.time() - t0
t0 = time.time()
with FastLattice(keys, vals, 20) as fc:
    pass
t_c = time.time() - t0
print(f"build 1M facts: Python {t_py:.2f}s vs C(ck library) {t_c:.3f}s = {t_py/max(t_c,1e-9):.0f}x")
check("C build faster than Python", t_c < t_py)
print("ALL FAST TESTS PASSED")
