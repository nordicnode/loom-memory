# CLI reference

`./loom` is the only entry point. Every subcommand prints one JSON object on
stdout and exits 0 on success, or prints `{"error": ...}` and exits 2. `--pretty`
indents the JSON before or after the subcommand.

```
usage: loom [-h] [--pretty]
            {ingest,ingest-text,extractors,ingest-triples,query,query-text,
             alias,aliases,explain,update,update-batch,merge,add-entity,
             add-attribute,delete,stats,compact,stores,demo,bench,bench-docs,
             test,ui,mcp} ...
```

`--store PATH` names the store directory. It is created when the command writes,
and must already exist for a read.

## Commands

| Command | One line |
|---|---|
| `loom demo` | ingest the bundled sample, answer three questions |
| `loom ingest` | load a CSV of triples into a new or existing store |
| `loom ingest-text` | extract facts from prose lines |
| `loom extractors` | list the extractors and say which are installed |
| `loom ingest-triples` | store proposed facts only when the source text proves them |
| `loom query` | one exact fact, a reverse lookup, or a whole entity |
| `loom query-text` | ask a question in prose, one or many |
| `loom update` | change one fact, keep the old version |
| `loom update-batch` | apply many changes in one process |
| `loom merge` | add facts from a CSV to an existing store |
| `loom delete` | tombstone one fact |
| `loom alias` | register synonyms for an attribute |
| `loom aliases` | list the alias map |
| `loom add-entity` | add an entity name to the schema |
| `loom add-attribute` | add an attribute to the schema |
| `loom explain` | the write history of one fact |
| `loom stats` | counts, sizes, bytes per fact |
| `loom compact` | keep only the newest versions and drop the old roots |
| `loom stores` | list the stores under a directory |
| `loom bench` | run the benchmark |
| `loom bench-docs` | extraction recall and precision on the document corpus |
| `loom test` | run the correctness suite |
| `loom ui` | serve the web page |
| `loom mcp` | serve the MCP tools on stdio |

## loom demo

Ingest the bundled Wikidata sample and answer three questions.

```bash
./loom demo
# {"store": "/tmp/opencode/loom_demo_store", "source": "data/wikidata_people.csv",
#  "demo_answers": [{"question": "When was Ada Lovelace born?", "answered": true,
#                   "how": "exact", "attribute": "dob", "value": "1815"}, ...]}
```

## loom ingest

Read a CSV of `entity,attribute,value` rows. A header row is optional.

```bash
./loom ingest --csv facts.csv --store ./s
# {"ok": true, "store": "./s", "persons": 40, "facts": 120, "depth": 6,
#  "bytes_per_fact": 6.9, "ambiguous_facts": 0, "skipped_rows": 0}
```

`--extractor NAME` records which extractor proposed the facts in the write log
(default `grammar`; see `loom extractors`).

## loom ingest-text

Extract facts from prose, one statement per line. The result reports every line
that produced nothing, with its reason. See [PROSE.md](PROSE.md) for the
sentence forms.

```bash
./loom ingest-text --text notes.txt --store ./s --resolve-pronouns
# {"ok": true, "store": "./s",
#  "extract": {"lines": 3, "matched": 3, "unmatched": 0, "facts": 8,
#              "questions": 0, "negations": 0, "hedged": 0, "pronouns": 0,
#              "coref": 0, "skipped_nonfacts": 0, "unmatched_lines": []},
#  "triples_csv": "./s_extracted.csv", "persons": 5, "facts": 8}
```

Every extracted triple is also written to `<store>_extracted.csv`, so a caller
can read the triples before they enter the store.

`--extractor NAME` picks the extractor that reads the text (default `grammar`).
The result names it in `extractor` and `extractor_version` (for example
`grammar/15`), and the `extract` block carries the same two fields.

## loom extractors

List the extraction backends, which of them are installed, and which is the
default.

