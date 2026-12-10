# LOOM

**Exact, compiled memory for LLMs.** LOOM compiles facts into a decision lattice
at ingest time. A question becomes a key, the walk is deterministic, and the
stored value comes back exactly. When the fact is not stored, LOOM says so
instead of guessing.

```
ingest:  facts ─▶ canonicalise ─▶ compile lattice ─▶ store
query:   question ─▶ link entity + attribute ─▶ walk lattice ─▶ exact value, or abstain
```

## Install

Python 3.10 or newer and numpy. The CLI, the web UI and the MCP server need
nothing else. The C engine and the GPU kernels are optional extras.

```bash
git clone https://github.com/nordicnode/loom-memory.git
cd loom-memory
./loom demo
```

`./loom demo` builds a store from the bundled Wikidata sample and answers three
questions as JSON.

## Quickstart

```bash
./loom demo                                        # sample store + three answers
./loom ingest --csv facts.csv --store ./s          # entity,attribute,value (header optional)
./loom ingest-text --text notes.txt --store ./s    # prose: "X was born in Y."
./loom query --store ./s --entity "Ada Lovelace" --attr employer
./loom query-text --store ./s --question "Where was Ada Lovelace born?"
./loom update --store ./s --entity Lyon --attr population --value 535000
./loom update-batch --store ./s --csv changes.csv  # many writes, one new root
./loom explain --store ./s --entity Lyon --attr population   # history of one fact
./loom stats --store ./s                           # facts, attributes, bytes per fact
./loom mcp                                         # MCP server on stdio
```

Run `./loom ui` for a local web page with a question box and an "add facts" box.
The rest of the commands, one example each:

```bash
./loom merge --store ./s --csv more.csv            # bulk-add to an existing store
./loom compact --store ./s                         # keep the newest version, drop old ones
./loom stores --root ./                            # list the stores under a directory
./loom extractors                                  # which parsers exist, which are installed
./loom ingest-triples --text src.txt --candidates facts.json --store ./s2
./loom bench --quick                               # smoke benchmark
./loom test                                        # run the correctness suite
```

Every command is in [docs/CLI.md](docs/CLI.md), including `alias`, `aliases`,
`add-entity`, `add-attribute` and `delete`. The MCP tools (`loom_ingest_csv`,
`loom_ingest_text`, `loom_query`, `loom_query_text`, `loom_update`,
`loom_stats`) are in [docs/AGENT.md](docs/AGENT.md).

An answer is either the exact value (`"answered": true`, `"how": "exact"`) or an
abstention with a reason: `missing-fact`, `missing-entity`, `missing-attribute`,
`ambiguous` or `unknown-attribute`. A missing fact never returns a neighbour's
value.

## Documentation

| Document | What is in it |
|---|---|
| [docs/CLI.md](docs/CLI.md) | every subcommand, one example each, and the JSON shape |
| [docs/PROSE.md](docs/PROSE.md) | the relation table, hedge rules, pronoun resolution, number and date normalisation |
| [docs/PARSING.md](docs/PARSING.md) | propose-then-prove: the gate rules, the extractor tiers, per-extractor provenance |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | how the lattice works, the compiler, benchmark numbers, honest limits, repository map, build targets |
| [docs/AGENT.md](docs/AGENT.md) | MCP tools, the exact-fact memory pattern, abstention meanings |
| [CHANGELOG.md](CHANGELOG.md) | release history |
| [DESIGN.md](DESIGN.md) | full system design: principles, claims, roadmap, falsifiers |
| [results/RESULTS.md](results/RESULTS.md) | benchmark logs and caveats |

## Build

The repository map, the build targets and the benchmark commands are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). `make test` runs the twelve test
suites.

## Licence

Code: MIT, see [LICENSE](LICENSE). Bundled Wikidata samples: CC0 1.0, see
[data/DATA.md](data/DATA.md).
