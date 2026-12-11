# LOOM handoff — 2026-12-10 (round-16 integration merge)

State: this branch merged `origin/main` (`7e648f5`, rounds 14–15) with the
parallel round-16 work (three commits on `89a34d0`) and ported its unique
fixes onto the upstream tree. Everything below is committed on this branch
or in the merge result; `make test` is green (521 checks, 12 suites).

## Integration decisions

- Upstream structure wins where the two sides diverged: `extractors.py`
  (registry + new `LocalExtractor`), `gate.py` + `loom_gate.py` (per-candidate
  `gate.check`, file-based `ingest_triples`), `loom_text.py` (prose ingest
  with coref/hedge accounting), `loom_schema.py`, `loom_countries.py`,
  `fastidx.py`. The parallel `loom_extract.py`/`loom_ingest.py` were deleted.
- Our template-corpus `bench_docs.py` was dropped for upstream's labelled
  corpus bench (`benchmark/docs_corpus.jsonl`); grammar measurements there
  are in `docs/PARSING.md` history. Upstream bench remains perfect:
  recall 1.0 / precision 1.0 / 0 false facts.
- Ported fixes: case-insensitive attr intent predicates (`linkutil`),
  `_parse_year` full-digit parsing (`loom_store`), `dob` update returns the
  year, `n_facts` decrement on delete, single-lock vocab extension,
  thread-safe store/cache locks, batched `_live_codes` in rebuilds,
  UI merge-on-add (+ body cap, path escaping, CSV heuristic), abbreviation-
  aware sentence splitting (`loom_prose._split_sentences`, used by
  `loom_text` and the local extractor), four grammar patterns
  (birthplace-of / Born-in / joined / employs), `IndexLinker.norm` caching.
- MCP: added `loom_ingest_triples` and `loom_extractors` to upstream's
  18 tools (20 total); `loom_ingest_text` gained `min_confidence`.
- `pyproject` module list corrected to the 20 shipped modules (upstream's
  list was stale, missing its own new modules).

## Local extractor

GLiNER2 (`fastino/gliner2.5-small-v1`) implemented in
`extractors.LocalExtractor`: installed iff `gliner2` importable, candidates
gate-checked in `loom_text._ingest_text_local` (`_gate_write`/`_gate_build`,
conflicts recorded, never overwritten). Stub-model tests in `test_gate`
cover normalization without gliner2; real-model smoke verified in a
throwaway venv (`/tmp/opencode/gliner-venv`, not needed by the repo).
Raw local proposals are weak on the labelled corpus (bench-docs local:
recall 0.24) — the gate is what makes storage safe; grammar remains the
accurate default.

## Hard-eval honesty note

Merged-tree rerun: LOOM **0.568** overall, exact-mention 0.925, store
9.1 MB (31 B/fact). Above 20k names the store uses the round-14 binary
exact-name index by design — no token/trigram tables, so surname / initial /
typo / reversed mentions abstain. The pre-round-14 build (full tables)
measured 0.776 at 29.8 MB. Both numbers are in `results/RESULTS.md`; do not
quote 0.776 for current builds.

## Verified

- `make test` exit 0 on the merged tree (system python, no gliner2).
- `test_gate` under the gliner2 venv: registry G1/G2 checks are conditional
  on gliner2 presence; stub tests pass either way.
- Wheel ships all 20 modules; installed `loom demo`/`extractors` verified.
- Realworld numbers unchanged by this round (rerun bit-identical earlier).

## Next pieces

- The `llm` tier is still declared-only by design (proposer behind the
  same gate, recorded fixtures so CI needs no key).
- Web UI has no visual check in CI; covered by HTTP tests.
- If exact-only linking at 200k ever feels too strict, the lever is a
  token index built at load time from `names.idx` (memory, not disk) —
  upstream chose size; see `docs/ARCHITECTURE.md` cold-query section.
