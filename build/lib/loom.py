"""LOOM prototype: minimized multi-valued decision lattice (DAG) memory.

Keys are fixed-length bit vectors (most-significant bit tested first).
The lattice is built bottom-up conceptually via recursion + hash-consing:
identical subtrees (level, left, right) are merged into one node, and a
segment whose values are all equal collapses to a single leaf. The result
is a DAG, not a tree: suffix structure shared across keys is stored once.

Retrieval is a deterministic walk of at most `depth` pointer chases.
Updates are path-copying (persistent): only nodes on the changed path are
created, old roots keep answering old-version queries.
"""
import numpy as np


def _splitmix64(x):
    x = (x + np.uint64(0x9E3779B97F4A7C15)) & np.uint64(0xFFFFFFFFFFFFFFFF)
    x = ((x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)) & np.uint64(0xFFFFFFFFFFFFFFFF)
    x = ((x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)) & np.uint64(0xFFFFFFFFFFFFFFFF)
    return x ^ (x >> np.uint64(31))


def _check_keys(keys, require_sorted=True):
    keys = np.asarray(keys, dtype=np.uint64)
    if len(keys) == 0:
        raise ValueError("empty key set: need at least one key")
    if require_sorted and len(keys) > 1 and bool(np.any(keys[1:] <= keys[:-1])):
        raise ValueError("keys must be strictly increasing (sorted and unique); "
                         "duplicates or out-of-order keys silently corrupt the lattice")
    if not require_sorted and len(np.unique(keys)) != len(keys):
        raise ValueError("duplicate keys detected: perfect hash requires a set")
    return keys


class BucketPerfectHash:
    """Functional minimal perfect hash, RecSplit-shaped: keys are routed by
    hash-trie bits to tiny buckets (avg ~4 keys), then a per-bucket seed
    search makes the bucket mapping injective into a power-of-two slot
    table. This Python build is UNCOMPRESSED (u32 seeds/masks/offsets,
    u32 fingerprints): it exists to measure correct MPHF query latency and
    unknown-key detection. Bit-packed production encoding follows RecSplit
    (1.56 bits/key overhead claimed in the paper) -- see DESIGN.md."""

    def __init__(self, keys, values, avg_bucket=4):
        keys = _check_keys(keys, require_sorted=False)
        values = np.asarray(values, dtype=np.int32)
        n = len(keys)
        self.n = n
        self.depth = max(1, int(np.ceil(np.log2(max(1, n / avg_bucket)))))
        self.nb = 1 << self.depth
        h = _splitmix64(keys)
        bidx = (h >> np.uint64(64 - self.depth)).astype(np.int64) if self.depth else np.zeros(n, np.int64)
        order = np.argsort(bidx, kind="stable")
        bk_all, bv_all = keys[order], values[order]
        counts = np.bincount(bidx, minlength=self.nb)
        self.offsets = np.zeros(self.nb + 1, dtype=np.int64)
        self.seeds = np.zeros(self.nb, dtype=np.uint32)
        self.masks = np.zeros(self.nb, dtype=np.uint32)
        slot_keys, slot_vals = [], []
        total = 0
        self.max_seed = 0
        M = (1 << 64) - 1
        def sm64(x):
            x = (x + 0x9E3779B97F4A7C15) & M
            x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & M
            x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & M
            return x ^ (x >> 31)
        pos = 0
        for b in range(self.nb):
            cnt = int(counts[b])
            bk = bk_all[pos:pos + cnt]; bv = bv_all[pos:pos + cnt]; pos += cnt
            size = 8
            while size < cnt: size <<= 1
            mask = size - 1
            K = np.full(size, 0xFFFFFFFF, dtype=np.uint32)
            V = np.full(size, -1, dtype=np.int32)
            if cnt:
                seed = 0
                while True:
                    seen = set(); ok = True
                    for k in bk.tolist():
                        s = sm64(k + seed * 0xD1B54A32D192ED03 + 1) & mask
                        if s in seen: ok = False; break
                        seen.add(s)
                    if ok: break
                    seed += 1
                self.max_seed = max(self.max_seed, seed)
                self.seeds[b] = seed; self.masks[b] = mask
                self.offsets[b] = total
                for k, v in zip(bk.tolist(), bv.tolist()):
                    s = sm64(k + seed * 0xD1B54A32D192ED03 + 1) & mask
                    K[s] = k & 0xFFFFFFFF; V[s] = v
            else:
                self.masks[b] = mask; self.offsets[b] = total
            slot_keys.append(K); slot_vals.append(V); total += size
        self.offsets[self.nb] = total
        self.slot_keys = np.concatenate(slot_keys) if slot_keys else np.zeros(0, np.uint32)
        self.slot_vals = np.concatenate(slot_vals) if slot_vals else np.zeros(0, np.int32)
        self.total_slots = int(total)

    def _slots(self, keys_arr):
        keys_arr = np.asarray(keys_arr, dtype=np.uint64)
        b = (_splitmix64(keys_arr) >> np.uint64(64 - self.depth)).astype(np.int64)
        s = self.seeds[b].astype(np.uint64)
        local = (_splitmix64(keys_arr + s * np.uint64(0xD1B54A32D192ED03) + np.uint64(1))
                 & self.masks[b].astype(np.uint64)).astype(np.int64)
        return b, self.offsets[b] + local

    def get_batch(self, keys_arr):
        _, slot = self._slots(keys_arr)
        return self.slot_vals[slot]

    def get_batch_checked(self, keys_arr):
        """(values, known_mask): known=False where the slot fingerprint
        does not match the queried key (unknown keys)."""
        keys_arr = np.asarray(keys_arr, dtype=np.uint64)
        _, slot = self._slots(keys_arr)
        known = self.slot_keys[slot] == (keys_arr & np.uint64(0xFFFFFFFF)).astype(np.uint32)
        return self.slot_vals[slot], known

    def storage_bytes(self, with_fingerprint=True):
        b = self.nb * (4 + 4 + 8) + 8  # seeds + masks + offsets
        b += self.total_slots * 4        # values
        if with_fingerprint: b += self.total_slots * 4
        return int(b)


