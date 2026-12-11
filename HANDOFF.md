# LOOM handoff — 2026-12-10 (round 16 review pass)

Working tree state: `main` at `89a34d0` plus **uncommitted** work —
the round-15 gate/extractor layer (untracked files below, as found)
and this round's fixes (tracked modifications). Nothing is committed;
commit only when asked, one topic per commit.

## What was wrong and is now fixed

- **Hard-eval regression (the big one).** Uncommitted
  `results/hard_eval.json` showed LOOM accuracy collapsed
  0.776 → 0.130 (exact-mention 0.0). Cause: attribute
  canonicalisation (`birthYear`→`birthyear`, HEAD commit) broke
  CamelCase-token intent predicates in `linkutil.parse_attr_for`, so
  born/died questions abstained as unknown-attribute. Predicates now
  match case-insensitively by substring; the eval's gold-attr
  comparisons are case-insensitive too. Rerun (fresh store):
  **0.7757**, by-kind identical to the original to 4 dp.
- **Gate bypass.** `_gate_candidates` dropped the known-attribute
  check for a whole batch when its first known-attribute candidate
  had a bad quote. Rewritten: per-candidate judging; no-text legacy
  mode rejects quote-carrying candidates as unverifiable.
  `loom_gate.apply_candidates` now passes quotes/text through and
  reports stored counts from the storage result (conflicts = 0).
- **Data-loss/crash bugs.** `ingest_text_content` raised `NameError`
  on unmatched text; UI "Add facts" replaced the library instead of
  merging (now merges in both text and CSV endpoints, CLI
  `ingest-text` still builds fresh); headerless triple CSVs (the UI
  placeholder format) were rejected (now accepted in ingest + merge,
  case-variant headers too); deletes never decremented `n_facts`.
- **Year handling.** `_parse_year` used `s[:4]`: `-0044-03-15…` → -4,
  `10000-01-01` → 1000. Now parses the full digit run. `dob` updates
  returned the offset code (`101816`); now return the year, and vocab
  extension happens inside the mutation lock (one locked pass).
- **Concurrency/perf.** `_store_lock` is now thread-safe (per-store
  RLock + flock; the old counter let a second UI thread "reenter" a
  lock it never owned); store cache is locked. `store_stats`
  provenance scans are one pass (`_provenance_by_fact`) instead of
  per-fact rescans.
- **CLI/MCP wiring.** `bench-docs --extractor` exists and works
  (docs promised it; the parser rejected it). MCP gained
  `loom_ingest_triples`, `loom_explain`, `loom_extractors` and an
  `extractor` option on `loom_ingest_text` (14 tools, MCP test
  updated).
- **Grammar round.** Sentence-aware segmentation (abbreviation/
  initial guards), new phrasings, birth year from "born in Y in
  YYYY" kept as its own `dob` fact, negated/hedged/question/pronoun
  lines produce no facts even on the direct ingest path, case-aware
  hedging (surname "May" ≠ hedge, in both core and gate).
  `bench-docs` full: coverage 0.457→**1.0**, recall 0.395→**0.9974**,
  precision 0.987→**0.9974**, false facts 2 (both `Dr. Dre`
  honorific-stripped — intentional, left alone). Quick: 1.0/1.0.
- **Structure/docs.** Prose extraction moved to `loom_prose.py`
  (`loom_core` re-exports; no caller changed). New `docs/CLI.md`,
  `docs/ARCHITECTURE.md`; `docs/PARSING.md` numbers regenerated;
  README MCP/UI/store-size figures corrected (measured v3 store:
  29.8 MB / 103 B/fact at 290k facts, replacing the ~26 MB estimate);
  `results/RESULTS.md` hard-eval section updated to the rerun.

## Verified

- `make test` green (library, CLI, MCP, fuzz, oracle, UI, gate);
  regression tests added per fix in `test_loom`, `test_cli`,
  `test_gate`, `test_mcp`, `test_ui`.
- `temporal_test.py` (as-of 1.0), `test_fast.py` (C library == Python,
  faster builds), `patcher_train.py` — all pass.
- `hard_eval.py` full rerun from a deleted store: LOOM 0.7757,
  store 29,778,904 bytes. `results/hard_eval.json` regenerated.
- Wheel builds and installs (`pip wheel` + install to a temp target):
  all 10 flat modules incl. `loom_prose`; installed `loom demo` and
  `loom extractors` work from the bundled-sample fallback.
- `results/realworld.json` carries the previous round's regenerated
  numbers (0.9283); this round does not affect that path (legacy
  triple attrs) and it was not rerun.

## Round 17 (continuation, same day)

- **Realworld eval rerun:** bit-identical numbers (0.9283 acc,
  0.99964 answered precision) — no regression from round 16.
- **`stats` scaled:** bulk reads go through one batched lattice walk
  (`_live_codes`/`_people_from_live` in `loom_store`) and cached
  linker norms; 200k-person store stats 4.1s → 2.1s CLI (~0.5s warm).
- **`loom_core` split completed:** `loom_store`, `loom_build`,
  `loom_query`, `loom_write`, `loom_ingest`, `loom_admin`
  (+ earlier `loom_prose`). `loom_core.py` is a 61-line facade
  re-exporting everything; pyproject ships all 16 flat modules;
  wheel install + live demo re-verified after the split. Suite was
  run green after every stage.
- **Local extractor actually exercised:** gliner2 installed in a
  throwaway venv (`/tmp/opencode/gliner-venv`, CPU torch) — the real
  model loads via `batch_extract_relations`, `test_gate`'s local e2e
  passes against it, and the venv is *not* needed by the repo (core
  stays numpy-only). Stub-model unit tests now cover
  `LocalExtractor` normalisation in the main suite without gliner2.
- **Local bench numbers** (full corpus, batched, 2m20s): raw local
  recall 0.8044 / precision 0.9598; cascade 0.9974 / 0.9923, 6 false
  facts. Cascade dedup now keeps one highest-confidence attribute
  per (entity, value, quote) pair — false facts 12 → 6. Details in
  `docs/PARSING.md`.
- **Splitter fix:** sentence-final single letters (`worked for Y.
  Marie…`) no longer swallow the next sentence in both
  `loom_prose._sentence_segments` and `loom_extract._split_sentences`;
  regression tests in `test_cli`.

## Not verified / next pieces

- Web UI not opened visually; covered by HTTP tests.
- The `llm` extractor is still declared-only by design. If built:
  proposer-only behind the same gate, with recorded fixtures so CI
  needs no key.
- GPU/C paths untouched this round (C fast-path tests still pass).

## Housekeeping

- Untracked pre-existing files from round 15: `docs/PARSING.md`,
  `prototype/bench_docs.py`, `prototype/export_gliner_onnx.py`,
  `prototype/loom_extract.py`, `prototype/loom_gate.py`,
  `prototype/test_gate.py` — all modified this round and covered by
  `make test`. New this round: `docs/CLI.md`, `docs/ARCHITECTURE.md`,
  `prototype/loom_prose.py`.
- Suggested commit split (when asked): (1) linkutil attr-parse +
  hard_eval comparisons + results, (2) core bugfixes (years, gate,
  locking, stats vectorisation, n_facts, headerless CSV), (3) prose
  grammar + splitter + bench numbers (incl. local), (4) MCP/UI/CLI
  wiring, (5) module split (loom_prose/store/build/query/write/
  ingest/admin) + docs. New module files are untracked until added
  by name.