```bash
./loom extractors
# {"default": "grammar", "version": "15",
#  "extractors": [{"name": "grammar", "tier": "grammar", "installed": true,
#                  "default": true, "description": "..."},
#                 {"name": "local", "tier": "model", "installed": false,
#                  "default": false, "description": "...",
#                  "install": "pip install loom-memory[extract]"},
#                 {"name": "llm", "tier": "llm", "installed": false,
#                  "default": false, "description": "...",
#                  "install": "pip install loom-memory[llm]"}]}
```

Three tiers exist: the `grammar` patterns (installed, the default), a `local`
GLiNER2 model (installed iff the `[extract]` extra provides `gliner2`; the
example above shows a machine without it), and an `llm`. `--extractor NAME` is
accepted by `ingest`, `ingest-text`, `ingest-triples` and `bench-docs`;
`ingest-text` also takes `--min-confidence` for the local tier. A name that
does not exist exits 2 and names the alternatives; a declared backend that is
not installed exits 2 and says how to install it. There is no silent fallback.

## loom ingest-triples

The propose-then-prove path. An extractor proposes candidates, and each one is
stored only when the source text proves it. See [PARSING.md](PARSING.md).

```bash
./loom ingest-triples --text source.txt --candidates facts.json --store ./s \
                      [--create-attribute] [--extractor NAME] [--min-confidence 0.6]
```

| Flag | What it does |
|---|---|
| `--text PATH` | the source text the quotes come from |
| `--candidates PATH` | JSON array of candidates |
| `--store PATH` | the store to write (created on the first accepted fact) |
| `--create-attribute` | add an attribute the store does not know |
| `--extractor NAME` | which extractor proposed the candidates (default `grammar`) |
| `--min-confidence F` | reject a candidate below this confidence (default `0.6`) |

One candidate is one JSON object. The quote must be in the source text, and the
entity and the value must appear inside that quote:

```json
[{"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
  "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9}]
```

```bash
./loom ingest-triples --text source.txt --candidates facts.json --store ./s
# {"ok": true, "store": "./s", "extractor": "grammar",
#  "extractor_version": "grammar/15", "candidates": 3, "accepted": 1,
#  "stored": 1, "rejected": [{"index": 1, "reason": "quote-not-in-text",
#  "detail": "quote is not in the source text: 'Marie Curie was born in Krakow.'"}],
#  "rejected_count": 2}
```

A rejected candidate is listed with its index, a reason and a detail, and it is
thrown away: it is never repaired and never reaches the store. The gate checks
in this order, and the first rule that fails is the reason:

| Reason | What it catches |
|---|---|
| `incomplete-candidate` | no entity, attribute, value or quote |
| `quote-not-in-text` | the quote is not in the source (whitespace and case only) |
| `entity-not-in-quote` | the entity text is not inside the quote |
| `value-not-in-quote` | the value text is not inside the quote |
| `negated` | the quote denies the fact ("is not", "never", "no longer") |
| `hedged` | the quote hedges ("reportedly", "perhaps", "possibly") |
| `question` | the quote ends with `?` |
| `pronoun` | the quote starts with a bare pronoun ("She worked for ...") |
| `unknown-attribute` | the relation is unknown; the detail lists the closest ones |
| `low-confidence` | confidence below `--min-confidence` |

A store that does not exist yet is checked against the relations the grammar can
produce, so `birthplace` is accepted for a new store and `mascot` is not.

Two proven values for one fact never overwrite each other. The fact is marked
multi-valued, both values stay in the write log, and a query answers
`{"answered": false, "how": "ambiguous", "multi_valued": true}`.

Every fact records the extractor that proposed it (`grammar/15`). `loom stats`
counts live facts per extractor in `by_extractor`, and `loom explain` shows the
extractor of each version.

## loom query

Three shapes: one entity and one attribute, one attribute and one value
(reverse), or one entity alone (summary).

```bash
./loom query --store ./s --entity "Ada Lovelace" --attr employer
# {"answered": true, "how": "exact", "entity": "Ada Lovelace",
#  "attribute": "employer", "value": "Analytical Engines Ltd",
#  "provenance": {"op": "ingest", "root_index": 0, ...}}

./loom query --store ./s --attr employer --value Google
# {"answered": true, "how": "reverse", "attribute": "employer",
#  "value": "Google", "entities": ["Ada Lovelace", "Marie Curie"], "count": 2}

./loom query --store ./s --entity "Ada Lovelace"
# {"answered": true, "how": "summary", "entity": "Ada Lovelace",
#  "facts": {"employer": "Analytical Engines Ltd", "dob": "1815"}}
```

