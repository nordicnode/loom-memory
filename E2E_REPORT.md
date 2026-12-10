# End-to-end test report (v6) — using LOOM as a fresh agent would

Method: ignore internal test scripts; drive only the documented surfaces
(`./loom` CLI, `Makefile`, Python API, C engine, GPU bench) from scratch,
including paths never exercised before (generic CSV ingest, CLI updates,
BOM files, error paths). Every failure below was reproduced, fixed, and
re-verified; regression tests added (`prototype/test_cli.py`, in `make test`).

## What was tested and how it went

| Step | Result |
|---|---|
| `./loom demo` (fresh store) | ✅ 0.5 s, 3/3 correct JSON answers |
| `make test` | ✅ library suite + CLI suite pass |
| Generic triples ingest (capital/population/employer) | ✅ ingest/query exact incl. apostrophe names |
| Generic `query-text` | ❌→✅ was returning wrong attribute (see Bug 1) |
| Lowercase surname question | ❌→✅ abstained before; now links unique surnames (Bug 2) |
| BOM-encoded CSV | ❌→✅ rejected; now `utf-8-sig` |
| CLI update + cross-process persistence | ❌→✅ no CLI existed; added `loom update` (path-copying, verified in a new process) |
| Error paths (empty CSV, missing store, bad attr, broken store, extra args) | ✅ all JSON `{"error": …}` + exit 2 |
| Python package import (`from prototype.loom import Lattice`) | ✅ works (namespace package), but undocumented — now documented |
| Temporal/update API | ⚠️ works, but was discoverable only by reading source — README now has a Python API section |
| `sh core/build.sh` without GPU env | ❌→✅ exited 0 silently skipping cubin; now prints an explicit NOTE |
| C engine rebuild + run, GPU dump→bench | ✅ 0 errors; GPU radix 9.5 ns/query at 100k facts in this session's run |

Scale spot-checks: generic ingest of 40k facts took 0.69 s; a CLI query
process took 0.27 s wall, almost all of it Python startup + linker index
rebuild — the lookup itself is microseconds. That overhead ratio is the
main day-to-day friction (see Opinion).

## Bugs found (all fixed + regression-tested)

1. **Generic-store question routing.** `parse_attr` was hard-coded to the
   three Wikidata attributes, so “population of Lyon?” on a generic store
   answered the *capital* (index 0 fallback). Now `parse_attr_for(attrs)`
   scores attribute names/synonyms per store; an initial scoring bug
   (free baseline points, capital winning ties) was caught by the same
   test and fixed.
2. **Lowercase single-token mentions could never link.** The stopword
   guard (added v5) skipped all lowercase 1-word windows, so
   “who does lovelace work for?” abstained despite a unique surname.
   Now allowed when the token is a non-stopword unique name token (len ≥ 4).
3. **`nodes_added` reported total nodes**, not the delta. Fixed.
4. **BOM CSV rejected** with a `\ufeffentity` message. Fixed via utf-8-sig.
5. **`core/build.sh` silently skipped the GPU cubin** when PTXAS was unset
   while exiting 0 — a fresh user would believe the cubin was rebuilt.
   Now prints an explicit NOTE.

Real-world metrics after fixes (Wikidata, 3,000 questions):
**accuracy 0.9047, coverage 0.9050, answered precision 0.9996, 0.19 ms/query**
(exact mentions 1.000; BM25 baseline 0.411 on the same questions).

## How it felt to use — genuine opinion

**Good:** The core interaction loop is satisfying. `./loom demo` gives a
correct, structured answer in half a second; ingest of 40k facts is
sub-second; updates persist across processes and old versions stay
queryable; abstention (`{"answered": false, "how": "ambiguous"}`) is the
right default for an LLM memory — it fails safe instead of confabulating,
which is the behaviour I would actually want underneath a model. The
error discipline (JSON + exit 2 everywhere) made scripted testing pleasant:
no tracebacks leaked in any probed failure path except none at all.

**Bad:** The Python-side experience is still prototype-grade. (a) Every
CLI query rebuilds linker indexes from the manifest — at 20k names that's
the whole 0.27 s; at 10M names the manifest itself (a JSON list of names)
would be hundreds of MB and startup would dominate everything. The store
format does not scale past ~1M entities without a binary name table.
(b) The Python API was effectively undocumented — `update`/`save`/`load`
existed but only source-reading revealed them. (c) The C engine and Python
library are two parallel implementations with different feature sets
(C: fast builds/benchmarks, no updates; Python: updates/persistence, slow),
and keeping their semantics in sync is manual. (d) GPU rebuild remains a
four-step toolchain dance that only works because a prebuilt cubin is
committed.

**Would I trust it?** For its proven niche — exact lookup over
canonicalised facts at scale, with versioning — yes: the verification
depth (full-corpus checks at 10M facts, zero errors) is beyond most
research prototypes, and the fail-safe abstention is the right failure
mode. I would not yet trust it as a drop-in LLM memory: entity linking is
trigram-and-rules (a learned linker is the obvious next step), ingest
from raw prose is not built (Wikidata CSV in, facts out is not the hard
part of the real problem), and the store format needs a binary redesign
before 10M-name deployments.

**Top improvements by value, in order:**
1. Binary name table + persisted linker indexes in the store (kills the
   per-query rebuild and manifest blow-up).
2. Learned/embedding linker behind the same `Linker2` interface
   (fuzzy/typo/surname tiers are the accuracy ceiling now: typo 0.793,
   surname 0.699 mostly genuine ambiguity).
3. CLI update parity already done — next: batch ingest of documents
   (extractor → facts) so the demo path matches real usage.
4. C library bindings so Python builds stop being the slow path.
5. One-command GPU rebuild that locates ptxas itself.

## Verification

`make test` (library + CLI suites), `./loom demo`, generic-store queries
(population/capital/lowercase-surname/update-persists), BOM ingest,
realworld rerun (0.9047 / 0.9996), C engine + GPU bench smoke runs —
all passing at time of writing.


---

## Status after v7 (addressing this report's top-5 list)

1. **Binary name table + persisted indexes** — done (store v2: persons.tsv +
   CSR linker.json; 200k-name rebuild eliminated). Binary CSR/mmap remains.
2. **Learned/embedding linker** — evaluated (`prototype/linker_eval.py`):
   +0.13 pts over trigram on direct linking; **not adopted** (negative result).
3. **Batch document ingest** — done (`loom ingest-text`, pattern-based with
   unmatched-line reporting; sample in `data/sample_facts.txt`).
4. **C library bindings** — done (`core/libloom.so`, `loom_fast.FastLattice`,
   55× build speedup, bit-identical outputs).
5. **One-command GPU rebuild** — done (`core/build.sh` auto-locates ptxas
   and CUDA_PATH; cubin rebuilt and re-verified).
