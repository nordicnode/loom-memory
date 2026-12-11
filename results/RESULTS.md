# LOOM results v2 — Python prototype + C engine + GPU

Raw data: `bench.json` (Python, 100k facts), `c_*.txt` (C CPU, 1M–10M facts),
`gpu_*.txt` (GTX 1660 SUPER, 1M/10M facts). Regenerate:
`python3 prototype/bench.py`, `core/build.sh`, `core/loom_bench`,
`core/gpu_bench` (see README). Machines: Python 3.14/numpy; gcc -O3 -march=native;
GPU compute capability 7.5. All structures verified with 0 errors on every run.

## Accuracy (Python, 100k facts, 2,000 queries)

| System | Accuracy |
|---|---|
| Binary / radix / MPHF, oracle key | 1.000 |
| LOOM end-to-end (link+parse+walk) | 0.984 overall; exact mention 1.000, typo 0.993, alias 0.895 |
| LOOM answered precision (abstains on ambiguous aliases) | **0.999** at 1.5% abstention |
| Embedding RAG (hashed-token 256-d, brute-force cosine) | 0.418 top-1 value (weak-encoder caveat below) |

Alias misses are generated alias-table collisions; the linker now abstains on
them instead of guessing — precision on answered queries is 0.999.

## Storage per fact [Measured]

| Encoding | 100k facts (Python) | 1M structured (C) | 1M random (C) | 4M structured (C) | 10M structured (C) |
|---|---|---|---|---|---|
| Binary lattice | 7.93–9.76 B | 6.02 B | 8.58 B | 5.03 B | **4.60 B** |
| Radix lattice | 5.24–5.94 B | **3.99 B** | **4.99 B** | 10.53 B | **3.32 B** |
| Hash-trie MPHF (uncompressed build) | 26.3 B | 21.24 B | 21.24 B | 21.24 B | 33.58 B |
| Sorted array | 8 B (model) | — | — | — | — |
| Open-addressing hash map (C) | — | 16.78 B | 16.78 B | 16.78 B | 26.84 B |
| f16 embedding + text (Python) | 559.8 B | — | — | — | — |

MPHF bit-packed production storage is **[Modelled]** from RecSplit
(1.56 bits/key + packed values ≈ 2 B/fact); the C/Python builds above are the
honest uncompressed functional versions. The compiler picks per block:
radix wins storage at 1M/10M, binary at 4M — measured crossover, not opinion.

Bit-ordering search (compiler): identity ordering wins at 100k facts
(7.93 B/fact structured); MI-greedy 8.18 B; reversed bits 16.51 B — the
search exists and measures, which is the point.

## CPU latency, C engine (ns/query, sequential independent queries)

| Path | 1M structured | 1M random | 4M structured | 10M structured |
|---|---|---|---|---|
| Binary walk | 101.6 | 108.6 | 202.1 | 221.0 |
| Radix walk | 19.9 | 18.7 | 53.9 | 47.5 |
| MPHF lookup | 21.2 | 22.1 | 41.1 | 46.3 |
| Hash map (baseline) | 16.9 | 16.4 | 21.1 | 19.2 |
| Sorted array search | 145.2 | 142.0 | 206.3 | 245.1 |
| Radix build time (whole corpus) | 0.042 s | 0.050 s | 0.358 s | 0.331 s |
| Binary build time | 0.101 s | 0.133 s | 0.438 s | 1.128 s |

Radix p50 (rdtsc): 6.5–7.6 ns across scales; p99 up to ~105 ns at 4M
(cache-miss tail). Hash map still wins pure CPU point lookup — conceded,
and the compiler assigns cold point-lookup blocks accordingly.

## GPU latency, GTX 1660 SUPER (ns/query, 1M-query batches, best of 10)

| Kernel | 1M facts structured | 10M facts structured |
|---|---|---|
| Binary lattice walk (≤24 gathers) | 8.1 (123M q/s) | 14.2 (70M q/s) |
| Radix lattice walk (≤6 gathers) | 12.8 (78M q/s) | **3.0 (332M q/s)** |
| Sorted-array binary search | **4.9 (203M q/s)** | 10.2 (98M q/s) |
| MPHF lookup | **2.4 (412M q/s)** | 3.1 (319M q/s) |

All kernels: 0 errors vs gold values. Lockstep grid-stride walk confirmed:
GPU binary walk is 12–27× faster than CPU sequential walk; at 10M facts the
cache-resident radix lattice ties MPHF and beats sorted search 3.4×.
Kernels compiled clang→LLVM IR→llc→ptxas (no nvcc); host uses driver API.

## Updates / versioning [Measured]

Persistent update: 21 new nodes at depth 20 (Python). Test suite
(`prototype/test_loom.py`, 23 checks): binary/radix/MPHF equivalence across
seeds, permuted bit-orderings, structured collapse, sparse keyspaces,
61-version root history with tombstone deletions — all pass.

## Consolidation [Analytic Zipf over measured latencies]

Top-K crystallisation coverage: K=100 → 48.5%, K=1000 → 69.9%, K=5000 → 85.0%
of Zipf(s=1) traffic.