`--root N` reads an older store version. A missing fact gives
`{"answered": false, "how": "missing-fact", ...}`.

A plain exact query on a large store answers from the binary index files without
loading numpy, so a cold query is one process start plus a small read (0.090 s
at 200k facts). The answer is the same JSON as above.

## loom query-text

Ask in prose. One question, or a file of questions.

```bash
./loom query-text --store ./s --question "Where was Ada Lovelace born?"
# {"answered": true, "how": "exact", "entity": "Ada Lovelace",
#  "attribute": "birthplace", "value": "London", "question": "..."}

./loom query-text --store ./s --questions questions.txt
# {"ok": true, "count": 3, "results": [{"question": "...", "answered": true, ...}, ...]}
```

`--questions` loads the store once for the whole file.

## loom update

Change one fact. The old value stays readable at the previous root.

```bash
./loom update --store ./s --entity Lyon --attr population --value 535000
# {"updated": true, "entity": "Lyon", "attribute": "population",
#  "previous_value": "520000", "root_index": 1, "value": "535000"}
```

## loom update-batch

Apply a CSV of changes in one process: one store load, one new root.

```bash
./loom update-batch --store ./s --csv changes.csv --create
# {"ok": true, "updated": 1000, "skipped_rows": 1, "skipped": [],
#  "root_index": 3, "rebuilt": false}
```

`--create` adds an unknown entity or attribute first. A rebuild resets the
history and says `"rebuilt": true, "history_reset": true`.

## loom merge

Add facts from a CSV to a store that already exists.

```bash
./loom merge --store ./s --csv more_facts.csv
# {"merged": true, "facts": 55, "skipped_rows": 0, "overwritten": 3,
#  "new_entities": ["Grace Hopper"], "rebuilt": false, "root_index": 4}
```

## loom delete

Tombstone one fact. The value is gone from the latest root and stays readable at
an older one.

```bash
./loom delete --store ./s --entity Lyon --attr population
# {"deleted": true, "entity": "Lyon", "attribute": "population",
#  "previous_value": "535000", "root_index": 2}
```

## loom alias / loom aliases

Register synonyms so every command lands on the same attribute.

```bash
./loom alias --store ./s --attribute employer --alias works_at --alias company
# {"ok": true, "attribute": "employer", "aliases": {"company": "employer",
#  "works_at": "employer"}}

./loom aliases --store ./s
# {"aliases": {"company": "employer", "works_at": "employer"},
#  "by_attribute": {"employer": ["company", "works_at"]}}
```

An alias that already belongs to another attribute is an error, never a silent
overwrite.

## loom add-entity / loom add-attribute

Grow the schema by one name. The store rebuilds only when it is full.

```bash
./loom add-entity --store ./s --name "New Person"
# {"added": true, "entity": "New Person", "index": 40, "rebuilt": false}

./loom add-attribute --store ./s --attribute dob
# {"added": true, "attribute": "dob", "index": 5, "rebuilt": false}
```

## loom explain

One entry per write, oldest first, plus the current value.

```bash
./loom explain --store ./s --entity Paris --attr population
# {"ok": true, "entity": "Paris", "attribute": "population",
#  "history": [{"op": "ingest", "value": "2100000", "root_index": 0, "ts": "..."},
#              {"op": "update", "value": "2200000", "root_index": 1, "ts": "..."}],
#  "current_value": "2200000"}
```

An unknown fact gives `"history": []` and exit 0.

## loom stats

