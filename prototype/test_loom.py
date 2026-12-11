"""Correctness suite for LOOM prototype. Run: python3 prototype/test_loom.py
Plain asserts; exits nonzero on first failure. Covers binary/radix/MPHF
equivalence, sparse key spaces, permuted bit orderings, persistent
multi-update versioning, and tombstone deletion across old roots."""
import os, sys
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from loom import Lattice, RadixLattice, BucketPerfectHash
from bench import permute_keys

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    assert cond, name

rng = np.random.default_rng(123)
for trial, (depth, n) in enumerate([(12, 500), (20, 20000), (20, 5000)]):
    keys = np.unique(rng.integers(0, 1 << depth, n)).astype(np.uint64); keys.sort()
    vals = rng.integers(-1000, 1000, len(keys)).astype(np.int32)
    lat = Lattice(depth).build(keys, vals).freeze()
    check(f"t{trial} binary exact", bool((lat.get_batch(keys) == vals).all()))
    check(f"t{trial} binary single==batch", all(lat.get_one(int(k)) == int(v) for k, v in zip(keys[:50], vals[:50])))
    rad = RadixLattice(depth).build(keys, vals).freeze()
    check(f"t{trial} radix exact", bool((rad.get_batch(keys) == vals).all()))
    mphf = BucketPerfectHash(keys, vals)
    got, known = mphf.get_batch_checked(keys)
    check(f"t{trial} mphf exact+known", bool((got == vals).all() and known.all()))
    unk = rng.integers(0, 1 << depth, 4000).astype(np.uint64)
    _, ku = mphf.get_batch_checked(unk)
    inset = set(keys.tolist())
    fp = sum(1 for k, kk in zip(unk.tolist(), ku.tolist()) if kk and k in inset)  # known keys must match
    check(f"t{trial} mphf no false negatives on present keys", fp == sum(1 for k in unk.tolist() if k in inset))
    # permuted ordering correctness: any bit order is a valid lattice
    order = list(rng.permutation(depth))
    pk = permute_keys(keys, order, depth); so = np.argsort(pk)
    plat = Lattice(depth).build(pk[so], vals[so]).freeze()
    check(f"t{trial} permuted-order lattice exact", bool((plat.get_batch(pk) == vals).all()))

