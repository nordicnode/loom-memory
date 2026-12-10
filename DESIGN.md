# LOOM — Lattice-Ordered Optimal Memory

A novel storage/retrieval system for LLM facts: **compile the corpus into an
exact, versioned decision lattice; canonicalise the query to a key; walk the
lattice in lockstep; return a verified value as a weight patch, not prose.**

Status labels used throughout: **[Measured]** = measured by the prototype in
`prototype/` on this machine (100k synthetic facts, Python/numpy CPU);
**[Modelled]** = computed from cited primary-source numbers;
**[Design]** = specified here, not yet built. Nothing below blurs these.

---

## 1. The reframe: exactness is a chain, and similarity breaks two links

Any LLM memory system must do four things:

```
mention in text ──(1) canonicalise──▶ key ──(2) address──▶ slot
              ──(3) decode──▶ value ──(4) inject──▶ model behaviour
```

Traditional RAG replaces (1) and (2) with one fuzzy step — embedding
similarity over chunks — and replaces (4) with "paste the chunk into context
and hope." The survey in `research/state-of-art.md` shows why this cannot be
exact:

- ANN recall is a tunable curve, never a certificate: Faiss search time fits
  $t=t_0N^\alpha$ with $\alpha$ rising 0.29→0.45 as the recall target rises
  (Faiss paper §5.1). HNSW/IVF are approximate by construction.
- Quantisation (PQ/ScaNN) stores codes, not vectors; ranking errors are
  reduced, not eliminated.
- Even perfect recall doesn't restore exactness: "lost in the middle" position
  effects are a second, independent loss channel inside the context window.
- Parametric/fast-weight memory (Hopfield, Titans, DeltaNet) has benchmark
  gains but no bits-per-fact capacity bound and no interference-free
  guarantee; forgetting gates exist precisely because writes overwrite.
- Knowledge editing (ROME/MEMIT) demonstrably degrades under sequential edits
  — gradual then catastrophic forgetting (Gupta et al. 2024).

LOOM's founding decision: **make every link after canonicalisation exact,
deterministic and auditable, and put all fallibility in one visible place —
the canonicaliser — where it can be measured, abstained on, and improved.**

## 2. Principles

1. **Compile, don't chunk.** Ingest extracts facts once, canonicalises them,
   resolves conflicts, and *compiles* them into a data structure. The stored
   object is the compiled structure, not text awaiting re-reading.
2. **Exact addressing after canonicalisation.** A canonical key
   (entity × attribute × validity-interval) maps to exactly one slot by
   construction. Recall is 1.0 conditional on correct canonicalisation
   **[Measured: oracle-key accuracy 1.000 in both regimes]**.
3. **Adaptive encoding per block.** No single exact structure wins
   everywhere (see §7 measured trade-offs). A compiler picks, per block of
   the corpus, the cheapest encoding meeting the latency/storage SLO.
4. **Persistent by default.** Updates are path-copying: $O(\text{depth})$
   new nodes per update, old roots keep answering **[Measured: 21 nodes,
   old root still returns the old value]**. Temporal ("as of") queries are
   root selection, not reconstruction.
5. **Retrieve patches, not prose.** The leaf emits a value code; a small
   co-trained patcher turns it into a low-rank activation patch applied for
   this query only. No retrieved tokens enter the context; nothing is ever
   merged into base weights, so patches cannot cause MEMIT-style sequential
   forgetting (§8).
6. **Verify at the leaf.** Every leaf carries the packed value plus a
   fingerprint of its provenance span. Wrong-key and corrupted-block reads
   are detectable, not silent.
7. **Abstain instead of confabulating.** Low-confidence canonicalisation
   returns "unknown" — a behaviour similarity-top-k cannot express **[Design;
   prototype linker abstains below its fuzzy threshold]**.

## 3. Novelty claims (against the surveyed prior art)

