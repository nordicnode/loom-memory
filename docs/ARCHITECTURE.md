# Architecture

LOOM compiles facts into minimised decision-lattice DAGs instead of
embedding chunks. This document maps the code as it is today; the
design rationale and measured claims live in `../DESIGN.md` and
`../results/RESULTS.md`.

## Module map (all under `prototype/`, flat pip modules)

| Module | Role |
|---|---|
| `loom.py` | The lattice itself: binary `Lattice`, 16-ary `RadixLattice`, `BucketPerfectHash`. Hash-consed DAG construction (identical subtrees stored once, pure full segments collapsed to leaves), `≤ depth` lockstep walks, persistent path-copying `update`, save/load to `.npz`. |
| `loom_core.py` | Facade only (61 lines): re-exports every name below so existing `loom_core.X` imports keep working. Every function returns a plain JSON-serialisable dict or raises `ValueError`/`FileNotFoundError`; abstention is a normal result. |
| `loom_store.py` | Storage-level infrastructure: writer locking (thread RLock + flock), in-process store cache, manifest/manifest-atomic writes, provenance load/append and latest-per-fact views, linker-file writing, value decoding, batched live-value reads (`_live_codes`, `_people_from_live`). |
| `loom_build.py` | CSV parsing (Wikidata / triples / headerless, ingest hygiene) and compiling people+attrs into a format-v3 store (`_build_store`, `ingest_csv`, `ingest_people`). |
| `loom_prose.py` | The built-in grammar extractor: `TEXT_PATTERNS`, sentence segmentation, entity/value cleaners, `extract_text_facts`, `NEGATION_PHRASES`. |
| `loom_query.py` | Typed exact lookup and natural-question lookup (linker + intent + lattice walk), contextual disambiguation. |
| `loom_write.py` | Persistent update/delete, schema growth (rebuild only at bit capacity), bulk `merge_csv`. |
| `loom_ingest.py` | Prose ingest (fresh build or merge) and gate-validated `ingest_triples` (never overwrites a proven value; conflicts recorded). |
| `loom_admin.py` | `stats` (incl. `by_extractor`), `explain` version history, `list_stores`. |
| `loom_gate.py` | Pure-stdlib candidate gate (see [PARSING.md](PARSING.md)) plus `apply_candidates`, which validates then delegates storage to `loom_core.ingest_triples`. |
| `loom_extract.py` | Extractor registry (`grammar` default, `local` GLiNER2 lazy-loaded, `llm` declared-only) and the GLiNER2 response normalisation. Never imports `gliner2` at module level. |
| `linkutil.py` | Unicode-normalising linker (`Linker2` in memory, `PersistedLinker` over CSR indexes on disk): exact → token/subsequence → trigram fuzzy, abstaining on ambiguity; attribute intent parsing (`parse_attr_for`, case-insensitive over canonical lowercase attributes). |
| `loom_cli.py` | `./loom` front end (JSON in/out, exit 2 on errors). |
| `mcp_server.py` | Dependency-free MCP server over stdio (14 tools mirroring the CLI). stdout is protocol-only. |
| `ui_server.py` | Single-page web UI on stdlib `http.server`, localhost by default, paths confined to `LOOM_UI_ROOT`. |
| `loom_fast.py` | Optional ctypes bindings to the C library (`core/loomlib.c`, built by `make lib`); same lattice semantics, faster Python builds. |
| `bench.py`, `bench_docs.py`, `realworld.py`, `hard_eval.py`, `linker_eval.py` | Evaluations and benchmarks (repo-only, not shipped in the wheel). |
| `export_gliner_onnx.py` | Dev-only GLiNER2→ONNX export script; LOOM never imports torch/onnx at runtime. |

Core dependencies are `numpy` only. `torch`/`gliner2` sit behind the
optional `[extract]` extra and are imported lazily, only when the
`local` extractor actually runs.

## Store format (v3)

A store is a directory:

- `manifest.json` — depth, bit widths, attrs, vocabularies, `n_facts`
  (live-fact count), `roots` (temporal snapshot root ids), format.
  Written atomically (tmp file + fsync + `os.replace`).
- `lattice.npz` — binary lattice arrays (children, leaf values, root).
- `persons.npz` + `linker.npz` — entity names and the persisted CSR
  linker indexes (exact/token/trigram).
- `ambiguous.npy` — keys with multiple proven values (extractor
  conflicts); queries flag those `multi_valued`.
- `provenance.jsonl` — append-only event log (ingest, update, delete,
  merge, ingest-triples, ingest-triples-conflict), each with source,
  confidence, extractor and root index. `explain` and `stats`
  (`by_extractor`) are views over it, built in one pass.
- `.lock` — flock file for cross-process writer serialisation.

Attribute names are canonicalised to lowercase at ingest (case
variants merge). `dob` values are stored offset-encoded
(`year + 100000`, so BC years stay positive and `-1` remains the
absent sentinel) and decoded on read; parsing accepts ISO dates and
negative/large years by full digit run.

Format v1/v2 stores still load: the linker self-heals to the `.npz`
indexes when a v2 manifest points at stale `.tsv`/`.json` files, and
the next append-path merge migrates the manifest to v3.

## Concurrency and caching

- Writers serialise through `_store_lock`: a per-store
  `threading.RLock` (threads; the UI server is threaded) plus an
  `flock` (processes), reentrant for the owning thread. Vocab
  extension happens inside the same locked pass as the mutation.
- Readers use `_cached_entry`: manifest + lattice + linker parsed
  once per store version, invalidated by file signatures
  (mtime/size) and explicitly after every write. This is what makes
  repeated in-process/MCP queries sub-millisecond while CLI
  invocations stay process-startup-bound (~0.2 s).

## Query path

`query` (typed) links by exact normalised name or unique token-set
only — never fuzzy, never surname guesses. `query-text` links by
proper-noun spans first (exact/token), then a window fallback, then
trigram fuzzy (flagged `fuzzy_link` with a warning). Attribute
selection is intent-first (`when/year + born` → `dob`/`birthyear`,
`die` → death attribute, `how many` → population, …) over the
store's canonical attributes, abstaining (`unknown-attribute`) when
the intended attribute is absent or tied rather than substituting
another. The value itself is a deterministic lattice walk; missing
facts abstain as `missing-fact`, never a neighbour's value.

## Ingest paths and the gate

Three ways facts enter a store, with different trust levels:

1. **CSV ingest/merge** — explicit triples/Wikidata rows; trusted by
   construction, hygiene-checked (canonical attrs, empty rows
   skipped and counted, bad `dob` rejected).
2. **Grammar prose ingest** — pattern extraction; lines that assert
   nothing (negated, hedged, questions, pronoun subjects) produce no
   facts. Builds a fresh store via the CLI; the web UI merges into an
   existing library instead of replacing it.
3. **Extractor candidates** (`local`, pipeline/LLM proposals) —
   always through `loom_gate`: quote verbatim in source, entity and
   value verbatim in quote, no negation/hedge/question/pronoun,
   known attribute (against an existing store), confidence ≥
   threshold. Accepted facts never overwrite a different proven
   value; conflicts are recorded and mark the fact `multi_valued`.
   See [PARSING.md](PARSING.md).

## C engine and GPU (optional)

`core/` holds the C CPU benchmark/library and CUDA kernels used for
the headline scale numbers in `../results/RESULTS.md`; they are not
needed for the Python library, CLI, MCP or UI.

## Tests

`make test` runs: `test_loom` (lattice equivalence/versioning),
`test_cli` (end-to-end CLI), `test_mcp` (protocol + tools),
`fuzz_test` (hostile inputs stay JSON errors/abstentions),
`test_oracle` (random mutations vs a dict oracle), `test_ui`
(in-process HTTP incl. merge-on-add), `test_gate` (registry, every
gate rejection reason, conflicts, provenance). `make test-all` adds
temporal, patcher-training and C-library fast-path suites (needs
`make lib`).