class Lattice:
    def __init__(self, depth):
        self.depth = int(depth)
        self.left = []        # child node id when bit=0, -1 for leaves
        self.right = []       # child node id when bit=1, -1 for leaves
        self.leaf_val = []    # int32 value code for leaves, 0 for internal
        self.is_leaf = []
        self.level_of = []    # builder level per node (255 for leaves)
        self.intern = {}      # (level, left, right) -> node id ; ('L', val) -> node id
        self.root = -1
        self._dirty = True    # lists changed since last freeze()

    # ---------- construction ----------
    def _leaf(self, val):
        k = ("L", int(val))
        nid = self.intern.get(k)
        if nid is None:
            nid = len(self.left)
            self.left.append(-1); self.right.append(-1)
            self.leaf_val.append(int(val)); self.is_leaf.append(True); self.level_of.append(255)
            self.intern[k] = nid
        return nid

    def _node(self, level, l, r):
        # NOTE: no l==r shortcut. Skipping a level is only sound for a single
        # level; chained skips misalign the level-driven walk (regression
        # found in v4 tensor tests: adjacent key pairs returned wrong values).
        k = (level, l, r)
        nid = self.intern.get(k)
        if nid is None:
            nid = len(self.left)
            self.left.append(l); self.right.append(r)
            self.leaf_val.append(0); self.is_leaf.append(False); self.level_of.append(level)
            self.intern[k] = nid
        return nid

    def build(self, keys, values):
        """keys: uint64 array sorted ascending; values: int32 per key."""
        keys = _check_keys(keys, require_sorted=True)
        self._dirty = True
        values = np.asarray(values, dtype=np.int32)
        assert len(keys) == len(values)
        self.root = self._build(keys, values, 0, len(keys), 0)
        return self

    def _build(self, keys, values, lo, hi, level):
        if hi - lo == 0:
            return self._leaf(-1)  # absent sentinel (unused in benchmarks)
        # Pure segment -> one leaf (where structured corpora compress).
        # CRITICAL (v9): only collapse when the segment is FULLY populated
        # (hi-lo == whole key range). Collapsing a sparse segment would
        # fabricate values for absent keys inside its range.
        span = 1 << (self.depth - level)
        if hi - lo == span and (hi - lo <= 4096 or level < 8):
            v0 = values[lo]
            if bool(np.all(values[lo:hi] == v0)):
                return self._leaf(int(v0))
        if level >= self.depth:
            return self._leaf(int(values[lo]))
        shift = self.depth - 1 - level
        # partition: bit value at this level via threshold on the
        # key with lower bits masked out is not contiguous in general, so
        # search on the projected key. Keys are built so tested bits are
        # the top bits in order: bit = (key >> shift) & 1, and within a
        # segment sharing the prefix, keys split contiguously at 2^shift
        # boundaries of the remaining suffix. Use binary search on the
        # boundary value formed by the segment prefix + 1<<(shift).
        # Prefix bits above `shift` are common to the segment.
        prefix = int(keys[lo]) & (~((1 << (shift + 1)) - 1))
        boundary = prefix | (1 << shift)
        mid = lo + int(np.searchsorted(keys[lo:hi], np.uint64(boundary), side="left"))
        left = self._build(keys, values, lo, mid, level + 1)
        right = self._build(keys, values, mid, hi, level + 1)
        return self._node(level, left, right)

    # ---------- freeze to arrays ----------
    def save(self, path):
        import os
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp.npz"
        with open(tmp, "wb") as fh:
            self._savez(fh)
            fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)

    def _savez(self, fh):
        np.savez(fh,
                 left=np.array(self.left, dtype=np.int32),
                 right=np.array(self.right, dtype=np.int32),
                 val=np.array(self.leaf_val, dtype=np.int32),
                 leaf=np.array(self.is_leaf, dtype=bool),
                 level=np.array(self.level_of, dtype=np.int32),
                 root=np.int64(self.root), depth=np.int64(self.depth))

    @classmethod
    def load(cls, path, for_query=False):
        d = np.load(path)
        obj = cls(int(d["depth"]))
        obj.left = d["left"].astype(np.int64).tolist()
        obj.right = d["right"].astype(np.int64).tolist()
        obj.leaf_val = d["val"].astype(np.int64).tolist()
        obj.is_leaf = d["leaf"].tolist()
        obj.level_of = d["level"].astype(np.int64).tolist()
        obj.root = int(d["root"])
        if for_query:
            obj.intern = {}
            obj._intern_built = False
            return obj.freeze()
        obj._intern_built = True
        obj.intern = {}
        for i in range(len(obj.left)):
            if obj.is_leaf[i]:
                obj.intern[("L", obj.leaf_val[i])] = i
            elif obj.right[i] != obj.left[i]:
                obj.intern[(obj.level_of[i], obj.left[i], obj.right[i])] = i
        return obj.freeze()

    def _ensure_frozen(self):
        if self._dirty or not hasattr(self, "left_a"):
            self.freeze()

    def freeze(self):
        self._dirty = False
        self.left_a = np.array(self.left, dtype=np.int32)
        self.right_a = np.array(self.right, dtype=np.int32)
        self.val_a = np.array(self.leaf_val, dtype=np.int32)
        self.leaf_a = np.array(self.is_leaf, dtype=bool)
        return self

    # ---------- query ----------
    def get_one(self, key):
        node = self.root
        for level in range(self.depth):
            if self.is_leaf[node]:
                break
            bit = (key >> (self.depth - 1 - level)) & 1
            node = self.right[node] if bit else self.left[node]
        return self.leaf_val[node]

    def get_batch(self, keys_arr):
        self._ensure_frozen()
        keys_arr = np.atleast_1d(np.asarray(keys_arr, dtype=np.uint64))
        node = np.full(len(keys_arr), self.root, dtype=np.int32)
        for level in range(self.depth):
            alive = ~self.leaf_a[node]
            if not bool(alive.any()):
                break
            bit = ((keys_arr >> np.uint64(self.depth - 1 - level)) & np.uint64(1)).astype(bool)
            child = np.where(bit, self.right_a[node], self.left_a[node])
            node = np.where(alive, child, node)
        return self.val_a[node]

    def enumerate_prefix(self, prefix, prefix_len, limit=1_000_000):
        """All (key, value) pairs under a key prefix, expanding collapsed
        leaves into their full key range. Returns (pairs, truncated)."""
        out = []
        def rec(node, level, key_so_far):
            if len(out) >= limit:
                return
            if self.is_leaf[node] or level >= self.depth:
                span = 1 << (self.depth - level)
                base = key_so_far << (self.depth - level)
                for k in range(base, min(base + span, base + span)):
                    if len(out) >= limit: return
                    out.append((int(k), int(self.leaf_val[node])))
                return
            bit = (prefix >> (prefix_len - 1 - level)) & 1 if level < prefix_len else None
            if bit is None:
                rec(self.left[node], level + 1, key_so_far << 1)
                rec(self.right[node], level + 1, (key_so_far << 1) | 1)
            else:
                rec(self.right[node] if bit else self.left[node], level + 1,
                    (key_so_far << 1) | int(bit))
        if prefix_len > self.depth:
            raise ValueError(f"prefix_len {prefix_len} exceeds lattice depth {self.depth}")
        rec(self.root, 0, 0)
        return out, len(out) >= limit

    # ---------- persistent update (path copying) ----------
    def update(self, root, key, value):
        """Return a new root; `root` and the arrays' old nodes stay valid.
        New nodes are appended (lists grow); arrays refresh lazily on get_batch."""
        if not getattr(self, "_intern_built", True):
            self.intern = {}
            for i in range(len(self.left)):
                if self.is_leaf[i]:
                    self.intern[("L", self.leaf_val[i])] = i
                elif self.right[i] != self.left[i]:
                    self.intern[(self.level_of[i], self.left[i], self.right[i])] = i
            self._intern_built = True
        def rec(node, level):
            if level >= self.depth:
                return self._leaf(value)
            if self.is_leaf[node]:
                # collapsed pure segment: expand only along the target path,
                # keeping the old leaf as the sibling subtree (O(depth) nodes)
                bit = (key >> (self.depth - 1 - level)) & 1
                child = rec(node, level + 1)
                return self._node(level, node, child) if bit else self._node(level, child, node)
            bit = (key >> (self.depth - 1 - level)) & 1
            l, r = self.left[node], self.right[node]
            if bit:
                r = rec(r, level + 1)
            else:
                l = rec(l, level + 1)
            return self._node(level, l, r)
        self._dirty = True
        return rec(root, 0)

    def get_at_root(self, root, key):
        node = root
        for level in range(self.depth):
            if self.is_leaf[node]:
                break
            bit = (key >> (self.depth - 1 - level)) & 1
            node = self.right[node] if bit else self.left[node]
        return self.leaf_val[node]

    # ---------- accounting ----------
    @property
    def n_nodes(self):
        return len(self.left)

    @property
    def n_leaves(self):
        return int(sum(self.is_leaf))

    def storage_bytes(self):
        """Packed-model bytes: 2 x int32 children per internal node,
        int32 value per leaf, 1 bit leaf-flag per node (rounded)."""
        ni = self.n_nodes - self.n_leaves
        return ni * 8 + self.n_leaves * 4 + (self.n_nodes + 7) // 8