LOOM is a synthesis, but these mechanisms are not present in any surveyed
system (Faiss/HNSW RAG, RETRO/kNN-LM, Titans/DeltaNet, Mem0/Zep/HippoRAG/
GraphRAG/MemGPT, ROME/MEMIT, tensor-network compression):

- **N1 — Adaptive Knowledge Compiler.** The corpus is partitioned into blocks
  (by key prefix). For each block the compiler *measures* the true size of
  each candidate encoding — binary decision lattice (minimised MDD), 16-ary
  radix lattice, minimal-perfect-hash + packed values, sorted array — and
  emits the cheapest one satisfying the block's SLO, recorded in a manifest
  with per-block bytes/fact. Per-block encoding selection by measured cost
  is standard in columnar stores; it has not been used as the LLM fact-store
  compilation model. **[Design; component sizes Measured in §9]**
- **N2 — Lockstep batch lattice walk as a first-class retrieval primitive.**
  Independent queries advance one lattice level per synchronised gather
  step: branchless, uniform control flow, batch-width scaling. **[Measured
  on CPU (C engine, ≤221 ns/query) and GPU (GTX 1660 SUPER: binary walk
  8.1–14.2 ns/query, radix 3.0 ns/query at 10M facts, 332M queries/s)]**
  This shape — not per-query pointer chasing — is the utilisation-friendly
  form for accelerators.
- **N3 — Persistent fact-store with temporal roots.** Path-copying updates
  over a minimised lattice DAG **[Measured]**, layered LSM-style
  (immutable compiled blocks + a small persistent delta lattice, compacted
  by the compiler). Survey gap #2: no LLM memory offers sublinear
  insert/delete *and* exact lookup *and* version history.
- **N4 — Routed, isolated, never-merged weight patches.** Patches are
  activation-scoped per query, keyed by leaf fingerprint, deletable and
  rollback-able by construction. Survey gap #6: LoRA merges per-task
  adapters (no routing, no isolation); MEMIT edits base weights
  (specificity loss, sequential forgetting). LOOM never edits base weights.
  **[Design; patch construction/apply microbench Measured, §9]**
- **N5 — Provenance leaves.** Each leaf = packed value ⊕ hash(source span).
  Answers can cite the exact stored record; ingest can verify extraction
  against the span hash. Survey gap #4: verbatim provenance as a guarantee,
  not a summarised graph node.
- **N6 — One substrate, two tiers.** The same lattice stores
  fact keys (entity×attribute → value) and verbatim prefix keys
  (token prefix → next token) for exact quotation/continuation
  **[Measured: 1.000 exact-continuation accuracy on the demo corpus]**.
- **N7 — Entropy-ordered bit layout.** Key bits are ordered by measured
  information gain over the block's keys/values (greedy ordering + local
  sifting), maximising whole-subtree collapse where the data is structured
  and falling back to MPHF blocks where it is not. BDD variable ordering is
  classically heuristic/NP-hard (Bryant); LOOM treats ordering as a
  compiler optimisation measured per block, with a safe fallback when a
  block's lattice blows up.

Explicit non-claims: LOOM does **not** beat a hash table at single-query
point lookup on CPU **[Measured: dict ≈0.2µs vs single walk ≈2.5µs]**, and
does not beat a sorted array in numpy batch searchsorted **[Measured]**.
Its wins are the ones that matter at LLM scale: exactness conditional on
canonicalisation, storage per fact vs embedding stores, batch/GPU-shaped
walks, updates/versioning, and patch readout. §10 lists what would falsify
the remaining claims.

## 4. Architecture

