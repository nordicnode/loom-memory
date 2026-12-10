"""Microbench + analytic model for LOOM's 'retrieve patches, not prose'.

Measured (numpy, this machine): cost of constructing/applying a rank-r
activation patch, and cost of simulating attention re-read of T retrieved
tokens through L layers at hidden dim d.
Analytic: flop counts are stated formulas, not measurements.
Requires (design risk, stated in DESIGN.md): patcher + value codes are
co-trained with the host model; a patcher bolted onto a frozen model with
random codes cannot decode arbitrary unseen facts.
"""
import time, zlib
import numpy as np

rng = np.random.default_rng(0)

def timeit(fn, reps):
    fn()
    t0 = time.perf_counter()
    for _ in range(reps): fn()
    return (time.perf_counter() - t0) / reps

def main():
    d, r, L, T = 1024, 4, 32, 48
    x = rng.standard_normal(d).astype(np.float32)
    # patch factors derived deterministically from a value code (hash-seeded)
    def make_patch(vid):
        g = np.random.default_rng(zlib.crc32(f"val{vid}".encode()) & 0xffffffff)
        U = g.standard_normal((d, r)).astype(np.float32)
        V = g.standard_normal((r, d)).astype(np.float32)
        return U, V
    patches = [make_patch(i) for i in range(100)]
    t_make = timeit(lambda: make_patch(7), 2000)
    t_apply = timeit(lambda: patches[3][0] @ (patches[3][1] @ x), 2000)
    # simulated re-read: per layer, attend one query vector over T cached tokens
    K = rng.standard_normal((L, T, d)).astype(np.float32)
    def reread():
        s = 0.0
        for l in range(L):
            s += float((K[l] @ x).sum())  # scores only; analytic flops in output
        return s
    t_reread = timeit(reread, 200)
    out = {
        "hidden_dim": d, "rank": r, "layers": L, "retrieved_tokens": T,
        "patch_construct_seconds": t_make,
        "patch_apply_seconds": t_apply,
        "simulated_attention_reread_seconds": t_reread,
        "analytic_patch_macs": 2 * r * d,
        "analytic_reread_macs_per_generated_token": L * T * d,
        "analytic_ratio_reread_over_patch": (L * T * d) / (2 * r * d),
        "note": "numpy CPU microbench; ratio is the analytic MAC ratio, not a measured end-to-end speedup",
    }
    print(out)

if __name__ == "__main__":
    main()
