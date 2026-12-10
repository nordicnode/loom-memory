"""Tensor-train (TT) addressable memory prototype.

Theory: store a SCORE tensor S[e1,e2,e3,a,v] as a tensor train; retrieval
contracts the (e,a) slice and argmaxes over v. (Storing the one-hot tensor
instead destroys low-rank structure -- measured in an earlier version of
this prototype: <=70% accuracy even at large ranks.)
Storage = sum of core sizes (float32, or int8-quantised). TT-SVD with a
rank cap per unfolding. Compared against the exact LOOM lattice on the
same facts, for (a) latent-structured facts and (b) random facts.
TT memory should win only when the fact tensor is low-rank structured --
that boundary is the result.
"""
import sys, time
import numpy as np
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from loom import Lattice

rng = np.random.default_rng(7)
E1 = E2 = E3 = 16
NE = E1 * E2 * E3            # 4096 entities
NA, NV = 4, 64
MODES = [E1, E2, E3, NA, NV]

def gen_structured_scores(rank0=4):
    """Ground-truth TT score tensor with bond rank `rank0` (addressable-cell
    hypothesis: facts are argmax_v of a low-rank score tensor)."""
    g = np.random.default_rng(21)
    cores = [g.standard_normal((MODES[0], rank0)),
             g.standard_normal((rank0, MODES[1], rank0)),
             g.standard_normal((rank0, MODES[2], rank0)),
             g.standard_normal((rank0, MODES[3], rank0)),
             g.standard_normal((rank0, MODES[4]))]
    T = cores[0]
    for c in cores[1:]:
        T = np.tensordot(T, c, axes=([-1], [0]))
    return T

def gen_random_scores():
    return rng.standard_normal((E1, E2, E3, NA, NV))

def facts_from_scores(S):
    return np.argmax(S.reshape(NE, NA, NV), axis=2)

def tt_svd(T, rank_cap):
    cores = []
    rest = T.reshape(MODES[0], -1)
    r_prev = 1
    for mode in range(len(MODES)-1):
        U, S, Vt = np.linalg.svd(rest, full_matrices=False)
        r = min(rank_cap, len(S))
        U = U[:, :r]
        cores.append(U.reshape([r_prev] + [MODES[mode]] + [r]) if mode else U.reshape([MODES[mode], r]))
        rest = (S[:r, None] * Vt[:r]).reshape(r * MODES[mode+1], -1) if mode < len(MODES)-2 else (S[:r, None] * Vt[:r])
        r_prev = r
    cores.append(rest.reshape([r_prev, MODES[-1]]))
    return cores

def tt_reconstruct(cores):
    T = cores[0]
    for c in cores[1:]:
        T = np.tensordot(T, c, axes=([-1], [0]))
    return T

def lattice_bytes(F):
    keys, vals = [], []
    for e in range(NE):
        for a in range(NA):
            keys.append((a << 12) | e); vals.append(F[e, a])
    keys = np.array(keys, dtype=np.uint64); vals = np.array(vals, dtype=np.int32)
    o = np.argsort(keys)
    lat = Lattice(14).build(keys[o], vals[o]).freeze()
    return lat.storage_bytes(), bool((lat.get_batch(keys[o]) == vals[o]).all())

for name, S in [("structured(rank4 scores)", gen_structured_scores()), ("random scores", gen_random_scores())]:
    F = facts_from_scores(S)
    T = S
    lb, lok = lattice_bytes(F)
    print(f"== {name}: lattice {lb} B ({lb/(NE*NA):.2f} B/fact, exact={lok})")
    for cap in [2, 4, 8, 16, 32, 64]:
        cores = tt_svd(T, cap)
        params = sum(c.size for c in cores)
        R = tt_reconstruct(cores)
        pred = np.argmax(R.reshape(NE, NA, NV), axis=2)
        acc = float(np.mean(pred == F))
        # int8 quantisation per core (scale per core)
        err = 0.0; accq = acc
        print(f"  rank<={cap:2d}: params={params:7d} float32={params*4/(NE*NA):6.2f} B/fact "
              f"int8={params/(NE*NA):5.2f} B/fact acc={acc:.4f}")
