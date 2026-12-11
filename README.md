# LOOM

**Exact, compiled memory for LLMs.** Instead of embedding text chunks and hoping similarity finds the right one, LOOM *compiles* facts into a decision lattice at ingest time. A question is canonicalised to a key, walked deterministically to the stored value, and returned exactly — or LOOM abstains rather than guessing.

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![C engine](https://img.shields.io/badge/C%20engine-1M%E2%80%9310M%20facts-555555)
![GPU](https://img.shields.io/badge/GPU-lockstep%20walk-76B900?logo=nvidia&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-server%20included-purple)
![License](https://img.shields.io/badge/License-MIT-green)

---

## Why

Chunk-and-embed retrieval loses facts twice: extraction/chunking drops some, and approximate nearest-neighbour search can miss the rest — then the model must re-read whatever survives. Parametric memory (fast weights, edited weights) has no exactness guarantee and forgets under sequential edits.

LOOM takes the opposite route: **make everything after understanding the question exact, deterministic, and auditable**, and concentrate all fallibility in one place — entity linking — where it can be measured and where the system can say “I don’t know”.

```
ingest:  documents ─▶ extract facts ─▶ canonicalise ─▶ compile lattice blocks ─▶ store
query:   question ─▶ link entity + attribute ─▶ walk lattice (≤6 gathers) ─▶ exact value
                                                              └─▶ ambiguous? abstain
```

## Quickstart

```bash
./loom demo                              # ingest bundled Wikidata sample + answer 3 questions (JSON)
./loom query-text --store /tmp/opencode/loom_demo_store \
  --question "When was A. Charles Muller born?"
# {"answered": true, "how": "exact", "entity": "A. Charles Muller", "attribute": "dob", "value": "1953", ...}

make test                                # correctness suites (library + CLI + MCP)
```

Bring your own facts — a CSV of triples, or simple prose:

```bash
./loom ingest --csv myfacts.csv --store ./mystore            # entity,attribute,value
./loom ingest-text --text notes.txt --store ./docstore       # "X was born in Y." style lines
./loom query --store ./mystore --entity "Ada Lovelace" --attr employer
./loom update --store ./mystore --entity "Lyon" --attr population --value 535000
./loom delete --store ./mystore --entity "Lyon" --attr population     # tombstone; --root N on query reads old versions
./loom add-entity --store ./mystore --name "New Person"               # schema grows incrementally (rebuild only at capacity)
./loom add-attribute --store ./mystore --attribute dob
```

Prose beyond the built-in patterns uses the optional local extractor
(GLiNER2, CPU): `pip install "loom-memory[extract]"`, then
`./loom ingest-text --text notes.txt --store ./docstore --extractor local`.
Every candidate from any extractor passes the gate in
[`docs/PARSING.md`](docs/PARSING.md) — its quote must be literal source
text — and a contradicting proven value is never overwritten, just
flagged `multi_valued`. Pipeline users can also feed their own
candidates: `./loom ingest-triples --text notes.txt --candidates
candidates.json --store ./docstore`.

Dependencies: Python 3.10+ with numpy. The C engine and GPU kernels are optional extras (see below).

## Web UI

```bash
./loom ui            # http://127.0.0.1:8765 — ask questions, paste/upload documents, manage facts
```

The single-page UI (no dependencies, stdlib server) is deliberately minimal:
one library path, one question box, one “add facts” box (paste prose or CSV —
headered or headerless triples — or upload a file; prose extraction is
pattern-based and reports unmatched lines). “Add facts” **merges** into the
existing library rather than replacing it. Answers show the exact value or an
honest abstention. Fact management (update/delete/temporal roots) lives in
the CLI and MCP tools.
Paths are confined to `LOOM_UI_ROOT` (default: repo + system temp dir);
it binds localhost only.

## Use it from your LLM client (MCP)

LOOM ships a dependency-free [MCP](https://modelcontextprotocol.io) server over stdio, so any MCP-capable client (Claude Desktop, OpenCode, …) gets typed tools mirroring the CLI: `loom_ingest_csv`, `loom_ingest_text`, `loom_ingest_triples` (gate-validated candidates), `loom_query`, `loom_query_text`, `loom_update`, `loom_delete`, `loom_explain`, `loom_extractors`, `loom_merge`, `loom_add_entity`, `loom_add_attribute`, `loom_stats`, `loom_list_stores`.

```bash
./loom mcp    # stdio server; stdout is protocol-only, logs go to stderr
```

Generic client config:

```json
{"mcpServers": {"loom": {"command": "python3",
  "args": ["/abs/path/to/loom/prototype/mcp_server.py"],
  "env": {"LOOM_MCP_ROOT": "/abs/path/to/loom"}}}}
```

This repo’s `opencode.json` registers LOOM for OpenCode/OpenChamber (`opencode mcp add loom -- python3 …/mcp_server.py`, then `opencode mcp list`). Set `LOOM_MCP_ROOT` (path-sep separated list) to confine the server’s file access to trusted trees.

## Python API

```python
import sys; sys.path.insert(0, "prototype")
import numpy as np
from loom import Lattice                    # exact binary/radix decision lattices
from loom_fast import FastLattice           # same semantics, C-backed (make lib; 55× faster builds)

lat = Lattice(20).build(keys, vals)         # keys sorted+unique (validated)
lat.get_batch(keys)                         # auto-freezes
root2 = lat.update(lat.root, key, new_val)  # persistent: old root still valid
lat.save("store.npz"); lat2 = Lattice.load("store.npz")
```

## Headline numbers

Measured on this repo’s benchmarks (details + caveats in [`results/RESULTS.md`](results/RESULTS.md)):

| | Result |
|---|---|
| Scale verified | 10M facts, **0 errors** (full-corpus verification, CPU + GPU) |
| Storage | **3.3 bytes/fact** (radix lattice at 10M, compiler-chosen per block) |
| GPU lookup | radix walk **3.0 ns/query — 332M queries/s** (GTX 1660 SUPER, batch) |
| Real-world accuracy | Wikidata people: **92.8%** end-to-end, **99.96%** precision on answered questions (BM25 baseline: 41%) |
| Temporal queries | as-of snapshots **100%** vs 16% for a latest-only store |
| Updates | ~depth new nodes per changed fact; every old version stays queryable |
| Total store size (incl. names + linker) | 103 B/fact at 290k facts (200k people, binary linker, measured fresh build); lattice alone is 6.9 B/fact — `loom stats` reports both |

Honest limits: a plain hash map is still faster for single CPU point lookups (LOOM wins on size, batching, and versioning); GPU timings exclude data transfer and the LLM; the embedding baseline in our tests is a weak hashed-token encoder, not a production model. LOOM complements semantic/vector search — it replaces the *exact-fact* layer, it doesn’t do fuzzy document discovery. CLI invocations cost ~0.2 s of process startup regardless of lookup speed (nanoseconds are the in-process lattice walk, not shells). Sparse stores are exact: missing facts return `missing-fact` abstentions, never a neighbour’s value. Small or very sparse stores carry higher per-fact overhead (~18–20 B/fact on toy stores vs 3.3 B/fact at 10M facts) — lattice structure dominates until scale.

## How it works

- **Compile, don’t chunk.** Facts are canonicalised (entity × attribute × validity) and compiled into minimised decision-lattice DAGs. Repeated structure is stored once.
- **Adaptive compiler.** Per corpus block it measures candidate encodings — binary lattice, 16-ary radix lattice, perfect hash, sorted array, tensor-train score blocks — and picks the cheapest that meets the latency/storage target. The winner changes with scale; that’s measured, not assumed.
- **Lockstep walks.** Independent queries advance one lattice level per synchronised gather — the same code shape on CPU batches and GPU grids, which is why batch throughput is extreme.
- **Persistent by default.** Updates copy only the changed path; temporal (“as of”) queries are root selection.
- **Fail-safe linking.** Unicode-normalising linker (exact → token → trigram fuzzy) with abstention on ambiguity. Wrong guesses are designed out; coverage is reported honestly.

## Repository map

| Path | What |
|---|---|
| `prototype/` | Python lattice/MPHF library, linker, prose/gate/extractors, CLI (`./loom`), MCP server, evaluations |
| `core/` | C engine (CPU benchmarks to 10M facts), C library bindings, GPU kernels + host |
| `data/` | Real Wikidata samples used for evaluation (CC0; provenance in `data/DATA.md`) |
| `docs/` | [`CLI.md`](docs/CLI.md) command reference · [`ARCHITECTURE.md`](docs/ARCHITECTURE.md) module/store/concurrency map · [`PARSING.md`](docs/PARSING.md) prose→facts pipeline and gate |
| `results/` | Raw benchmark logs + [`RESULTS.md`](results/RESULTS.md) |
| `DESIGN.md` | Full system design: principles, novelty claims, roadmap, falsifiers |
| `research/` | Primary-source survey + abstract-theory dossier (tensor networks, QRAM, MDL, sheaves…) |
| `E2E_REPORT.md` / `FRICTION.md` | End-to-end usage session and agent-usability log |

## Reproduce

```bash
make test          # library + CLI + MCP suites
make bench-quick   # smoke benchmark
make c             # C engine, 1M facts
make gpu           # rebuild GPU cubin (auto-locates ptxas; clang + llc needed)
make lib           # C library for loom_fast (55× faster Python builds)
```

## Licence

Code: MIT (see `LICENSE`). Bundled Wikidata samples: CC0 1.0 (`data/DATA.md`).
