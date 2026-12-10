# Friction log — what bites when actually using LOOM (v5)

Written from the agent's seat: every issue below was hit during real use
this session. Status: **Fixed** (in repo), **Mitigated**, or **Open**.

## Fixed this round

1. **`get_batch` before `freeze()` crashed** with `AttributeError: leaf_a`.
   Lattice/Radix now auto-freeze lazily (dirty tracking); scalar keys accepted.
2. **Duplicate/unsorted keys silently corrupted lattices**, and duplicate
   keys made the MPHF seed search loop forever. All builders now validate
   up front with a clear `ValueError` (sorted+unique for lattices, set
   semantics for MPHF). Caught a test that itself fed duplicate keys.
3. **Template word “work” linked to a real person** (“Sahle-Work Zewde”)
   via single-token window matching — a wrong-answer bug found through the
   new CLI. `find_entity` now skips stopwords and lowercase single tokens,
   and reports `ambiguous` instead of a generic abstain. Side effect
   (measured): real-world precision 0.982 → **0.9996**, coverage 0.916 →
   0.895, accuracy 0.901 → 0.895, query time 0.38 ms → 0.19 ms.
4. **Hash-seed nondeterminism** made linker results vary ±0.2% between
   runs (set iteration order). Linker indexes now iterate sorted sets;
   reruns are bit-identical.
5. **No usable entry point.** Using LOOM meant writing ad-hoc scripts and
   sys.path hacks. Now: `./loom` CLI (ingest/query/query-text/stats/demo/
   bench/test, JSON out, exit 2 + `{"error": ...}` on misuse), `Makefile`
   (`make test/demo/bench/c`), shared `linkutil.py` (realworld.py and the
   CLI no longer duplicate the linker).
6. **`--pretty` only worked before the subcommand; `demo` printed two JSON
   objects.** Both fixed (subcommand-level flag; quiet ingest inside demo).
7. **C engine silently ignored unknown arguments.** Now `--help` prints
   usage and unknown args exit 2.
8. **No data provenance.** `data/DATA.md` records the exact SPARQL,
   salvage method (endpoint timeouts mid-stream), and CC0 licence.

## Mitigated / known remaining friction

9. **GPU rebuild chain is four steps** (clang → llc → ptxas) because this
   machine has no nvcc. Mitigated: prebuilt `core/gpu_kernel.cubin` is in
   the repo and `core/build.sh` + `make gpu` document the chain.
   **Fixed (v7):** build.sh auto-locates ptxas/CUDA_PATH; rebuilt cubin
   re-verified with 0 GPU errors.
10. **C/Python parity gap.** The C engine builds/benchmarks but has no
    update/persistence/query API; the Python library has updates/persistence
    but is ~100× slower to build. Agents must pick per task. **Partially
    fixed (v7):** `core/libloom.so` + `loom_fast.FastLattice` (ctypes) —
    bit-identical results, 55× faster 1M-fact builds from Python.
    C-side persistent updates still open.
11. **Linker rebuild cost per CLI call.** **Fixed (v7):** store format v2
    persists CSR linker indexes (`linker.json`); CLI loads them via
    `PersistedLinker` (200k-name rebuild of 2.47 s eliminated).
12. **Store manifest embeds the full name list** — **Fixed (v7):** v2
    manifest is slim; names live in `persons.tsv`, indexes in CSR JSON.
    **Remaining:** binary CSR + mmap for 10M-name stores (JSON CSR is
    verbose: 2.4 MB at 20k names).
13. **Demo store path defaults to /tmp/opencode** — convenient here,
    surprising elsewhere. Documented in `--help`; override with --store.
14. **Benchmark numbers are component-level** (kernel-only GPU timings,
    synthetic or semi-synthetic corpora). End-to-end agent-task benchmarks
    (ingest real documents → answer) remain the biggest missing validation.
    **Partially addressed (v6/v7):** E2E_REPORT.md session + `loom
    ingest-text` document path; a full document-corpus benchmark is still open.
    **Fixed (round 14):** `./loom bench-docs --json` reads a labelled document
    corpus (`benchmark/docs_corpus.jsonl`, 229 lines over 9 documents) and
    reports recall, precision, false facts and coverage: recall 1.00, precision
    1.00, 0 false facts, 0.012 s.