```bash
./loom stats --store ./s
# {"store": "./s", "persons": 40, "facts": 120, "attrs": [...], "depth": 6,
#  "nodes": 214, "bytes_per_fact": 6.9, "lattice_bytes": 828,
#  "store_bytes_total": 10680, "total_bytes_per_fact": 89.0,
#  "ambiguous_facts": 0, "by_attribute": {"birthplace": 20, ...},
#  "roots": 1, "oldest_root_ts": "...",
#  "by_extractor": {"grammar/15": 120},
#  "name_index": {"file": "persons.npz", "binary": false, "rebuilt_on_open": false}}
```

`bytes_per_fact` is the lattice alone; `total_bytes_per_fact` counts every file
in the store. `name_index.binary` is true when the store keeps its names in
`names.idx` (above 20,000 names); `rebuilt_on_open` is true once, when an older
store builds that index at its first open. `by_extractor` counts live facts per
extractor version.

## loom compact

Every update adds a root. `compact` keeps the newest versions and drops the
rest, so a store that is written to often does not grow without limit.

```bash
./loom compact --store ./s                    # keep the newest version only
./loom compact --store ./s --keep-roots 5     # keep the last five versions
./loom compact --store ./s --dry-run          # measure, change nothing
# {"ok": true, "store": "./s", "bytes_before": 57453, "bytes_after": 6586,
#  "roots_before": 201, "roots_after": 1, "dropped_roots": 200}
```

Answers do not change, a deleted fact stays deleted, and the alias map
survives. With `--keep-roots N`, `--root 0` to `--root N-1` on the compacted
store answer the last N states. A second run is a no-op and reports
`dropped_roots: 0` with the same size.

The new store is built beside the old one and swapped in at the end, so a
failure leaves the original untouched. `--keep-roots 0` and a store that does
not exist are clean errors (exit 2).

`--dry-run` does the same rebuild in a copy beside the store, measures it and
throws the copy away, so `bytes_after` is a real size and not an estimate. The
answer adds `"dry_run": true` and `stats.roots` does not change.

## loom stores

```bash
./loom stores --root ./
# {"root": "./", "stores": [{"path": "./s", "facts": 120, "persons": 40, ...}]}
```

## loom bench

```bash
./loom bench --quick     # writes results/bench_quick.json
./loom bench             # full run
```

## loom bench-docs

Runs the prose extractor over the labelled document corpus in
`benchmark/docs_corpus.jsonl`: 229 lines over 9 documents, each line with the
triples it must store (an empty list for a heading, a code fence, a table row, a
URL line, a question, a negation, a hedge or a pronoun subject).

```bash
./loom bench-docs --json
# {"ok": true, "extractor": "grammar", "extractor_version": "grammar/15",
#  "stages": [{"name": "grammar", "tier": "grammar", "lines_matched": 133,
#              "lines": 229, "coverage": 0.5808}],
#  "lines": 229, "documents": 9, "lines_with_facts": 133,
#  "expected_facts": 190, "stored_facts": 190, "recall": 1.0,
#  "precision": 1.0, "false_facts": 0, "missed_facts": 0,
#  "coverage": 0.5808, "by_document": {"companies.md": 27, ...},
#  "missed": [], "false_examples": [], "elapsed_s": 0.012}
```

`recall` is the share of the stated facts that were stored (mean over the lines
that state one), `precision` the share of the stored facts the corpus states,
`false_facts` the facts stored where the corpus states none, and `coverage` the
share of lines that state a fact. `--corpus PATH` reads another corpus of the
same shape; `--extractor NAME` measures another extractor.

`stages` reports each extractor in the order it ran, with the lines it matched
and its own coverage. A cascade adds stages here: the grammar first, then a
model for the lines the grammar missed. Round 15 runs one stage, and its
coverage (0.5808) is the number a cascade has to move.

## loom test

```bash
./loom test
```

Runs the Python correctness suite and returns its exit code.

## loom ui

```bash
./loom ui                      # http://127.0.0.1:8765
./loom ui --port 9000 --store ./s
```

Paths are confined to `LOOM_UI_ROOT` (default: the repo plus the system temp
directory).

## loom mcp

```bash
./loom mcp
```

Serves the MCP tools on stdio. Stdout carries protocol messages only; logs go to
stderr. The tool list is in [AGENT.md](AGENT.md).
