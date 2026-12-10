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
./loom ingest --csv myfacts.csv --store ./mystore            # entity,attribute,value (header optional)
./loom ingest-text --text notes.txt --store ./docstore       # "X was born in Y." style lines
./loom ingest-text --text notes.txt --store ./docstore --resolve-pronouns   # he/she/they/it -> the prior subject
./loom query --store ./mystore --entity "Ada Lovelace" --attr employer
./loom query --store ./mystore --entity "Ada Lovelace"                 # every fact stored for her
./loom query --store ./mystore --attr employer --value Google          # reverse: who works at Google
./loom update --store ./mystore --entity "Lyon" --attr population --value 535000
./loom update-batch --store ./mystore --csv changes.csv     # many updates, one process
./loom delete --store ./mystore --entity "Lyon" --attr population     # tombstone; --root N on query reads old versions
./loom add-entity --store ./mystore --name "New Person"               # schema grows incrementally (rebuild only at capacity)
./loom add-attribute --store ./mystore --attribute dob
./loom merge --store ./mystore --csv more_facts.csv          # bulk-merge facts into an existing store
./loom alias --store ./mystore --attribute employer --alias works_at --alias company   # one relation, one name
./loom aliases --store ./mystore                             # list the alias map
./loom explain --store ./mystore --entity "Ada Lovelace" --attr employer   # history of one fact
./loom query-text --store ./mystore --questions questions.txt    # many questions, one store load
./loom stats --store ./mystore                               # persons, facts, attributes, depth, bytes/fact, roots
./loom stores --root ./                                      # list the stores under a directory
./loom bench --quick                                         # smoke benchmark -> results/bench_quick.json
./loom test                                                  # run the correctness suite
```

`--pretty` indents the JSON. You can put it before or after the command:
`./loom --pretty stats --store S` and `./loom stats --store S --pretty` both work.

Dependencies: Python 3.10+ with numpy. The C engine and GPU kernels are optional extras (see below).

## Relation vocabulary

Prose ingest writes one attribute name for each relation. Keep new patterns in this table, so the vocabulary does not drift.

| Sentence | Attribute on which entity | Value |
|---|---|---|
| `X was born in 1815` | `dob` (X) | year |
| `X was born on 10 December 1815` | `dob` (X) plus `birthdate` (X) | year, and the date as written |
| `X was born in Paris` | `birthplace` (X) | place |
| `X was born in Paris in 1815` / `died in Paris in 1852` | `birthplace`/`deathplace` (X) plus `dob`/`dod` (X) | place, and year |
| `X died in 1852` / `died on 7 June 1954` | `dod` (X) | year or date as written |
| `X works at Y` / `worked for Y` / `employed by Y` | `employer` (X) | Y |
| `X is in Y` / `is located in` / `are situated in` | `country` (X) when Y is a known country, else `located_in` (X) | Y |
| `X is the capital of Y` | `capital_of` (X) | Y |
| `The capital of Y is X` | `capital` (Y) | X |
| `X has a population of N` / `The population of X is N` | `population` (X) | N |
| `X was designed by Y` | `designer` (X) | Y |
| `X was written by Y` | `author` (X) | Y |
| `X is the CEO of Y` (also CTO/CFO/founder/president/director/head) | `employer` (X) | Y — the person is the entity, the organisation is the value, the role word is not stored |
| `X is a Y` / `X is an Y` | `occupation` (X) | Y |
| `X was founded in 1998` | `founded` (X) | year |
| `X is headquartered in Y` | `headquarters` (X) | Y |
| `The CEO of Y is X` (also CTO/CFO/founder/president/director/head) | the role, lowercased (`ceo`) on Y | X |
| `X stands / sits / lies in Y` / `X is based in Y` | `country` (X) when Y is a known country, else `located_in` (X) | Y |
| `X, in Y, ...` (a parenthetical place) | `country`/`located_in` (X) | Y |

A location sentence never claims `country` unless the value is a known country name.
`X is in Paris` is `located_in`; `X is in England` is `country`. When the value is
a known country both facts are stored — the place and the country — so
`Lyon, Nice and Marseille are located in France` answers `located_in` and
`country` (round 11).

Every line that produces no fact is reported in `extract.unmatched_lines` with a
`reason`: `no-pattern` (no template matched, so use CSV triples), `question`, `negated`,
`hedged`, `pronoun` or `bad-triple`. The summary counts them: `questions`, `negations`,
`hedged`, `pronouns`, `coref`, and `skipped_nonfacts`.

Three kinds of line never become a fact:

- **A question** (`Who worked at Google?`) and **a negative claim** (`Ada Lovelace did
  not work at Google`). A negative claim has no stored form, so it is skipped.
- **A hedged claim.** One hedge anywhere in the line and nothing is stored: `according
  to`, `reportedly`, `apparently`, `supposedly`, `allegedly`, `unconfirmed`, `presumably`,
  `perhaps`, `possibly`, `probably`, `rumour(s)`, `sources say / suggest / claim`, `some
  sources`, `it is claimed / said`, `I think`, `we believe`, `may have`, `might`, `could`,
  `seems`, `there may be`. This also keeps a hedge word out of an entity name: `Some
  sources say Paris has a population of 3000000` stores nothing, not an entity `Some`.
- **A pronoun subject.** `She worked for Microsoft` names no entity, so it is skipped
  with `reason: "pronoun"` and counted in `pronouns`; resolving it is the caller's job.
  A pronoun inside a real name still works: `Sheila worked for Microsoft` is stored.

### Harder sentences (round 11)

| Sentence | Facts |
|---|---|
| `Lyon, Nice and Marseille are located in France.` | one fact per entity — a subject list expands |
| `The CEO of Airbus is Guillaume Faury.` | `Airbus.ceo = Guillaume Faury` |
| `Acme Corp has been headquartered in Berlin since 1994.` | `headquarters = Berlin` — the `since` tail is dropped |
| `The Louvre, in Paris, holds the Mona Lisa.` | `located_in = Paris` from the parenthetical clause |
| `Alan Turing was born in London and died in Wilmslow.` | `birthplace = London` **and** `deathplace = Wilmslow` |
| `The Eiffel Tower stands in Paris.` | `located_in = Paris` (also sits / lies / is based in) |
| `Nice has a population of 342,669.` | `population = 342669` — a thousands comma is removed |
| `Albert Einstein worked at Princeton University from 1933.` | `employer = Princeton University` — the `from` tail is dropped |

Only a value that is nothing but digits and separators is normalised, so a name or
a place is never changed. A second clause after `and` keeps the subject of the
first only when it starts with a verb, so a list of names is never split.

### Pronoun resolution (opt-in)

By default a pronoun subject stores nothing. `--resolve-pronouns` turns on a
small, careful rule:

```bash
./loom ingest-text --text notes.txt --store ./docstore --resolve-pronouns
```

When a sentence starts with he, she, they or it, and the sentence before it in the
**same paragraph** has exactly one subject with a stored fact, the new fact is
attached to that subject: `Ada Lovelace was born in London. She worked for Charles
Babbage.` stores `Ada Lovelace.employer = Charles Babbage`. The fact is counted in
`extract.coref`, and its provenance carries `op: "coref"` with `antecedent` naming
the subject it came from.

Nothing is guessed: a paragraph break (a blank line) or two or more possible
subjects means the line is skipped and counted in `pronouns` as before, and a
hedged line still wins (a hedged `She ...` line stores nothing even with the flag
on). The same flag is `resolve_pronouns` on the MCP `loom_ingest_text` tool and a
checkbox in the web UI.

## Attribute aliases

Writers use different names for one relation (`employer`, `works_at`, `company`).
Register the synonyms once, and every ingest, update and query lands on the same
canonical attribute:

```bash
./loom alias --store ./mystore --attribute employer --alias works_at --alias company
./loom aliases --store ./mystore
# {"aliases": {"company": "employer", "works_at": "employer"},
#  "by_attribute": {"employer": ["company", "works_at"]}}
```

The map is kept in `aliases.json` beside the lattice, so it survives every ingest
and every new process. A clash — an alias that already belongs to another
attribute — is an error, never a silent overwrite. An alias may be a name the
store already uses as an attribute: that is how a column written as `region` is
declared to mean `located_in`. A query for that name still reads its own column;
the alias only tells the relation questions that the two names are one relation.
`loom query` and `loom query-text` accept either the canonical name or
an alias, and `loom stats` lists the canonical name only.

An unknown attribute answers with an abstention plus help: `available` (every
attribute the store has) and `suggestions` (close names), so a caller can correct
its own question.

## Reverse lookup: who has this value

`--attr A --value V` answers the other way round: every entity that holds V for A.

```bash
./loom query --store ./mystore --attr employer --value Google
# {"answered": true, "how": "reverse", "attribute": "employer", "value": "Google",
#  "entities": ["Ada Lovelace", "Marie Curie"], "count": 2}
```

Entity names come back sorted. The value match ignores case and padding (the same
rule as entity and attribute names), a registered alias works as the attribute
name, and a value that no entity holds abstains with `answered: false` and
`how: "missing-value"` — never a guess. `--entity` and `--value` together, or
neither, is a clean error.

The check is one batched walk over the attribute column, so its cost follows the
number of entities, not a search through every value:

| Store | Warm call, in process | One CLI call (process start included) |
|---|---|---|
| 10 entities | 0.1 ms | 0.39 s |
| 5,000 entities | 0.9 ms | 0.36 s |
| 1,000,000 entities | 2.2 ms | 1.6 s |

The attribute column is read once per store version and per root, and kept as a
sorted code array, so a repeat lookup is a binary search, not another walk — a
repeat lookup at an old `--root N` does not walk that root's column again. At 1M facts the
first call in a process costs 0.97 s — the store load plus the one sort — and
each later call costs 2.2 ms, against 212 ms per call when every call walked the
column. A CLI call is mostly the store load.

`query-text` reads the same question in prose. Each of these returns the
`entities` list with `how: "reverse"`:

| Question | Attribute |
|---|---|
| `Who works at Google?` / `Who is employed by Google?` | `employer` |
| `Who is the CEO of Google?` | `employer` |
| `Which cities are in France?` | `country`, else `located_in` |
| `Who founded Microsoft?` | `founded` |
| `Who has employer = Google?` | `employer` |

The location forms try `country`, `located_in`, the other usual spellings
(`region`, `continent`, `place`, `location`) and any attribute registered as an
alias of one of them. The answer names the attribute it read in `attribute`, so
`Which cities are in France?` over a `region` column says `"attribute": "region"`.

`loom query --entity X` with no `--attr` returns every fact stored for X — the
same summary that "Tell me about X" gives:

```bash
./loom query --store ./mystore --entity "Ada Lovelace"
# {"answered": true, "how": "summary", "entity": "Ada Lovelace",
#  "facts": {"employer": "Analytical Engines Ltd", "dob": "1815"}}
```

## History of one fact

```bash
./loom explain --store ./mystore --entity "Paris" --attr population
# {"ok": true, "entity": "Paris", "attribute": "population",
#  "history": [{"op": "ingest", "value": "2100000", "root_index": 0, "ts": "..."},
#              {"op": "update", "value": "2200000", "root_index": 1, "ts": "..."}],
#  "current_value": "2200000"}
```

One entry per write, oldest first. An unknown fact gives `history: []` and exit 0.

## Many questions at once

```bash
./loom query-text --store ./mystore --questions questions.txt   # one question per line
# {"ok": true, "count": 3, "results": [{"question": "...", "answered": true, ...}, ...]}
```

Answers come back in the same order, each with its question. The store is loaded
once, so 100 questions cost far less than 100 CLI calls.

## Many writes at once

`loom update` costs a process start per fact. `loom update-batch` applies a CSV
of `entity,attribute,value` rows in one process: one store load and one new root
for the whole batch.

```bash
./loom update-batch --store ./mystore --csv changes.csv
# {"ok": true, "updated": 1000, "skipped_rows": 1, "root_index": 3, ...}
```

`--create` (or `--create-entity` / `--create-attribute`) adds an unknown entity
or attribute first instead of skipping its row, for a first write that names a
new name. When the store must grow to fit a new entity, LOOM rebuilds the
lattice and the result says `"rebuilt": true` with `"history_reset": true`, so
an old `--root N` is gone.

Every row is canonicalised through the alias map, exactly like `update` and
`merge`. A malformed row, an unknown entity or an unknown attribute is skipped
and counted in `skipped_rows` (`skipped` names the first few), and the good rows
still apply. One root holds the batch, and `explain` shows one write event per
row, so the history of each fact stays exact. Measured here: 50 rows in 0.44 s
and 1000 rows in 0.44 s, against about 0.4 s for each separate `update` call.

## Reading `loom stats`

Two sizes are reported and they differ by about 50x on a real store:

- `bytes_per_fact` is the **lattice alone** — the compiled decision DAG. This is
the number behind the headline 3.3 B/fact at 10M facts.
- `total_bytes_per_fact` is **every file in the store** — lattice, entity names,
the name linker, the ambiguous-fact list and the provenance log, divided by the
fact count. Names and the linker dominate at small scale.

So a toy store can show `bytes_per_fact` of 6 and `total_bytes_per_fact` of 300
without contradiction: the lattice is small, the fixed overhead around it is not.
`by_attribute` gives the fact count per attribute.

## Web UI

```bash
./loom ui            # http://127.0.0.1:8765 — ask questions, paste/upload documents, manage facts
```

The single-page UI (no dependencies, stdlib server) is deliberately minimal:
one library path, one question box, one “add facts” box (paste prose or CSV,
or upload a file — prose extraction is pattern-based and reports the lines
it could not read, with their text). The question box also answers reverse
questions ("Who works at Google?" returns the entity list), and `/api/query`
takes `value` for a reverse lookup and an entity alone for a summary. Answers
show the exact value or an honest abstention. Fact
management (update/delete/temporal roots) lives in the CLI and MCP tools.
Paths are confined to `LOOM_UI_ROOT` (default: repo + system temp dir);
it binds localhost only.

## Use it from your LLM client (MCP)

LOOM ships a dependency-free [MCP](https://modelcontextprotocol.io) server over stdio, so any MCP-capable client (Claude Desktop, OpenCode, …) gets typed tools: `loom_ingest_csv`, `loom_ingest_text` (with `resolve_pronouns`), `loom_query` (entity + attribute, entity alone, or attribute + value), `loom_who` (reverse lookup: every entity holding a value), `loom_query_text`, `loom_query_texts`, `loom_update`, `loom_update_batch` (many updates in one call: `rows` or a CSV, same counts as the CLI), `loom_alias`, `loom_aliases`, `loom_explain`, `loom_stats`, `loom_list_stores`.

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
| Total store size (incl. names + linker) | ~89 B/fact at 290k facts (200k people, binary linker); lattice alone is 6.9 B/fact — `loom stats` reports both |

Honest limits: a plain hash map is still faster for single CPU point lookups (LOOM wins on size, batching, and versioning); GPU timings exclude data transfer and the LLM; the embedding baseline in our tests is a weak hashed-token encoder, not a production model. LOOM complements semantic/vector search — it replaces the *exact-fact* layer, it doesn’t do fuzzy document discovery. CLI invocations cost ~0.2 s of process startup regardless of lookup speed (nanoseconds are the in-process lattice walk, not shells). Sparse stores are exact: missing facts return `missing-fact` abstentions, never a neighbour’s value. A fact that holds several values abstains with `how="ambiguous"` and `multi_valued: true` — one of them is never presented as the exact answer, because the store cannot know which is right. Prose `"X is in Y"` is stored as `country` only when Y is a known country name; any other object goes to the neutral `located_in` attribute, so `"The tower is in Paris"` never becomes `country=Paris`. Small or very sparse stores carry higher per-fact overhead (~18–20 B/fact on toy stores vs 3.3 B/fact at 10M facts) — lattice structure dominates until scale.

## How it works

- **Compile, don’t chunk.** Facts are canonicalised (entity × attribute × validity) and compiled into minimised decision-lattice DAGs. Repeated structure is stored once.
- **Adaptive compiler.** Per corpus block it measures candidate encodings — binary lattice, 16-ary radix lattice, perfect hash, sorted array, tensor-train score blocks — and picks the cheapest that meets the latency/storage target. The winner changes with scale; that’s measured, not assumed.
- **Lockstep walks.** Independent queries advance one lattice level per synchronised gather — the same code shape on CPU batches and GPU grids, which is why batch throughput is extreme.
- **Persistent by default.** Updates copy only the changed path; temporal (“as of”) queries are root selection.
- **Fail-safe linking.** Unicode-normalising linker (exact → token → trigram fuzzy) with abstention on ambiguity. Wrong guesses are designed out; coverage is reported honestly.

## Repository map

| Path | What |
|---|---|
| `prototype/` | Python lattice/MPHF library, linker, CLI (`./loom`), MCP server, evaluations |
| `core/` | C engine (CPU benchmarks to 10M facts), C library bindings, GPU kernels + host |
| `data/` | Real Wikidata samples used for evaluation (CC0; provenance in `data/DATA.md`) |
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