```
INGEST (compile once, verify, version)
  source documents
    └─▶ extractor LLM ──▶ candidate facts (span, entity, attribute, value, valid interval)
          └─▶ canonicaliser (entity linker: exact ▸ alias ▸ trigram-fuzzy ▸ learned linker)
                └─▶ conflict resolver (temporal validity, contradiction → new version)
                      └─▶ ADAPTIVE KNOWLEDGE COMPILER
                            per block: order bits ─▶ build binary lattice / radix /
                            MPHF+packed / sorted array ─▶ pick cheapest under SLO
                            └─▶ block store + manifest {roots, version graph, bytes/fact}

QUERY
  user prompt
    └─▶ host LLM emits lookup intent (JSON-schema constrained: entity, attribute, as_of)
          └─▶ canonicaliser (same linker; abstains if unsure)
                └─▶ block dispatch (prefix → encoding)
                      ├─ binary lattice walk ─┐
                      ├─ radix walk (5 gathers)├─▶ leaf {value code, fingerprint}
                      ├─ MPHF slot ────────────┤        │
                      └─ sorted array ─────────┘        ▼
                                            fingerprint check ──▶ patcher ──▶ activation patch
                                                                            └─▶ host LLM answers
                                                                            └─▶ provenance span id
  uncanonicalisable residue ──▶ associative fast-weight tier (flagged low-confidence)
  quotation requests ────────▶ verbatim prefix lattice (exact continuation)
```

## 5. Core algorithms

**Build (binary lattice).** Keys are fixed-length bit vectors, most
significant tested bit first. Recursively partition the sorted key range by
the current bit; a segment whose values are all equal collapses to one leaf;
identical subtrees `(level, left, right)` are hash-consed into a DAG.
Result: shared suffix structure stored once. **[Implemented: `prototype/loom.py`]**

**Build (radix).** Same, 4 bits/level, ≤5 gathers per query at depth 20.
**[Implemented]**

**Update (persistent).** Copy the path from root to leaf, hash-consing new
nodes; return a new root. Old roots untouched. **[Implemented; Measured:
21 new nodes for one update at depth 20]**

**Batch walk.** All queries advance level-by-level with vectorised gathers
(`node = where(bit, right[node], left[node])`, radix: `children[node, nibble]`).
**[Implemented; Measured §9]**

**Compiler cost model (per block).** For each candidate encoding measure
bytes and steps; pick `argmin bytes` subject to `walk_steps ≤ SLO_steps`,
else `argmin steps` subject to a byte budget. Blocks are re-compiled on
compaction (LSM-style), so encodings track data temperature.

## 6. Storage & capacity accounting (survey gap #3, answered)

Unlike parametric memory, LOOM states its capacity cost exactly, per block,
in the manifest. Measured at 100k facts (25k entities × 4 attributes):

| Encoding | 100k facts (Python) | 1M facts (C) | 10M facts (C) | Walk steps |
|---|---|---|---|---|
| Binary lattice | 7.93 B (struct) / 9.76 B (random) | 6.02 B / 8.58 B | **4.60 B** | ≤24 |
| Radix lattice (16-ary) | 5.24 B / 5.94 B | **3.99 B / 4.99 B** | **3.32 B** | ≤6 |
| Hash-trie MPHF (uncompressed build) | 26.3 B | 21.24 B | 33.58 B | 1 slot read |
| MPHF bit-packed **[Modelled]** | ~2 B/fact¹ | ~2 B/fact¹ | ~2 B/fact¹ | 1 slot read |
| Hash map / dict | 52.4 B (CPython dict) | 16.78 B (C open-addressing) | 26.84 B | 1 hash |
| Embedding store f16×256 + text | 559.8 B/fact | — | — | ANN search |