## Patcher generalisation [Measured, `prototype/patcher_train.py`]

Linear ridge patcher (rank-r SVD) from compositional 2-token value codes:
held-out token *combinations* decode at 0.998 (rank 16) vs 0.995 train,
0.000 without patch; unseen *tokens* degrade (rel. reconstruction error
0.70 at rank 8) — the boundary condition for co-training. Microbench:
rank-4 patch apply 8.8µs (numpy, d=1024); analytic re-read/patch MAC ratio
192× at T=48, L=32 (flop model, not end-to-end).

## Verbatim tier [Measured]

Prefix→next-token lattice: 1.000 exact continuation (5,000 sentences);
binary lattice 105.6 KB vs 158.3 KB raw; radix larger here — compiler picks.

## Real-world test: Wikidata people [Measured, `prototype/realworld.py`]

7,511 real people, 22,263 facts (birthplace/employer/birth year) from
Wikidata, with duplicate names (361 strings), multi-valued attributes
(285 facts), unicode names, surname-only/initial/typo mentions,
3,000 paraphrased questions. Raw: `results/realworld.json`.

| System | Accuracy | Notes |
|---|---|---|
| LOOM (unicode linker + lattice) | **0.928** | coverage 0.928, answered precision 0.9996, 0.21 ms/query (Python) |
| BM25 over fact sentences | 0.411 | same questions/docs |
| Hashed-embedding cosine | 0.375 | weak-encoder caveat as before |

By mention type (LOOM): exact 1.000, reversed-name 0.996, initial+surname
0.895, lowercase 0.998, typo 0.795, surname-only 0.699 (shared surnames
abstain). Storage 7.37 B/fact at depth 15. (v9: possessive stripping +
token-match subsequence rules; see FRICTION.md + E2E_REPORT.md.)
Multi-hop "country of birthplace": oracle-link 0.984 (places-table coverage
0.984), end-to-end through linker 0.954 on covered persons.

## Temporal/as-of test [Measured, `prototype/temporal_test.py`]

3,000 people, 21,126 employer changes 2000–2026, one persistent lattice
with a root per year (oracle entity link):
as-of accuracy **1.000** vs latest-only store **0.162**;
14.0 new nodes/update (depth 16). Caveat: retaining full append-only
history (296k nodes) can exceed storing 27 independently rebuilt snapshots
(91k nodes) when values collapse heavily — persistence wins on update
latency/incrementality, not always on total retained bytes.

## Persistence [Measured]

`Lattice.save/load` round-trip verified exact, including a post-load
persistent update with the old root intact (`prototype/test_loom.py`,
26 checks, incl. a pure-segment update regression test).


## Abstract-theory prototypes (v4)

Full dossier: `research/abstract-theory.md`.

| Mechanism | Result |
|---|---|
| TT-score addressable memory (rank-4 latent tensor, 16,384 facts) | **100% at rank 4, 0.22 B/fact float32** vs lattice 2.97 B/fact exact |
| TT on random scores | 8.4% max accuracy at rank 64 (25 B/fact) — incompressibility wall |
| Holographic sketch (5,000 facts, D=16,384) | 11.7% decode accuracy — capacity wall; not viable for exact storage |
| Prefix enumeration (Python) | exact on dense ranges; 20.9µs per 64-key range vs 4.9µs for 3 point lookups (Python overhead; GPU batch walk is the parallel form) |

Correctness hardening in v4: found and fixed a **chained-skip walk bug**
present in the Python and C builders (`l==r` shortcut misaligning levels
when chained; triggered by repeating [a,b] patterns, absent in v2 C data —
node counts unchanged there). C engine now verifies the **full corpus**
(not a sample) at 1M/4M/10M: all `errors_full_* = 0`. Python regression
tests added (26+ checks).


## v7 improvements (addressing E2E_REPORT.md)

| Improvement | Measured effect |
|---|---|
| Store format v2 (persons.tsv + persisted CSR linker indexes) | 20k-name CLI query 0.32s → 0.20s wall; 200k-name linker rebuild (2.47 s) eliminated — indexes load from CSR instead of rebuilding trigrams |
| C library (`core/libloom.so` + `loom_fast.FastLattice`) | bit-identical nodes/bytes vs Python; **1M-fact build 7.14 s → 0.13 s (55×)** |
| Document ingest (`loom ingest-text`) | 8/10 lines extracted on sample prose, unmatched lines counted and reported |
| CLI `loom update` | persistent single-fact updates across processes (path-copying) |
| Hybrid embedding linker | **negative result:** +0.13 pts over trigram linker on direct entity linking (typo already 99.3%); not adopted into the CLI path |
| GPU build auto-detect | `core/build.sh` locates ptxas/CUDA_PATH itself; rebuilt cubin re-verified 0 errors |

Remaining store-format friction: linker.json CSR is JSON (verbose);
binary CSR + mmap is the next step for 10M-name stores.

## Hard evaluation v9: IMDb 200k people [Measured, `prototype/hard_eval.py`]

