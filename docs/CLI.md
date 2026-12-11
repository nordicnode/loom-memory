# CLI reference

`./loom` is agent-first: every command prints a single JSON object to
stdout, takes no prompts, and exits 0 on success (including honest
abstentions such as `{"answered": false, "how": "ambiguous"}`), 2 on
input/usage errors with `{"error": "..."}`. `--pretty` (accepted by
every command) indents the JSON.

Generate any section fresh with `./loom <command> --help`.

## Build a store

| Command | Required | Optional | Notes |
|---|---|---|---|
| `ingest` | `--csv FILE --store DIR` | `--max-persons N` | Compiles CSV into a new store (replaces any store at DIR). Accepts wikidata_people columns (`person,personLabel,birthPlaceLabel,employerLabel,dob`) or generic triples (`entity,attribute,value`, header case-insensitive), and headerless triples (`Paris,capital,France`). Attribute names are canonicalised to lowercase; empty rows are skipped and counted (`skipped_rows`); a bad `dob` is a clean error. |
| `ingest-text` | `--text FILE --store DIR` | `--extractor grammar\|local`, `--threshold F` | Builds a **fresh** store from prose. Grammar is the default built-in pattern extractor (see [PARSING.md](PARSING.md)); `local` (GLiNER2, `[extract]` extra) extracts candidates that pass the gate and merge into an existing store without overwriting proven facts. Negated, hedged, question and pronoun-subject lines produce no facts. No matched facts anywhere is an error (exit 2), not an empty store. |
| `ingest-triples` | `--text FILE --candidates JSON --store DIR` | `--extractor LABEL`, `--threshold F`, `--source LABEL` | Gate-validated ingest of pipeline candidates (a JSON list or `{"candidates": [...]}`). See [PARSING.md](PARSING.md) for the candidate schema and rejection reasons. |
| `merge` | `--store DIR --csv FILE` | `--source LABEL` | Bulk-merges CSV facts into an existing store in one pass (last-wins, counted as `overwritten`); new entities/attributes are appended, rebuilding once only at bit capacity. |
| `add-entity` | `--store DIR --name NAME` | | Appends an entity without recompiling when bit capacity allows. |
| `add-attribute` | `--store DIR --attribute NAME` | | Appends an attribute (canonical lowercase) the same way. |
| `extractors` | | | Lists the extractor registry: `grammar` (installed, default), `local` (installed iff `gliner2` is importable, with install hint), `llm` (declared only). |

## Query

| Command | Required | Optional | Notes |
|---|---|---|---|
| `query` | `--store DIR --entity NAME --attr ATTR` | `--root N` | Exact typed lookup: full-name or token-set identity only, never fuzzy. A missing fact is `{"answered": false, "how": "missing-fact"}`. `multi_valued: true` flags facts an extractor conflict left ambiguous. |
| `query-text` | `--store DIR --question TEXT` | `--root N` | Natural question: entity linking (exact → token → trigram fuzzy, with an explicit `fuzzy_link` warning on fuzzy matches), attribute intent parsing, then the exact lattice walk. Ambiguity abstains. `--root N` reads a temporal snapshot (0 = ingest build). |
| `explain` | `--store DIR --entity NAME --attr ATTR` | | Version history from provenance, oldest first, including rejected conflict values (which do not advance the stored-value chain). |

## Mutate

| Command | Required | Optional | Notes |
|---|---|---|---|
| `update` | `--store DIR --entity NAME --attr ATTR --value V` | `--create-entity`, `--create-attribute`, `--source`, `--confidence` | Persistent path-copying update: old roots keep answering old values. `dob` values are years (ISO dates and negative years accepted; the result reports the year). |
| `delete` | `--store DIR --entity NAME --attr ATTR` | | Tombstone a fact; earlier roots still return it. Deleting a missing fact reports `missing-fact` without mutating. |

## Inspect and run

| Command | Notes |
|---|---|
| `stats --store DIR` | Persons, live facts, attributes, depth, nodes, lattice and total bytes/fact, root count, `skipped_rows`, and `by_extractor` counts over live facts. |
| `stores --root DIR` | Lists directories under DIR that contain `manifest.json`. |
| `demo [--store DIR] [--csv FILE] [--max-persons N]` | One-command demo on the bundled Wikidata sample (or a built-in 8-person sample when the dataset is absent, e.g. pip installs). Default store: `/tmp/opencode/loom_demo_store`. |
| `bench [--quick]` | Python lattice benchmark (repo checkout only). |
| `bench-docs [--quick] [--extractor grammar\|local]` | Document-extraction cascade benchmark; see [PARSING.md](PARSING.md). `--extractor` picks the first cascade stage. |
| `test` | Runs `prototype/test_loom.py`. `make test` runs the full suite (library, CLI, MCP, fuzz, oracle, UI, gate). |
| `ui [--host H] [--port N] [--store DIR]` | Web UI on localhost (default `127.0.0.1:8765`). "Add facts" merges into the library at the chosen path instead of replacing it. Paths are confined to `LOOM_UI_ROOT` (default: repo + system temp dir). |
| `mcp` | MCP server on stdio for LLM clients. All file access can be confined with `LOOM_MCP_ROOT` (path-sep separated list). See the MCP section of the README for the tool list. |
