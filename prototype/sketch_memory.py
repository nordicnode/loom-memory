"""Holographic superposition (sketch) memory prototype.

All facts are summed into one fixed-width sketch:
    S = sum_{(e,a)} E_e (x) A_a (x) V_{v(e,a)}      (elementwise binding)
Codebooks are PRNG-generated (seed = storage), so stored state is S alone.
Query (e,a): score every candidate value v by <S, E_e (x) A_a (x) V_v>,
decode argmax. Theory (Plate 1995; classical Hopfield capacity): crosstalk
noise grows with fact count M; SNR ~ sqrt(D/M) for sketch width D, so
reliable decoding needs D ~ M log V -- a hard capacity wall for exact
large-scale storage. This script measures that wall.
"""
import numpy as np

rng = np.random.default_rng(9)
NE, NA, NV = 1250, 4, 200
M = NE * NA
facts = rng.integers(0, NV, (NE, NA))

for D in [128, 512, 1024, 2048, 4096, 8192, 16384]:
    g = np.random.default_rng(1234)
    Ec = g.standard_normal((NE, D)).astype(np.float32)
    Ac = g.standard_normal((NA, D)).astype(np.float32)
    Vc = g.standard_normal((NV, D)).astype(np.float32)
    S = np.zeros(D, dtype=np.float32)
    for e in range(NE):
        for a in range(NA):
            S += Ec[e] * Ac[a] * Vc[facts[e, a]]
    # queries: sample 400
    qi = rng.integers(0, NE, 400); qa = rng.integers(0, NA, 400)
    ok = 0
    for e, a in zip(qi, qa):
        bound = S * Ec[e] * Ac[a]          # (D,)
        scores = Vc @ bound                # (NV,)
        ok += int(np.argmax(scores)) == int(facts[e, a])
    acc = ok / len(qi)
    bits_per_fact_f32 = D * 32 / M
    bits_per_fact_i8 = D * 8 / M
    print(f"D={D:6d}: acc={acc:.3f}  bits/fact float32={bits_per_fact_f32:6.2f} int8={bits_per_fact_i8:5.2f}  SNR~sqrt(D/M)={np.sqrt(D/M):.2f}")
print("compare: LOOM lattice ~40-80 bits/fact exact (100%) on comparable corpora")