200,000 real people, 289,702 facts (birth/death year, profession),
6,584 duplicate name strings, 3,941 queries incl. unknown-entity,
unknown-attribute and negation subsets (~14% abstain-gold) and
keyboard-adjacent typos. Raw: `results/hard_eval.json`.

| System | Overall acc | Exact-mention | Notes |
|---|---|---|---|
| LOOM | **0.568** | 0.925 | 100% on abstain-gold subsets; p50 15.8 ms in the inline eval solve (abstaining mentions search every window; exact mentions answer in ~2 ms warm) |
| SQLite FTS5 | 0.424 | 0.816 | strong on exact names, no abstention |
| BM25 | 0.355 | 0.619 | typos collapse (0.084) |
| SQLite exact-match | 0.363 | 0.624 | brittle to any mention variation |
| Hashed embeddings | 0.142 | — | degrades at 200k scale |

LOOM by kind (current build): exact 0.925, stated-lower 0.882, and 0.0 on
initial / surname / typo / reversed mentions — above 20k names the store
keeps only the binary exact-name index (round-14 design: no token or
trigram tables, saving ~22 MB at 200k names), so a mention that is not an
exact name abstains instead of guessing. The store is 9.1 MB for the same
facts (SQLite: 59.8 MB). For comparison, the pre-round-14 build with full
token/trigram tables measured overall 0.776 (exact 0.932, reversed 0.932,
typo 0.795, surname 0.193) at 29.8 MB (103 B/fact) — the size/accuracy
trade-off is deliberate and documented in `docs/ARCHITECTURE.md`.
Fuzz suite (`prototype/fuzz_test.py`): malformed
inputs, corrupt/truncated stores, and parallel updates all handled with
JSON errors and no lost writes.

**Sparse-store correctness (v9 critical fix):** pure-segment collapse now
requires a fully-populated segment in all builders (Python/C/radix), so
missing facts return the absent sentinel and surface as `missing-fact`
abstentions — previously a sparse segment could fabricate a neighbour's
value. C full-corpus verification at 1M facts after the fix: 0 errors
(node counts moved by <10).


## v10: caching, total-bytes accounting, provenance, merge

**Query latency (the reload tax, fixed):** in-process `query_text` reloads
the whole store per call unless cached. With the process-local store cache:
20k-person store cold 64 ms → warm **0.11 ms/query**; 200k-person store
cold 0.56 s → warm **0.06 ms/query** for templated questions (lookup-only
path measured locally). Routing-inclusive natural questions on a 50k store
measured externally at **1.45 ms/query** (1000 queries, 1.46 s) — still
~80× the uncached ~115 ms, with routing (not the lattice walk) dominating.
CLI invocations remain ~0.2 s wall (interpreter + index load, once per process).

**Total store bytes vs lattice bytes (honest accounting):**

| Store | Lattice | Names+linker | Total | Total/fact |
|---|---|---|---|---|
| Wikidata demo (22,263 facts, v2 JSON linker) | 0.17 MB | 0.40 MB | 0.57 MB | 25 B |
| IMDb hard (289,702 facts, v2 JSON linker) | 4.2 MB | 37.0 MB | 41.5 MB | 143 B |
| IMDb hard (v3 binary linker, measured fresh build) | 4.2 MB | 25.6 MB | 29.8 MB | 103 B |
| IMDb hard (binary exact index, >20k names; current build) | 4.2 MB | 4.9 MB | 9.1 MB | 31 B |

The lattice-only headline (3.3 B/fact at 10M synthetic facts) excludes
names and linker indexes, which dominate at person scale. `loom stats`
now reports both `lattice_bytes` and `store_bytes_total`.

**Provenance:** every ingest/update/delete/merge appends to
`provenance.jsonl` (ts, op, source, confidence, root_index); queries
return the latest provenance for the fact. **Merge:** one locked pass
adds entities/attributes/facts (rebuild only at bit capacity), verified
end-to-end in `test_cli.py`/`test_mcp.py`. **Router:** stem matching
(employs/company), verification answers (`verified: true/false`),
entity summaries for "tell me about X", negotiation-free abstention on
unknown attributes.


## Caveats

1. Embedding baseline: hashed-token embeddings (no external model here);
   brute-force cosine is that encoder's upper bound. Shows no exactness
   guarantee + storage shape; does not estimate production encoders.
2. Synthetic data for scale tests; structured = entity codes grouped by
   city/employer, random = permuted (hashed-name simulation). The
   Wikidata section above uses real people/names/values.
3. MPHF storage above is the uncompressed functional build; bit-packed
   figures are modelled from RecSplit's published numbers.
4. GPU timings are kernel-only (host transfer excluded), best-of-10,
   1M-query batches on a GTX 1660 SUPER. CPU timings are sequential
   single-query loops.
5. Two C-engine bugs were found and fixed during scale-up (key-field
   overflow >262k entities; intern-table rehash hash mismatch) plus a
   host-side uninitialised device-pointer bug in the GPU harness — all
   documented by the failing-then-passing runs in `c_*.txt` history and
   covered by zero-error verification on every scale since.
