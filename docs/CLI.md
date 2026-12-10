# CLI reference

`./loom` is the only entry point. Every subcommand prints one JSON object on
stdout and exits 0 on success, or prints `{"ok": false, "error": ...}` and exits
1. `--pretty` indents the JSON before or after the subcommand.

```
usage: loom [-h] [--pretty]
            {ingest,ingest-text,query,query-text,alias,aliases,explain,update,
             update-batch,merge,add-entity,add-attribute,delete,stats,stores,
             demo,bench,test,ui,mcp} ...
```

`--store PATH` names the store directory. It is created when the command writes,
and must already exist for a read.

## Commands

| Command | One line |
|---|---|
| `loom demo` | ingest the bundled sample, answer three questions |
| `loom ingest` | load a CSV of triples into a new or existing store |
| `loom ingest-text` | extract facts from prose lines |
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
| `loom stores` | list the stores under a directory |
| `loom bench` | run the benchmark |
| `loom test` | run the correctness suite |
| `loom ui` | serve the web page |
| `loom mcp` | serve the MCP tools on stdio |

## loom demo

Ingest the bundled Wikidata sample and answer three questions.

```bash
./loom demo
# {"ok": true, "store": "/tmp/opencode/loom_demo_store", "ingested": 200000,
#  "answers": [{"question": "When was A. Charles Muller born?",
#               "answered": true, "how": "exact", "value": "1953"}, ...]}
```

## loom ingest

Read a CSV of `entity,attribute,value` rows. A header row is optional.

```bash
./loom ingest --csv facts.csv --store ./s
# {"ok": true, "facts": 120, "persons": 40, "csv": "facts.csv", "store": "./s"}
```

`--create` adds unknown entities and attributes instead of rejecting them.

## loom ingest-text

Extract facts from prose, one statement per line. The result reports every line
that produced nothing, with its reason. See [PROSE.md](PROSE.md) for the
sentence forms.

```bash
./loom ingest-text --text notes.txt --store ./s --resolve-pronouns
# {"ok": true, "extract": {"lines": 3, "matched": 3, "unmatched": 0, "facts": 8,
#   "questions": 0, "negations": 0, "hedged": 0, "pronouns": 0, "coref": 0,
#   "skipped_nonfacts": 0, "unmatched_lines": []},
#  "triples_csv": "./s_extracted.csv", "persons": 5, "facts": 8}
```

Every extracted triple is also written to `<store>_extracted.csv`, so a caller
can read the triples before they enter the store.

## loom query

Three shapes: one entity and one attribute, one attribute and one value
(reverse), or one entity alone (summary).

```bash
./loom query --store ./s --entity "Ada Lovelace" --attr employer
# {"answered": true, "how": "exact", "entity": "Ada Lovelace",
#  "attribute": "employer", "value": "Analytical Engines Ltd",
#  "root_index": 0, "provenance": {"op": "ingest", ...}}

./loom query --store ./s --attr employer --value Google
# {"answered": true, "how": "reverse", "attribute": "employer",
#  "value": "Google", "entities": ["Ada Lovelace", "Marie Curie"], "count": 2}

./loom query --store ./s --entity "Ada Lovelace"
# {"answered": true, "how": "summary", "entity": "Ada Lovelace",
#  "facts": {"employer": "Analytical Engines Ltd", "dob": "1815"}}
```

`--root N` reads an older store version. A missing fact gives
`{"answered": false, "how": "missing-fact", ...}`.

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
# {"ok": true, "updated": true, "root_index": 1, "entity": "Lyon",
#  "attribute": "population", "value": "535000"}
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
# {"ok": true, "merged": 55, "skipped_rows": 0, "facts": 175}
```

## loom delete

Tombstone one fact. The value is gone from the latest root and stays readable at
an older one.

```bash
./loom delete --store ./s --entity Lyon --attr population
# {"ok": true, "deleted": true, "entity": "Lyon", "attribute": "population",
#  "root_index": 2}
```

## loom alias / loom aliases

Register synonyms so every command lands on the same attribute.

```bash
./loom alias --store ./s --attribute employer --alias works_at --alias company
# {"ok": true, "attribute": "employer", "aliases": ["works_at", "company"]}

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
# {"ok": true, "added": "New Person", "persons": 41, "rebuilt": false}

./loom add-attribute --store ./s --attribute dob
# {"ok": true, "added": "dob", "attributes": 6, "rebuilt": false}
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
# {"persons": 40, "facts": 120, "attributes": 5, "depth": 6,
#  "bytes_per_fact": 6.9, "total_bytes_per_fact": 89.0,
#  "roots": 1, "by_attribute": {"birthplace": 20, ...}}
```

`bytes_per_fact` is the lattice alone; `total_bytes_per_fact` counts every file
in the store.

## loom stores

```bash
./loom stores --root ./
# {"stores": [{"store": "./s", "facts": 120}, ...]}
```

## loom bench

```bash
./loom bench --quick     # writes results/bench_quick.json
./loom bench             # full run
```

## loom test

```bash
./loom test
```

Runs the Python correctness suite and prints its result.

## loom ui

```bash
./loom ui                      # http://127.0.0.1:8765
./loom ui --port 9000 --root /tmp
```

Paths are confined to `LOOM_UI_ROOT` (default: the repo plus the system temp
directory).

## loom mcp

```bash
./loom mcp
```

Serves the MCP tools on stdio. Stdout carries protocol messages only; logs go to
stderr. The tool list is in [AGENT.md](AGENT.md).
