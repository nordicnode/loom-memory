# Architecture

LOOM replaces the exact-fact layer. Chunk-and-embed retrieval loses facts twice:
extraction drops some, and approximate search can miss the rest. LOOM keeps the
fallibility in one place, entity linking, where it can be measured, and makes
everything after the question exact.

```
ingest:  documents ─▶ extract facts ─▶ canonicalise ─▶ compile lattice blocks ─▶ store
query:   question ─▶ link entity + attribute ─▶ walk lattice (≤6 gathers) ─▶ exact value
                                                             └─▶ ambiguous? abstain
```

## How it works

- **Compile, do not chunk.** Facts are canonicalised (entity × attribute ×
  validity) and compiled into minimised decision-lattice DAGs. Repeated
  structure is stored once, so the cost of a block is close to its entropy.
- **Adaptive compiler.** For each corpus block the compiler measures candidate
  encodings — binary lattice, 16-ary radix lattice, perfect hash, sorted array,
  tensor-train score blocks — and picks the cheapest one that meets the latency
  and storage target. The winner changes with scale, and the choice is measured,
  not assumed.
- **Lockstep walks.** Independent queries advance one lattice level per
  synchronised gather. The same code shape runs on CPU batches and GPU grids,
  which is why batch throughput is high.
- **Persistent by default.** An update copies only the changed path. Every old
  version stays queryable, and a temporal ("as of") query is root selection.
- **Fail-safe linking.** A Unicode-normalising linker (exact, then token, then
  trigram) abstains when a name is ambiguous. Wrong guesses are designed out and
  coverage is reported honestly.

## Data files in a store

| File | What it holds |
|---|---|
| lattice `.npz` | the compiled lattice, one per root |
| entity names | the name table the linker reads |
| linker | the token and trigram index over entity names |
| ambiguous list | facts that hold more than one value |
| provenance log | one event per write: ingest, update, delete, merge, coref |
| `aliases.json` | the attribute alias map |

## Numbers

Measured on this repo's benchmarks. Details and caveats are in
[results/RESULTS.md](../results/RESULTS.md).

| | Result |
|---|---|
| Scale verified | 10M facts, 0 errors (full-corpus verification, CPU and GPU) |
| Storage | 3.3 bytes/fact (radix lattice at 10M facts) |
| GPU lookup | radix walk 3.0 ns/query, 332M queries/s (GTX 1660 SUPER, batch) |
| Real-world accuracy | Wikidata people: 92.8% end to end, 99.96% precision on answered questions (BM25 baseline 41%) |
| Temporal queries | as-of snapshots 100%, against 16% for a latest-only store |
| Updates | about one depth in new nodes per changed fact; every old version stays queryable |
| Total store size | about 89 bytes/fact at 290k facts (names and linker included); the lattice alone is 6.9 bytes/fact |

Reverse lookup cost, warm, in process: 0.1 ms at 10 entities, 0.9 ms at 5,000,
2.2 ms at 1,000,000. The attribute column is read once per store version and
kept as a sorted code array, so a repeat lookup is a binary search.

## Honest limits

A plain hash map is still faster for single CPU point lookups; LOOM wins on size,
on batching and on versioning. GPU timings exclude data transfer and the LLM.
The embedding baseline in these tests is a weak hashed-token encoder, not a
production model. LOOM complements semantic and vector search: it replaces the
exact-fact layer, not fuzzy document discovery. A CLI call costs about 0.2 s of
process start whatever the lookup speed, because nanoseconds are the in-process
walk and not a shell. Sparse stores are exact: a missing fact returns a
`missing-fact` abstention, never a neighbour's value. A fact that holds several
values abstains with `how="ambiguous"` and `multi_valued: true`.
Prose `"X is in Y"` is stored as `country` only when Y is a known country name;
any other object goes to `located_in`. Small or very sparse stores carry a
higher per-fact overhead (about 18 to 20 bytes/fact on toy stores against 3.3 at
10M facts), because lattice structure dominates only at scale. Prose extraction
is pattern-based: it reads the forms listed in [PROSE.md](PROSE.md) and reports
every line it could not read.

## Sizes in `loom stats`

`bytes_per_fact` is the lattice alone, the compiled decision DAG. It is the
number behind the 3.3-byte headline. `total_bytes_per_fact` counts every file in
the store: lattice, names, linker, ambiguous list and provenance log, divided by
the fact count. Names and the linker dominate at small scale, so a toy store can
show 6 and 300 at the same time without contradiction.

## Compaction

An update is persistent: it adds a root and keeps the old one readable. Nothing
used to remove a root, so a store that is written to often grew with its
history. `loom compact` fixes that.

It rebuilds the store beside the old one. It reads the newest state, steps back
through the write log to the oldest version it will keep, builds that state as
the new store, replays the writes of each kept version (one root each), then
swaps the new directory in. The alias file, and the provenance events of the
kept roots, are carried over; the older events are dropped with their roots.

Measured on a two-fact store with 200 single updates (201 roots), on this
machine:

| | Before | After |
|---|---|---|
| roots | 201 | 1 |
| bytes in the store | 57,453 | 6,586 |
| lattice bytes | 4,104 | 29 |

The answer stayed the same (`Lyon.population = 299`), and a second run reported
`dropped_roots: 0` with the same size. `--keep-roots N` keeps the last N
versions, so the recent history stays readable: a store with 21 roots compacted
with `--keep-roots 5` keeps five roots and `--root 0..4` answers the last five
states.

The cost is one rebuild of the kept state plus one update per kept root, so
compaction is cheap when each root holds few writes. A store whose kept state
holds no facts cannot be rebuilt: the command refuses with a clean error and
leaves the store as it was.

## Engine choices

- **Python** (`prototype/`) is the reference implementation and the default
  path. It needs numpy only.
- **C** (`core/loom_bench.c`) runs the CPU benchmark to 10M facts.
- **C library** (`core/loomlib.c`, `make lib`) backs `loom_fast.py`, a faster
  build path with the same semantics.
- **GPU** (`core/gpu_*`) walks the same lattice shape on the device; the host
  reads results back per batch.

## Repository map

| Path | What |
|---|---|
| `prototype/` | Python lattice library, linker, CLI (`./loom`), MCP server, web UI, test suites |
| `core/` | C engine, C library bindings, GPU kernels and host code |
| `data/` | bundled Wikidata samples (CC0; see [../data/DATA.md](../data/DATA.md)) |
| `results/` | raw benchmark logs and caveats |
| `docs/` | the reference documents: CLI, prose, architecture, agent use |

## Build targets

```bash
make test          # twelve suites: library, CLI, MCP, web UI, prose, fuzz, oracle
make bench-quick   # smoke benchmark
make c             # C engine, 1M facts
make lib           # C library for the faster Python build path
make gpu           # rebuild the GPU kernel (needs ptxas, clang, llc)
make clean         # remove caches and built binaries
```