class RadixLattice:
    """16-ary variant: 4 key bits per level, walk = depth/4 gathers.
    trades storage (16 child pointers/node) for latency - the compiler
    picks radix blocks for hot/GPU-resident data, binary elsewhere."""

    def __init__(self, depth_bits):
        if depth_bits % 4 != 0:
            raise ValueError(f"RadixLattice depth must be a multiple of 4 bits (got {depth_bits}); pad keys with zero low bits")
        self.levels = depth_bits // 4
        self.depth = depth_bits
        self.children = []   # tuple of 16 node ids (internal) or None (leaf)
        self.leaf_val = []
        self.is_leaf = []
        self.intern = {}
        self._dirty = True

    def _leaf(self, val):
        k = ("L", int(val))
        nid = self.intern.get(k)
        if nid is None:
            nid = len(self.children)
            self.children.append(None); self.leaf_val.append(int(val)); self.is_leaf.append(True)
            self.intern[k] = nid
        return nid

    def _node(self, level, ch):
        # no all-same shortcut: chained skips misalign the nibble walk
        k = (level, ch)
        nid = self.intern.get(k)
        if nid is None:
            nid = len(self.children)
            self.children.append(ch); self.leaf_val.append(0); self.is_leaf.append(False)
            self.intern[k] = nid
        return nid

    def build(self, keys, values):
        keys = _check_keys(keys, require_sorted=True)
        self._dirty = True
        values = np.asarray(values, dtype=np.int32)
        self.root = self._build(keys, values, 0, len(keys), 0)
        return self

    def _build(self, keys, values, lo, hi, level):
        if hi - lo == 0:
            return self._leaf(-1)
        if hi - lo == (1 << (self.depth - 4 * level)) and (hi - lo <= 4096 or level < 3):
            v0 = values[lo]
            if bool(np.all(values[lo:hi] == v0)):
                return self._leaf(int(v0))
        if level >= self.levels:
            return self._leaf(int(values[lo]))
        shift = self.depth - 4 * (level + 1)
        prefix = int(keys[lo]) & (~((1 << (shift + 4)) - 1))
        bounds = [lo]
        for c in range(1, 16):
            b = prefix | (c << shift)
            bounds.append(lo + int(np.searchsorted(keys[lo:hi], np.uint64(b), side="left")))
        bounds.append(hi)
        ch = tuple(self._build(keys, values, bounds[c], bounds[c + 1], level + 1) for c in range(16))
        return self._node(level, ch)

    def _ensure_frozen(self):
        if self._dirty or not hasattr(self, "ch_a"):
            self.freeze()

    def freeze(self):
        self._dirty = False
        n = len(self.children)
        self.ch_a = np.zeros((n, 16), dtype=np.int32)
        for i, ch in enumerate(self.children):
            self.ch_a[i] = list(ch) if ch is not None else i
        self.val_a = np.array(self.leaf_val, dtype=np.int32)
        self.leaf_a = np.array(self.is_leaf, dtype=bool)
        return self

    def get_one(self, key):
        node = self.root
        for level in range(self.levels):
            if self.is_leaf[node]: break
            shift = self.depth - 4 * (level + 1)
            node = self.children[node][(key >> shift) & 15]
        return self.leaf_val[node]

    def get_batch(self, keys_arr):
        self._ensure_frozen()
        keys_arr = np.atleast_1d(np.asarray(keys_arr, dtype=np.uint64))
        node = np.full(len(keys_arr), self.root, dtype=np.int32)
        for level in range(self.levels):
            alive = ~self.leaf_a[node]
            if not bool(alive.any()): break
            shift = self.depth - 4 * (level + 1)
            nib = ((keys_arr >> np.uint64(shift)) & np.uint64(15)).astype(np.int32)
            child = self.ch_a[node, nib]
            node = np.where(alive, child, node)
        return self.val_a[node]

    @property
    def n_nodes(self): return len(self.children)
    @property
    def n_leaves(self): return int(sum(self.is_leaf))
    def storage_bytes(self):
        ni = self.n_nodes - self.n_leaves
        return ni * 16 * 4 + self.n_leaves * 4 + (self.n_nodes + 7) // 8