(At 4M facts binary wins storage at 5.03 B/fact vs radix 10.53 B — a measured
crossover. The compiler's per-block choice is the point, not a single winner.)

¹ RecSplit builds MPHFs at 1.56 bits/key (within 8.3% of the 1.44-bit lower
bound); packed values here average ~13 bits (city 9, employer 11, salary 17,
birthdate 15). Modelled, not built in the prototype.

Structured keys compress because the compiler's bit ordering lets whole
city/employer subtrees collapse to leaves. Random keys get almost no such
collapse — exactly why the compiler falls back to MPHF blocks there. Worst
case BDD blow-up is real (Bryant: some functions are exponential in the
number of variables); N1's per-block fallback is the mitigation, and the
manifest makes blow-up visible at compile time rather than at query time.

## 7. Latency: honest numbers, and where the walk wins

**[Measured, CPU/numpy, 100k facts]**

| Path | Latency |
|---|---|
| Python prototype: single binary walk / batch radix | 2.5 µs/query / 0.08 ms per 1000 |
| C engine CPU, 1M facts: binary / radix / MPHF / hashmap / sorted | 102 / 20 / 21 / 17 / 145 ns per query |
| C engine CPU, 10M facts: binary / radix / MPHF / hashmap / sorted | 221 / 48 / 46 / 19 / 245 ns per query |
| GPU (1660 SUPER), 1M facts: binary / radix / sorted / MPHF | 8.1 / 12.8 / 4.9 / 2.4 ns per query |
| GPU, 10M facts: binary / radix / sorted / MPHF | 14.2 / **3.0** / 10.2 / 3.1 ns per query |
| Brute-force cosine (256-d, Python) | 25.9 ms / 1000 queries |
| LOOM end-to-end incl. Python canonicaliser | 2.05 ms/query (canonicaliser-bound) |

All C/GPU runs: 0 errors vs gold on 200k–1M queries. Full tables in
`results/RESULTS.md`; raw logs in `results/c_*.txt`, `results/gpu_*.txt`.

Readings:
- The prototype's end-to-end bottleneck is the Python linker, not the walk.
  In production the canonicaliser is the host LLM's lookup-intent head +
  a learned linker running batched on GPU; the walk then costs ≤5 gathers.
- On CPU point queries, hash tables win — LOOM does not contest that niche.
  Blocks served hot/batched get radix encoding; blocks served cold get
  MPHF (one slot read, RecSplit-class ~65–96 ns lookup **[Modelled from
  cited tables]**).
- The GPU lockstep walk is now **[Measured]**: grid-stride kernels compiled
  clang→llc→ptxas (no nvcc), launched via the driver API. At 10M facts the
  radix walk (332M queries/s) ties MPHF and beats GPU sorted search 3.4×;
  at 1M facts sorted search and MPHF lead — again a per-block compiler
  choice, now with GPU numbers for every candidate encoding.
- Consolidation **[Measured as analytic Zipf model]**: crystallising the
  top-100 entities covers 48.5% of Zipf(s=1) traffic; top-5000 covers 85.0%.
  Weighted latency falls from 2.5µs → 0.6µs at K=5000 in the prototype's
  proxy (dict-as-crystallised-cache). Real crystallisation = trained
  patches (§8), Phase 2.

## 8. Readout: patches, not prose

Leaf value codes feed a small patcher (hypernetwork) producing a rank-r
update $\Delta W = UV^\top$ applied to one layer's activations for this
query's tokens, then discarded.

- **Cost [Measured microbench + analytic]:** patch apply ≈ 8.8µs in the
  numpy simulation (rank 4, d=1024); analytic MACs = $2rd$ = 8,192 vs
  re-reading T=48 tokens through L=32 layers ≈ $LTd$ ≈ 1.57M MACs/token
  generated — a 192× analytic ratio. Labelled honestly: the ratio is a flop
  model, not an end-to-end measured speedup (`prototype/patch_demo.py`).
- **Generalisation [Measured, `prototype/patcher_train.py`]:** a linear
  ridge patcher (rank-16 SVD truncation) trained on 4,000 compositional
  value codes decodes held-out token *combinations* at 0.998 top-1
  (train 0.995, no-patch 0.000). Unseen *tokens* degrade reconstruction
  (rel. error 0.70) — patcher coverage of the token inventory is a stated
  requirement, exactly the kind of boundary a co-training phase must map.
- **Isolation:** patches are never merged into base weights and are keyed
  by leaf fingerprint. Editing fact A cannot change fact B's patch; delete
  = drop the patch/version. This is the structural answer to ROME/MEMIT's
  measured sequential forgetting.
- **Co-training requirement [Design risk, stated plainly]:** value codes
  and the patcher must be trained jointly with the host model. A patcher
  bolted onto a frozen model with arbitrary codes cannot decode unseen
  facts. Phase 2 exists to prove or kill this.
- **Fallback:** if patching is disabled, the leaf value is rendered as a
  short canonical sentence into context — still exact, still one line,
  still provenance-tagged. Patching is an optimisation on top of exactness,
  not a load-bearing assumption for it.

## 9. Prototype results (this repo)

Full tables: `results/RESULTS.md`, raw data `results/bench.json`.
Reproduce: `python3 prototype/bench.py` (≈1 min),
`python3 prototype/verbatim_demo.py`, `python3 prototype/patch_demo.py`.

Headlines:
- Oracle-key exactness 1.000 in both regimes (binary + radix + sorted).
- End-to-end (link + parse + walk) accuracy 0.984 overall (exact-mention
  1.000, typo-mention 0.9933, alias-mention 0.8947), with the linker now
  **abstaining on ambiguous aliases: answered precision 0.999 at 1.5%
  abstention**. Canonicalisation error is the single measurable error term,
  as designed — and it fails safe.
- Compiler bit-ordering search **[Measured]**: identity ordering wins here
  (7.93 B/fact); MI-greedy 8.18 B; reversed bits 16.51 B. The search is the
  mechanism; the winner is data-dependent.
- C engine **[Measured]**: 1M–10M facts, builds in 0.04–1.1 s, 3.3–10.5
  B/fact depending on encoding/scale, zero verification errors at every
  scale (two scale-up bugs found/fixed en route — see RESULTS.md).
- Embedding baseline (hashed-token 256-d, brute-force exact cosine):
  top-1 value accuracy 0.418 at 559.8 B/fact and 25.9 ms/1000q. **Caveat:**
  hashed tokens are a weak stand-in encoder with no external model here;
  this row shows similarity retrieval has no exactness guarantee and a
  70–100× storage premium — it does not claim LOOM beats a production
  encoder's accuracy. See RESULTS.md.
- Verbatim tier: 1.000 exact continuation; binary lattice 105.6 KB vs
  158.3 KB raw text on the demo corpus (radix is larger here — the compiler
  would pick binary; another N1 data point).
- Versioning: 1 update = 21 new nodes; old/new roots both correct.

## 10. Failure modes & falsifiers

| Risk | Mitigation / falsifier |
|---|---|
| Canonicaliser is wrong/ambiguous | Abstain path; alias-collision handling; measured error term isolated (§9). Falsifier: with a learned linker at 10⁷ entities, linking accuracy caps end-to-end exactness below RAG — then LOOM's exact tier only covers linkable facts, and the residue tier carries the rest. |
| Extractor drops facts at ingest (HippoRAG F.3 failure mode) | Verbatim tier cross-check: every compiled fact's span hash must match source; uncovered spans stay in the verbatim lattice and are queryable. Coverage % is a manifest metric. |
| Lattice blow-up on adversarial/correlated blocks | Compiler fallback to MPHF/sorted per block; blow-up visible at compile time. |
| Patcher needs co-training; may not generalise to unseen facts | Phase 2 gate. Fallback: sentence-render readout (exact, slower). Falsifier: patched readout underperforms rendered readout on held-out facts after co-training. |
| GPU lockstep walk doesn't beat searchsorted kernels | Measured: at 1M facts GPU sorted search (4.9 ns/q) beats lattice walks; at 10M radix (3.0 ns/q) beats sorted (10.2 ns/q) 3.4×. Compiler chooses per block/scale — the claim survives as adaptivity, not universal lattice superiority. |
| Updates outpace compaction | Delta lattice absorbs writes; compaction is background. Bound: read amplification = blocks touched; manifest-tracked. |

## 10b. Abstract-theory extensions (v4, see `research/abstract-theory.md`)

- **Tensor-train score blocks (compiler candidate #5) [Measured]:** on a
  latent rank-4 score tensor, TT storage recovers 100% of facts at
  0.22 B/fact vs lattice 2.97 B/fact; on random facts it collapses (8% at
  25 B/fact). Commission TT blocks only where a measured rank sweep beats
  the lattice — the compiler decides per block.
- **Holographic sketch tier [Measured, negative]:** superposition decode
  hits a capacity wall (11.7% at D=16384, 5k facts); retained only as a
  possible fuzzy residue tier, never exact storage.
- **QRAM classical shadow:** LOOM's lockstep walk is the classical
  bucket-brigade traversal; quantum superposition addressing remains
  speculative hardware (error-correction overhead per Arunachalam et al.).
- **Sheaf conflict detection [Design]:** multi-source fact cycles as
  cohomology obstructions — compiler diagnostic roadmap item.
- **Prefix enumeration** over lattice subtrees implemented in the Python
  prototype (correctness verified; C/GPU batch walk already covers the
  parallel form).

## 11. Roadmap

- **Phase 0 (done):** Python prototype — binary/radix lattices, persistent
  updates, linker, baselines, verbatim + patch demos, compiler ordering search.
- **Phase 1 (done):** C engine (1M–10M facts, builds ≤1.1 s, zero-error
  verification) + GPU lockstep-walk kernels on GTX 1660 SUPER (radix
  332M q/s at 10M facts; MPHF 412M q/s at 1M). Kernels: clang→llc→ptxas.
- **Phase 2:** Co-trained patcher with a small open LM; held-out-fact test.
- **Phase 3 (partially done):** compiled a real Wikidata corpus (7,511 people,
  22,263 facts) and measured end-to-end: LOOM 0.905 accuracy / 0.9996 answered
  precision vs BM25 0.411 / hashed-embedding 0.375 on identical paraphrased
  questions; multi-hop country-of-birth 0.954 end-to-end; temporal as-of
  snapshots 1.000 vs 0.162 latest-only. Remaining: learned linker (current
  linker is unicode-normalised exact/token/trigram with abstention) and
  extractor-driven ingest from raw prose at scale.
- **Phase 4:** 10⁸-fact scale test with the §12 evaluation suite; deletion
  audit (crypto-shredding blocks + root expiry) and temporal-query audit.
- **Phase 5 (theory, v4):** TT-score compiler candidate on latent-structured
  real corpora; sheaf obstruction detector; contraction-order planner for
  multi-hop. Gates and falsifiers in `research/abstract-theory.md` §10.

## 12. Evaluation LOOM proposes (survey gap #8)

One harness, reported together, at stated scale: exact-fact recall
(oracle-key and end-to-end separated), paraphrase recall, abstention
precision, update latency (p50/p99) and nodes/update, deletion correctness
(leaf + all version roots), temporal accuracy, bytes/fact per block,
batch throughput at 1/100/10⁴ concurrency, and coverage (facts compiled /
facts present in source). No surveyed benchmark reports this jointly; LOOM
should be judged on it, and the prototype's `bench.py` is its seed.

## 13. One-paragraph summary for a sceptic

LOOM claims only what is measured: exact addressing after canonicalisation,
3.3–9.8 bytes/fact compiled storage (encoding-dependent, compiler-chosen),
$O(\text{depth})$-node persistent updates, ≤6-gather radix walks on CPU and
GPU (3.0 ns/query at 10M facts on a consumer GPU), an isolated error term at
the linker that fails safe (0.999 answered precision), and a patcher that
generalises compositionally in a linear toy (0.998 held-out). Beyond that —
co-trained patches in a real host model, bit-packed MPHF storage, 10⁸-fact
scale — everything is labelled Design with a phase gate and a falsifier. That labelling discipline is part
of the design: a memory system that can lie about what it stored is the
problem; LOOM is built so that it cannot.
