# Changelog

Newest first. Each entry names what changed for a user of the CLI, the MCP
server or the web UI.

## Round 14 — document corpus, binary name index, compact dry run

- `./loom bench-docs --json` runs the labelled document corpus
  (`benchmark/docs_corpus.jsonl`, 229 lines over 9 documents) through the prose
  extractor and reports lines, documents, recall, precision, false facts and
  coverage. Measured: recall 1.00, precision 1.00, 0 false facts, 0.012 s.
- `ingest-text` reads a markdown document as a document: a heading, a code
  fence and its body, a table row and a line that carries a URL are skipped and
  counted in `extract.skipped_blocks` (with a breakdown in `skipped_kinds`); a
  bullet or numbered item is read without its marker. Nothing is lost silently.
- A store above 20,000 names keeps its entity names in `names.idx` and its
  value vocabulary in `values.idx`, both binary CSR, instead of the JSON name
  list, and does not build the token/trigram linker. At 200k facts the store is
  72.59 total bytes per fact (was 184.69) and a cold exact query answers in
  0.090 s (was 0.22 s). The index files are byte-identical for the same store,
  and an older store builds them on its first open and says so in `stats`
  (`name_index.rebuilt_on_open`).
- `loom compact --dry-run` reports `bytes_before`, `bytes_after` and
  `dropped_roots` from a real rebuild and changes nothing on disk.
- The MCP server gains `loom_compact` (`store_path`, `keep_roots`, `dry_run`),
  18 tools in all, with the same result as the CLI.
- `loom stats` reports `roots`, `oldest_root_ts` and `name_index`.
- A company name with a plural verb is no longer misread: `Barnes and Noble are
  headquartered in New York` and `Procter and Gamble are headquartered in
  Cincinnati` store their fact as one entity, while `Lyon and Nice are in
  France` still expands to two places.

## Round 13 — lists without a comma, and compaction

- A subject list without a comma now expands when the verb is plural: `Lyon
  and Nice are in France` is two places, and `Paris and Lyon were founded in
  1800` is two facts. A singular verb keeps one name, so `Barnes and Noble` and
  `Procter and Gamble` stay whole. Where the agreement is unclear the name
  stays whole and nothing is stored.
- `loom compact --store S [--keep-roots N]` keeps the newest versions and drops
  the old roots. Answers do not change, a deleted fact stays deleted, the alias
  map survives, and a second run is a no-op. The new store is built beside the
  old one and swapped in, so a failure leaves the original untouched. On a
  two-fact store with 200 single updates it took 201 roots and 57,453 bytes
  down to 1 root and 6,586 bytes.

## Round 12 — documentation split

- `README.md` is a front page again: what LOOM is, install, a ten-command
  quickstart, and links. The long material moved here:
  [docs/CLI.md](docs/CLI.md), [docs/PROSE.md](docs/PROSE.md),
  [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/AGENT.md](docs/AGENT.md).
- A company name with `and` stays one entity: `Barnes and Noble` and `Procter
  and Gamble` are stored whole. A subject list still expands, and a list now
  needs a comma (`Lyon, Nice and Marseille`). See [docs/PROSE.md](docs/PROSE.md).

## Round 11 — harder sentences, opt-in pronouns

- New prose forms: a subject list expands, `The CEO of Y is X` names the role on
  the organisation, `has been headquartered in Y since 1994` keeps the place and
  drops the year, a parenthetical place (`The Louvre, in Paris, holds …`), two
  relations in one sentence (`born in London and died in Wilmslow`), and the
  place verbs `stands`, `sits`, `lies`, `is based in`.
- `342,669` is stored as `342669`, and a `from <year>` tail is not part of a
  value.
- `--resolve-pronouns` on `ingest-text` (off by default): a sentence that starts
  with he, she, they or it takes the single subject of the previous sentence in
  the same paragraph. The fact is counted in `extract.coref` and its provenance
  says `op: "coref"`. The flag is `resolve_pronouns` on MCP and a checkbox in
  the UI.
- A known country is stored as `country` and `located_in`, so either question
  answers.

## Round 10 — precision first

- A hedge anywhere in a line stores nothing, and the line says why. Noisy input
  yields zero false facts.
- A bare pronoun subject is skipped and counted, not guessed. A pronoun inside a
  real name is still stored.
- The extract summary gained `hedged`, `pronouns` and `skipped_nonfacts`.

## Round 9 — many writes at once

- `update-batch` applies a CSV of changes in one process: one store load, one new
  root, per-row write events in the history. `--create` adds unknown names first.

## Round 8 — attribute aliases

- `alias` and `aliases` register synonyms for an attribute (`works_at` →
  `employer`) in `aliases.json`, so every command lands on one column. A clash is
  an error, never a silent overwrite.

## Round 7 — every skipped line says why

- `unmatched_lines` lists each line that produced no fact with a `reason`:
  `no-pattern`, `question`, `negated`, `hedged`, `pronoun`, `bad-triple`.

## Round 6 — questions and negatives

- A question and a negative claim never become a fact.
- The CLI, the MCP server and the web UI answer the same way for the same store.

## Round 5 — place and year in one sentence

- `X was born in Paris in 1815` stores `birthplace` and `dob` (or `deathplace`
  and `dod`), so no stated fact is dropped.

## Round 4 — the web UI

- The single-page UI serves a question box and an "add facts" box, confines every
  path to `LOOM_UI_ROOT`, binds localhost only, and escapes stored text before
  display.

## Round 3 — MCP server

- A dependency-free MCP server over stdio exposes ingest, query, update, explain
  and stats as typed tools, with file access confined to `LOOM_MCP_ROOT`.

## Round 2 — prose ingest

- `ingest-text` extracts facts from simple sentences and writes the triples to a
  CSV beside the store, so a caller can inspect them.

## Round 1 — exact facts

- The lattice store, the entity linker with abstention, the `loom` CLI and the
  bundled Wikidata demo.

## See also

- [E2E_REPORT.md](E2E_REPORT.md) — one end-to-end session, with the answers a
  user got.
- [FRICTION.md](FRICTION.md) — the usability log from that session.
- [DESIGN.md](DESIGN.md) — the system design and the roadmap.
- [results/RESULTS.md](results/RESULTS.md) — benchmark logs.
