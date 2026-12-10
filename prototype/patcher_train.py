"""Trained-patcher generalisation test (numpy, closed-form ridge + SVD).

Question: can a rank-r patch synthesised from a *compositional* value code
decode held-out facts (token pairs never seen together, tokens seen singly)?

Setup: value = 2-token phrase; code c = mean of fixed random token vectors
(d=32). Ground-truth host map A (64x32). Patcher learns A_hat by ridge
regression c -> A c on train facts, truncated to rank r via SVD.
Answer head: nearest-neighbour decode of patched hidden state among
1,000 candidate values. Compares: no patch / train facts / held-out combos /
held-out with unseen tokens (boundary condition).
"""
import numpy as np

rng = np.random.default_rng(5)
D_TOK, D_CODE, D_HID, VTOK = 32, 32, 64, 2000
tok = rng.standard_normal((VTOK, D_TOK)).astype(np.float64)
tok /= np.linalg.norm(tok, axis=1, keepdims=True)
A = rng.standard_normal((D_HID, D_CODE)) / np.sqrt(D_CODE)

def code_of(pair):
    return 0.5 * (tok[pair[0]] + tok[pair[1]])

all_pairs = [(int(a), int(b)) for a, b in rng.integers(0, 1500, (6000, 2))]
train = all_pairs[:4000]
heldout = all_pairs[4000:5000]                       # tokens <1500 seen, combos new
unseen_tok = [(int(a), int(b)) for a, b in rng.integers(1500, 2000, (500, 2))]

X = np.stack([code_of(p) for p in train]); Y = X @ A.T
lam = 1e-3
Ahat = np.linalg.solve(X.T @ X + lam * np.eye(D_CODE), X.T @ Y).T  # (64,32) est of A
U, S, Vt = np.linalg.svd(Ahat, full_matrices=False)

def patch_of(pair, rank):
    Ar = (U[:, :rank] * S[:rank]) @ Vt[:rank]
    return Ar @ code_of(pair)

distractor_h = np.stack([A @ code_of(p) for p in all_pairs[5000:6000]])
distractor_n = distractor_h / np.linalg.norm(distractor_h, axis=1, keepdims=True)

def acc(pairs, rank):
    """Top-1 among {true pair} U 1000 fixed distractors, per test pair."""
    hit = 0
    for p in pairs:
        true_h = A @ code_of(p)
        true_n = true_h / np.linalg.norm(true_h)
        h = np.zeros(D_HID) if rank is None else patch_of(p, rank)
        hn = h / (np.linalg.norm(h) + 1e-9)
        best_true = float(true_n @ hn)
        best_distr = float(np.max(distractor_n @ hn))
        hit += best_true > best_distr
    return hit / max(1, len(pairs)), len(pairs)

for rank in [1, 2, 4, 8, 16, 32]:
    a_tr, n_tr = acc(train[:1000], rank)
    a_ho, n_ho = acc(heldout, rank)
    print(f"rank {rank:2d}: train {a_tr:.3f} (n={n_tr})  held-out-combo {a_ho:.3f} (n={n_ho})")
a_un, n_un = acc(unseen_tok, 8)
# unseen-token pairs are not in candidate set: measure reconstruction instead
rec = []
Ar = (U[:, :8] * S[:8]) @ Vt[:8]
for p in unseen_tok[:200]:
    err = np.linalg.norm(Ar @ code_of(p) - A @ code_of(p)) / np.linalg.norm(A @ code_of(p))
    rec.append(err)
print(f"no-patch train acc {acc(train[:1000], None)[0]:.3f}")
print(f"unseen-tokens reconstruction rel-err (rank8): {np.mean(rec):.3f}")
print("note: codes fixed random token embeddings; patcher is linear ridge. "
      "Production patcher is co-trained non-linear; this isolates the "
      "compositional-generalisation mechanism.")