15. **Historical bugs are documented but not all have regression tests in C**
    (key-field overflow and intern rehash fixes are covered by full-corpus
    verification runs; the chained-skip bug has Python regression tests).

## Agent usage in one breath

```bash
./loom demo                                   # ingest bundled Wikidata + 3 questions, JSON out
./loom ingest --csv data/wikidata_people.csv --store /tmp/mystore
./loom query-text --store /tmp/mystore --question "When was Ada Lovelace born?"
make test                                     # correctness suite
make bench-quick                              # smoke benchmark
```

## v6 e2e findings (see E2E_REPORT.md for the full session)

10. **Generic stores misrouted questions** (hard-coded Wikidata attrs in
    the question parser) — fixed with per-store attribute scoring.
11. **Lowercase surnames could never link** (v5 stopword guard too broad)
    — fixed: unique non-stopword tokens len>=4 link.
12. **No CLI update path** — added `loom update` (persistent, verified
    across processes). Python-library update API was undocumented;
    README now has a Python API section.
13. **`core/build.sh` silently skipped the GPU cubin** — now prints NOTE.
14. **Per-invocation linker rebuild + JSON name-list manifest** were the top
    scaling friction (0.27 s CLI query at 20k names; 185 total bytes per fact
    at 200k). **Fixed (round 14):** a store above 20k names keeps `names.idx`
    and `values.idx` (binary CSR) instead of the JSON name list, and does not
    build the token/trigram linker. At 200k facts the store went from 184.69 to
    72.59 total bytes per fact (36.9 MB to 14.5 MB) and a cold `loom query`
    fell from 0.22 s to 0.090 s (median of 5). An old store builds the index on
    its first open and the result says so.

## v9 findings (hard real-world pass, from external/agent use + IMDb eval)

15. **Sparse-store fabrication (critical, fixed):** absent keys inside a
    collapsed pure segment returned a neighbour's value with `how=exact`.
    Builders now collapse only fully-populated segments; missing facts
    surface as `missing-fact` abstentions. Regression tests in
    test_loom/test_fast.
16. **Router substituted wrong attributes** on generic stores (defaulted
    to first attribute) — now intent rules + tie/zero abstention.
17. **Token-subset false links** via possessive `'s` pseudo-tokens —
    fixed with possessive stripping + subsequence/set matching.
18. **Schema was frozen at ingest** — fixed: `add_entity`/`add_attribute`
    append without recompile until bit capacity, then rebuild (history
    reset is reported in the result). `update --create-entity/--create-attribute`
    covers one-shot agent memory writes.
19. **Multi-valued facts were silent** — queries now flag `multi_valued`.
20. **Store corruption crashed with tracebacks** — corrupt/truncated
    stores now return JSON errors; writes are atomic; updates lock.
21. Remaining: C-side persistent updates, learned linker (embedding rescue
    measured at +0.13pts — not adopted).
    **Fixed (round 14): binary CSR name and value indexes** — `names.idx` and
    `values.idx`, sorted UTF-8 bytes plus offsets, the same bytes for the same
    store — and **a document corpus benchmark**: `./loom bench-docs --json`
    reads `benchmark/docs_corpus.jsonl` (229 labelled lines over 9 documents)
    and reports recall 1.00, precision 1.00 and 0 false facts in 0.012 s.

## v11 ingest hygiene (external review round)

22. **Negative dob collided with the -1 absent sentinel** (BCE years
    returned missing-fact). Fixed: dob is offset-encoded (+100000) in new
    stores; legacy stores without `dob_offset` decode raw for compatibility.
    Non-numeric dob now errors with a clear message naming the entity.
23. **Attribute casing split one attribute into two** at ingest. Attribute
    names canonicalise to lowercase in `_build_store` (case-variant values
    merge and flag multi-valued); queries were already case-insensitive.
24. **Empty entity/value rows were stored as facts.** Now stripped and
    skipped with a `skipped_rows` count in ingest/merge summaries and stats;
    padded names/values/attributes are trimmed at ingest.
