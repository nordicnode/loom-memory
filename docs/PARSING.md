# Parsing: propose, then prove

LOOM used to read prose with one template list. Every new sentence form meant
another pattern, and a form nobody wrote a pattern for was lost. More patterns
do not fix that: a bigger list misses the next form too, and it can invent a
fact the text never stated.

Round 15 changes the shape of the problem. A parser now *proposes* facts, and a
gate *proves* them against the source before the store takes any of them. The
grammar is still the only extractor, so this round changes what LOOM can become,
not what it reads.

## The two halves

An extractor turns text into candidates. A candidate is one JSON object:

```json
{"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
 "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9}
```

`quote` is the part of the source the extractor read the fact from.
`confidence` is optional and defaults to 1.0.

The gate looks at each candidate and at the source text. It answers "store it"
or "reject it, with this reason". `loom ingest-triples` runs the gate and then
stores only what it accepted:

```bash
./loom ingest-triples --text source.txt --candidates facts.json --store ./s
```

The important property is this: **the store can never hold a fact the source
text does not contain**, whatever the extractor does. A model that hallucinates
a place, a number or a whole sentence gets nothing in. The worst a bad extractor
can do is lose facts (recall falls), not add them (precision holds).

## The gate rules

The gate checks in this order, and the first rule that fails is the reason. A
rejection is reported with its index, a reason name and a short detail. The
candidate is then thrown away: it is never repaired, and it never reaches the
store.

| Rule | Reason name | What it catches |
|---|---|---|
| complete | `incomplete-candidate` | no entity, attribute, value or quote |
| the quote is in the source | `quote-not-in-text` | a quote the text does not contain |
| entity is in the quote | `entity-not-in-quote` | an entity the quote does not name |
| the value is in the quote | `value-not-in-quote` | a value the quote does not state |
| the quote states it | `negated` | "Acme is not headquartered in Boston" |
| the claim is not hedged | `hedged` | "Acme is perhaps headquartered in Boston" |
| the quote is a statement | `question` | "Is Acme headquartered in Boston?" |
| the subject is named | `pronoun` | "She worked for IBM" |
| the schema knows the relation | `unknown-attribute` | an attribute nobody declared |
| sure enough | `low-confidence` | confidence below `--min-confidence` |

The quote comparison is whitespace and case normalisation only. Nothing else is
folded. A quote that differs in a word, a digit or a diacritic is not the source
text, so it proves nothing: "Warsaw" and "Krakow" are not the same place, and
`1815` and `1851` are not the same year.

`unknown-attribute` comes with a hint. The gate lists the closest attributes it
knows, and `--create-attribute` adds a new one on purpose. A store that does not
exist yet is checked against the relations the grammar can produce, so
`birthplace` is accepted for a new store while `mascot` is not.

## The three tiers

| Tier | Name | Installed | What it is |
|---|---|---|---|
| grammar | `grammar` | yes, the default | deterministic patterns, no dependency |
| local | `local` | with the `[extract]` extra | GLiNER2 (`fastino/gliner2.5-small-v1`) on CPU, behind the same gate |
| LLM | `llm` | no | a remote language model |

The local tier installs with `pip install loom-memory[extract]` (it is
reported installed iff `gliner2` is importable); the LLM tier still installs
with `pip install loom-memory[llm]` and remains declared-only. `./loom
ingest-text --extractor local` runs the model over the text, gate-checks
every candidate, and stores only what the text proves; conflicts are
recorded, never overwritten.

`./loom extractors` prints the list, marks the default, and prints the install
command for each tier it cannot run. A name that is not in the list is a usage
error that names the alternatives. A tier that is declared but not installed is
an error that says how to install it.

A model tier only proposes. It does not get a write path, and it does not get
to skip the gate. That is why a local model or an LLM can be added without
weakening the store.

## Conflicts never overwrite

Two proven values for one fact is a real state, not an error. If a stored fact
and a new candidate disagree, the gate has already proved the new value is in
the text, so neither may be dropped:

- the fact is marked multi-valued,
- both values stay in the write log (the event carries `values`),
- a query answers `{"answered": false, "how": "ambiguous", "multi_valued": true}`.

Keeping the old value and dropping the new one would be wrong. So would
silently overwriting. Abstaining tells the caller the source disagrees.

## Provenance per extractor

Every fact records the extractor version that proposed it, for example
`grammar/15`. A plain `ingest` or `ingest-text` records it too, so one store can
hold facts from several extractors and say which is which.

- `./loom query` and `./loom query-text` return it in `provenance.extractor`.
- `./loom explain` shows it for each version of the fact.
- `./loom stats` counts live facts per extractor in `by_extractor`.

## The cascade

Extraction will run in stages: the grammar first, then a local model for the
lines the grammar did not read, then an LLM for what is left. `bench-docs`
already reports in that shape:

```json
{"extractor": "grammar", "extractor_version": "grammar/15",
 "stages": [{"name": "grammar", "tier": "grammar", "lines_matched": 133,
             "lines": 229, "coverage": 0.5808}],
 "coverage": 0.5808}
```

Round 15 runs one stage. On `benchmark/docs_corpus.jsonl` (229 lines, 9
documents, 190 expected facts) the grammar matches 133 lines, coverage 0.5808,
with recall 1.0, precision 1.0 and 0 false facts. Coverage is the number the
cascade has to move, and precision and false facts are the guard that stops a
later stage from buying coverage with wrong facts.

## Honest limits

The gate proves the *text*, not the *truth*. A sentence that states something
wrong is still a statement, so the fact is stored with the extractor that
proposed it. LOOM is an exact store of what a document says, not a fact checker.

The gate is also a filter, not an extractor. It cannot read a sentence the
grammar cannot read, so it cannot raise coverage by itself. Coverage moves when
a better parser proposes more candidates, and the gate then decides whether the
store may take them.
