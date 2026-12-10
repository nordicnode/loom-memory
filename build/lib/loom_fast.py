"""ctypes wrapper around core/libloom.so (C lattice builds/queries).

Build the library first:
  gcc -O3 -march=native -fPIC -shared -o core/libloom.so core/loomlib.c
API mirrors prototype.loom.Lattice for build/query/storage accounting.
"""
import ctypes, os
import numpy as np
from loom import _check_keys

_LIB = None

def _lib():
    global _LIB
    if _LIB is not None:
        return _LIB
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "core", "libloom.so")
    if not os.path.exists(path):
        raise RuntimeError(f"{path} not found; build it with:\n"
                           "  gcc -O3 -march=native -fPIC -shared -o core/libloom.so core/loomlib.c")
    lib = ctypes.CDLL(path)
    lib.loom_build_binary.restype = ctypes.c_void_p
    lib.loom_build_binary.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.loom_build_radix.restype = ctypes.c_void_p
    lib.loom_build_radix.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.loom_query_binary.restype = ctypes.c_int32
    lib.loom_query_binary.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.loom_query_radix.restype = ctypes.c_int32
    lib.loom_query_radix.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.loom_query_binary_batch.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
    lib.loom_query_radix_batch.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
    lib.loom_bytes.restype = ctypes.c_longlong
    lib.loom_bytes.argtypes = [ctypes.c_void_p]
    lib.loom_nodes.restype = ctypes.c_int
    lib.loom_nodes.argtypes = [ctypes.c_void_p]
    lib.loom_free.argtypes = [ctypes.c_void_p]
    _LIB = lib
    return lib


class FastLattice:
    """C-backed lattice with the Python Lattice's build/query semantics."""

    def __init__(self, keys, vals, depth, radix=False):
        keys = _check_keys(keys, require_sorted=True)
        vals = np.asarray(vals, dtype=np.int32)
        if len(keys) != len(vals):
            raise ValueError(f"keys/vals length mismatch: {len(keys)} vs {len(vals)}")
        if radix and depth % 4 != 0:
            raise ValueError(f"radix depth must be a multiple of 4 (got {depth})")
        self.keys = np.ascontiguousarray(keys, dtype=np.uint32)
        self.vals = np.ascontiguousarray(vals, dtype=np.int32)
        self.depth = int(depth)
        self.radix = bool(radix)
        self._n = len(keys)
        lib = _lib()
        build = lib.loom_build_radix if radix else lib.loom_build_binary
        self._h = build(self.keys.ctypes.data, self.vals.ctypes.data, self._n, self.depth)
        if not self._h:
            raise RuntimeError("C build failed (NULL handle)")

    def get_one(self, key):
        lib = _lib()
        fn = lib.loom_query_radix if self.radix else lib.loom_query_binary
        return int(fn(self._h, ctypes.c_uint32(int(key)).value))

    def get_batch(self, keys):
        keys = np.ascontiguousarray(np.atleast_1d(keys), dtype=np.uint32)
        out = np.empty(len(keys), dtype=np.int32)
        lib = _lib()
        fn = lib.loom_query_radix_batch if self.radix else lib.loom_query_binary_batch
        fn(self._h, keys.ctypes.data, out.ctypes.data, len(keys))
        return out

    @property
    def n_nodes(self):
        return int(_lib().loom_nodes(self._h))

    def storage_bytes(self):
        return int(_lib().loom_bytes(self._h))

    def bytes_per_fact(self):
        return self.storage_bytes() / max(1, self._n)

    def close(self):
        if self._h:
            _lib().loom_free(self._h); self._h = None

    def __enter__(self): return self
    def __exit__(self, *exc): self.close()
    def __del__(self):
        try: self.close()
        except Exception: pass
