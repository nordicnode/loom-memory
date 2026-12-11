# Using LOOM from an agent

LOOM is a memory tool for an agent that needs exact facts: a value it can quote
and a reason when the value is absent. It is not a document store and it does not
search by similarity.

## Connect it

```bash
./loom mcp     # stdio server; stdout is protocol only, logs go to stderr
```

```json
{"mcpServers": {"loom": {"command": "python3",
  "args": ["/abs/path/to/loom/prototype/mcp_server.py"],
  "env": {"LOOM_MCP_ROOT": "/abs/path/to/loom"}}}}
```

The repo's `opencode.json` registers the same server for OpenCode and OpenChamber
(`opencode mcp add loom -- python3 …/mcp_server.py`, then `opencode mcp list`).
Set `LOOM_MCP_ROOT` (path-sep separated) to confine the server's file access to
trusted trees. A path outside those roots is refused.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `loom_ingest_csv` | `csv_path`, `store_path`, `create` | facts loaded, persons, store |
| `loom_ingest_text` | `text_path`, `store_path`, `resolve_pronouns`, `extractor`, `min_confidence` | extract summary with skipped lines and reasons |
| `loom_ingest_triples` | `text_path`, `candidates_path`, `store_path`, `create_attribute`, `extractor`, `min_confidence` | stored count and per-candidate rejections |
| `loom_extractors` | — | registered extractors with installed/default/install hints |
| `loom_query` | `store_path`, `entity`, `attribute` | the exact value, or an abstention |
| `loom_who` | `store_path`, `attribute`, `value` | every entity that holds the value |
| `loom_query_text` | `store_path`, `question` | the answer to one prose question |
| `loom_query_texts` | `store_path`, `questions` | one answer per question, store loaded once |
| `loom_update` | `store_path`, `entity`, `attribute`, `value` | the new root |
| `loom_update_batch` | `store_path`, `rows` or `csv_path`, `create` | updated, skipped, root |
| `loom_alias` | `store_path`, `attribute`, `aliases` | the alias map entry |
| `loom_aliases` | `store_path` | the whole map |
| `loom_explain` | `store_path`, `entity`, `attribute` | write history, oldest first |
| `loom_stats` | `store_path` | counts, sizes, roots |
| `loom_list_stores` | `root` | stores found under the root |

## The pattern

1. **Extract triples, then write them.** For a document you control, extract the
   facts yourself and call `loom_ingest_csv` or `loom_update_batch`. You decide
   what a sentence means; LOOM stores it exactly. Use `loom_ingest_text` only for
   simple prose, and read `unmatched_lines` afterwards: the reasons tell you
   which lines need a triple from you.
2. **Write with one canonical attribute name.** Register synonyms with
   `loom_alias` (`works_at`, `company` → `employer`) before the first write, so
   later questions hit the same column.
3. **Ask one exact question.** `loom_query` with an entity and an attribute is a
   single walk. Ask for a whole entity to get a summary. Use `loom_who` for the
   reverse direction.
4. **Quote the value only when `answered` is true.** Read `how` to see how it was
   found, and `provenance` to see which write put it there.
5. **Correct with `loom_update`, never with a second value.** A second value
   makes the fact ambiguous and every later query abstains. `loom_explain` shows
   the history, and `--root N` reads the older version.

## Abstention meanings

| `how` | Meaning | What to do |
|---|---|---|
| `exact` | the fact is stored | quote `value` |
| `missing-fact` | the entity exists, this attribute does not | the fact is unknown; say so, do not infer |
| `missing-entity` | no entity of that name | check the name, or ingest it |
| `missing-attribute` | the store has no such attribute | `available` and `suggestions` name the real ones |
| `unknown-attribute` | the name is not in the schema | same fields as above |
| `ambiguous` | the fact holds several values (`multi_valued: true`) | ask which one, do not pick |
| `reverse` | a reverse lookup found entities | `entities` and `count` |
| `summary` | every fact stored for one entity | `facts` |

`answered: false` always comes with a reason. LOOM never returns a neighbour's
value and never guesses a name.

## When to extract triples yourself

- The sentence form is not in [PROSE.md](PROSE.md), for example a list of names
  without a comma, a comparison, or a table.
- The text is a table, a CSV or JSON: read the columns and map them to
  attributes.
- A fact must be split across several attributes: extract once, write all rows.
- The document mixes hedges and facts and you want the hedged lines kept as text
  somewhere else.
- A value must stay exactly as written (a code, a unit, a spelling).

## Reading the extract summary

```json
{"lines": 12, "matched": 9, "unmatched": 3, "facts": 14,
 "questions": 1, "negations": 0, "hedged": 1, "pronouns": 0, "coref": 0,
 "skipped_nonfacts": 2, "unmatched_lines": [{"line": "...", "reason": "no-pattern"}]}
```

`facts` counts stored triples, which can be more than `matched` because one
sentence can state two facts. `unmatched_lines` lists at most 50 lines.