# structured collapse: value determined by top bits -> tiny lattice
keys = np.arange(8192, dtype=np.uint64)
vals = ((np.arange(8192) // 512) * 13).astype(np.int32)
lat = Lattice(13).build(keys, vals).freeze()
check("structured collapse exact", bool((lat.get_batch(keys) == vals).all()))
check("structured collapse small", lat.n_nodes < 200)

# persistent multi-update + tombstone across versions
keys = np.arange(2000, dtype=np.uint64) * 7 % 2000  # unsorted-ish unique below
keys = np.unique(rng.integers(0, 1 << 20, 4000)).astype(np.uint64); keys.sort()
vals = rng.integers(0, 5000, len(keys)).astype(np.int32)
lat = Lattice(20).build(keys, vals); lat.freeze()
roots = [lat.root]
expect = {int(k): int(v) for k, v in zip(keys, vals)}
history = [dict(expect)]
for i in range(60):
    k = int(keys[rng.integers(len(keys))])
    v = -1 if i % 10 == 9 else int(rng.integers(10**6))  # every 10th: tombstone
    roots.append(lat.update(roots[-1], k, v))
    expect[k] = v
    history.append(dict(expect))
lat.freeze()
ok = True
probe = [int(k) for k in keys[rng.integers(len(keys), size=25)]]
for r, hist in zip(roots, history):
    for k in probe:
        if lat.get_at_root(r, k) != hist[k]:
            ok = False
check("persistent multi-version + tombstone (61 roots x 25 probes)", ok)
check("update nodes bounded (~depth each)", lat.n_nodes < 4000 * 20)

# sparse keyspace: absent regions must not corrupt present keys
keys = np.array([0, 5, 999999, 1048575], dtype=np.uint64)
vals = np.array([11, 22, 33, 44], dtype=np.int32)
lat = Lattice(20).build(keys, vals).freeze()
check("sparse extreme keys exact", bool((lat.get_batch(keys) == vals).all()))

# regression (v4): repeating [a,b] patterns create identical subtrees at
# consecutive levels; the old l==r skip shortcut chained and misaligned walks
pat_keys = np.arange(8192, dtype=np.uint64)
pat_vals = np.array([(i // 2) % 2 + (i % 2) * 7 for i in range(8192)], dtype=np.int32)
plat_pat = Lattice(13).build(pat_keys, pat_vals).freeze()
check("repeating-pattern lattice exact (skip regression)", bool((plat_pat.get_batch(pat_keys) == pat_vals).all()))
prad_pat = RadixLattice(16).build(pat_keys.astype(np.uint64), pat_vals).freeze()
check("repeating-pattern radix exact", bool((prad_pat.get_batch(pat_keys) == pat_vals).all()))
# API hardening: duplicate keys must raise, not silently corrupt
try:
    Lattice(12).build(np.array([5, 5, 9], dtype=np.uint64), np.array([1, 2, 3], dtype=np.int32))
    check("duplicate keys raise", False)
except ValueError:
    check("duplicate keys raise", True)

# regression: updating one key inside a collapsed pure segment must not
# corrupt sibling keys (leaf expansion along the target path only)
pkeys = np.arange(4096, dtype=np.uint64)
pvals = ((np.arange(4096) // 256) * 7).astype(np.int32)
plat2 = Lattice(12).build(pkeys, pvals)
proot = plat2.update(plat2.root, 5, 999)
plat2.freeze()
check("pure-segment update: target changed", plat2.get_at_root(proot, 5) == 999)
check("pure-segment update: sibling intact", plat2.get_at_root(proot, 6) == 0)
check("pure-segment update: old root intact", plat2.get_at_root(plat2.root, 5) == 0)

# persistence: save/load round-trip + post-load persistent update
import tempfile as _tf
_suite_path = os.path.join(_tf.mkdtemp(prefix="loom_suite_"), "loom_suite.npz")
lat.save(_suite_path)
ld = Lattice.load(_suite_path)
check("persistence round-trip exact", bool((ld.get_batch(keys) == lat.get_batch(keys)).all()))
r_new = ld.update(ld.root, int(keys[0]), 31337)
ld.freeze()
check("post-load update + old root intact",
      ld.get_at_root(r_new, int(keys[0])) == 31337 and ld.get_at_root(ld.root, int(keys[0])) == lat.get_at_root(lat.root, int(keys[0])))

# prefix enumeration over a dense keyspace
from loom import Lattice as _L
dk = np.arange(1024, dtype=np.uint64); dv = (np.arange(1024) % 97).astype(np.int32)
dl = _L(10).build(dk, dv).freeze()
pairs, trunc = dl.enumerate_prefix(0b101, 3)
check("enumerate_prefix dense exact", (not trunc) and dict(pairs) == {int(k): int(v) for k, v in zip(dk.tolist(), dv.tolist()) if (int(k) >> 7) == 0b101})

# sparse keyspace: absent keys must return sentinel -1, never a neighbour's
# value (v9 fabrication regression). Pure segments collapse only when full.
skeys = np.array([(0<<2)|0,(0<<2)|1,(1<<2)|1,(1<<2)|2], dtype=np.uint64)
svals = np.array([1815,1900,1947,2000], dtype=np.int32)
slat = Lattice(4).build(skeys, svals).freeze()
check("sparse: absent founded is -1", slat.get_one((1<<2)|0) == -1)
check("sparse: present values intact", slat.get_one((0<<2)|0) == 1815 and slat.get_one((1<<2)|1) == 1947)
check("sparse: all absent slots -1", all(slat.get_one((a<<2)|e) == -1 for a in range(2) for e in range(4)
      if ((a<<2)|e) not in set(skeys.tolist())))

# regression: attr canonicalisation (birthYear -> birthyear) must not break
# intent-based attribute parsing (token-equality predicates on CamelCase
# tokens silently stopped firing for canonical lowercase attributes)
from linkutil import parse_attr_for
import loom_core as _lc
for attrs in (["birthyear", "deathyear", "primaryprofession"],
              ["birthYear", "deathYear", "primaryProfession"]):
    check(f"parse_attr_for born canonical {attrs[0]}", parse_attr_for("When was Ada Lovelace born?", attrs) == 0)
    check(f"parse_attr_for die canonical {attrs[0]}", parse_attr_for("When did Ada Lovelace die?", attrs) == 1)
    check(f"parse_attr_for profession canonical {attrs[0]}", parse_attr_for("What is Ada Lovelace's primary profession?", attrs) == 2)

# regression: ISO negative/large years parse by full digit run, not s[:4]
check("parse_year BC ISO", _lc._parse_year("-0044-03-15T00:00:00Z") == -44)
check("parse_year 5-digit ISO", _lc._parse_year("10000-01-01") == 10000)
check("parse_year plain negative", _lc._parse_year("-44") == -44)
check("parse_year common ISO", _lc._parse_year("1815-12-10T00:00:00Z") == 1815)

print("ALL TESTS PASSED")
