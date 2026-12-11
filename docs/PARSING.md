# Parsing prose into LOOM facts

LOOM stores triples (entity, attribute, value). This document describes how
prose gets there: the extractor cascade, the candidate schema, the gate that
validates every candidate against its source text, and the conflict and
provenance rules. The gate is the point: an extractor may be imaginative,
but nothing enters a store unless the source text says it, verbatim.

## The cascade

Extraction runs as a cascade of extractors wired through one gate.

- **grammar** (installed, default): built-in patterns in
  `loom_prose.extract_text_facts` (re-exported by `loom_core`). No
  extra dependencies. Sentence-aware (abbreviation-guarded segment
  splitting, so initials and places like "Washington, D.C." survive)
  and covers the common phrasings: "X was born in Y (in YYYY).",
  "Y is the birthplace of X.", "Born in Y, X …", "X works at/for Y.",
  "X is employed by Y.", "X joined Y in YYYY.", "Y employs X.",
  headquarters/capital/population/founding lines, possessive-is and
  the guarded is-a occupation pattern. Lines that assert nothing —
  negated, hedged (case-aware: a capitalised surname "May" is not a
  hedge), questions, pronoun subjects — produce no facts at all, on
  this direct path as well as behind the gate.
- **local** (optional): GLiNER2 relation extraction on CPU
  (`fastino/gliner2.5-small-v1`), installed with the `[extract]` extra.
  Covers phrasings the patterns miss. Candidates it cannot support are
  still just candidates; the gate decides.
- **llm** (declared only): registered in `loom extractors` as not
  installed; calling it raises a clear "declared only" error. It will
  plug into the same gate when implemented.

`bench-docs` measures the cascade:
`./loom bench-docs [--quick] [--extractor grammar|local]`. The
`--extractor` flag picks the first stage; the remaining stages fill in
behind it, candidates are deduplicated by (entity, value, quote)
keeping the highest-confidence attribute for the pair (extractors
disagreeing with themselves about one relation contribute their best
guess only), then gate-validated. It reports raw grammar and local
recall/precision/facts, plus cascade coverage, gate-passed
recall/precision, false facts, accepted count, and rejections by
reason. The local stage extracts the whole corpus in one batched
model call.

Install the local extractor with:

    pip install "loom-memory[extract]"

That adds `gliner2[local]`; core dependencies stay `[numpy]`. The local
model runs on CPU. Users who want an ONNX export for inference instead of
the PyTorch path can export one with the dev-only
`prototype/export_gliner_onnx.py` (see its docstring); LOOM itself never
imports torch or onnx at runtime.

Typical flows:

    ./loom extractors
    ./loom ingest-text --text notes.txt --store ./docstore                 # grammar (default)
    ./loom ingest-text --text notes.txt --store ./docstore --extractor local --threshold 0.5
    ./loom ingest-triples --text notes.txt --candidates candidates.json --store ./docstore --extractor grammar
    ./loom bench-docs
    ./loom explain --store ./docstore --entity "Marie Curie" --attr birthplace

## Candidate schema

Every extractor returns candidate dicts of this shape. Candidates are
proposals, never facts, until the gate accepts them and they are stored.

| Field | Meaning |
|---|---|
| `entity` | Subject string as it appears in the quote. |
| `attribute` | Predicate; normalised (stripped, lowercased) at ingest. |
| `value` | Object string as it appears in the quote. |
| `quote` | The exact sentence/line the fact was read from; must be a verbatim substring of the source text. |
| `confidence` | Extractor confidence 0..1 (`null` treated as 1.0 by the gate). |
| `extractor` | Producing extractor (`grammar`, `local`, ...); recorded in provenance. |

Pipeline form: `./loom ingest-triples` accepts a candidates JSON file that
is either a list of candidates or `{"candidates": [...]}`.

## Gate

`loom_gate` is pure stdlib and never imports a model. A candidate is
stored only when all checks pass, in this order; the first failure is the
reported reason. Rejected candidates are never repaired.

| Reason | Rule |
|---|---|
| `missing-field` | `entity`, `attribute`, `value`, or `quote` is missing or empty. |
| `quote-not-in-text` | Quote is not an exact substring of the source text. |
| `entity-not-in-quote` | Entity does not appear verbatim inside the quote. |
| `value-not-in-quote` | Value does not appear verbatim inside the quote. |
| `question` | Quote ends with `?`: a question asserts nothing. |
| `negated` | Quote carries negation (`never`, `not`, `no`, `formerly`, `n't`, ...). |
| `hedged` | Quote is hedged (`may`, `might`, `perhaps`, `reportedly`, ...). Case-aware: a capitalised mid-sentence "May" (surname/month) is not a hedge; capitalised adverbs count only sentence-initially. |
| `pronoun` | Entity is a pronoun (`she`, `he`, `it`, ...): the fact has no subject. |
| `unknown-attribute` | Attribute is not in the store's known attributes; detail lists them. |
| `low-confidence` | Confidence below the threshold (default 0.5), or invalid. |

Checks 9–10 apply when the relevant context is known: `unknown-attribute`
only against an existing store's attributes, `low-confidence` against
`--threshold`. Note the ordering consequences: a hedged pronoun line
reports `hedged`, not `pronoun`.

## Conflicts

Accepted facts never overwrite a different stored value.

- Same value: duplicate, skipped (`skipped_duplicates`).
- Different value: conflict. The stored value is unchanged, the key is
  marked ambiguous (`multi_valued: true` on query, returning the first
  sorted value), and the rejected value is recorded in provenance as an
  `ingest-triples-conflict` event with the stored value as
  `previous_value`. `explain` shows it as a version that does not advance
  the stored-value chain. `skipped_conflicts` counts these.

This is what lets a later, noisier extractor run against a proven store
without damaging it: worst case, a fact becomes honestly ambiguous.

## Provenance

Every stored fact records provenance (`provenance.jsonl`, surfaced on
query as `provenance`): `op`, `entity`, `attribute`, `value`,
`previous_value`, `source`, `confidence`, `extractor`, `quote`,
`root_index`, `ts`. `loom stats` aggregates `by_extractor` over live
facts from each fact's latest provenance event (facts whose extractor is
unknown count under `ingest`/`unknown`). `loom explain --store S
--entity E --attr A` prints the version history oldest-first, including
conflict versions, each with its extractor.

## Bench numbers

Measured with `./loom bench-docs` on the deterministic prose corpus
(seed 20261210, built from `data/wikidata_people.csv`):

Full run, grammar-only cascade (400 persons, 694 lines, 772 gold
facts; the grammar stage itself drops negated/hedged/question/
pronoun lines, so the gate had nothing left to reject):

| Stage | recall | precision | facts / accepted |
|---|---|---|---|
| grammar (raw) | 0.9974 | 0.9974 | 772 |
| local (raw) | — | — | `null` (gliner2 not installed in that run) |
| cascade (gate-passed) | 0.9974 | 0.9974 | 772 accepted, 2 false facts |

Cascade coverage 1.0; rejections: none. The 2 false facts are both
the entity `Dr. Dre`, stored under the honorific-stripped name `Dre`
(the same fact, twice) — the only gold/normalised mismatch left.

Quick run (`--quick`, 40 persons, 86 lines, 79 gold facts): grammar
raw recall 1.0 / precision 1.0 (79 facts); cascade coverage 1.0,
recall 1.0, precision 1.0, 0 false facts, 79 accepted.

With gliner2 installed (`pip install "loom-memory[extract]"`;
measured in a CPU venv with `fastino/gliner2.5-small-v1`, full run,
batched extract, 2m20s wall):

| Stage | recall | precision | facts / accepted |
|---|---|---|---|
| local (raw) | 0.8044 | 0.9598 | 647 |
| cascade (gate-passed) | 0.9974 | 0.9923 | 807 accepted, 6 false facts |

Cascade coverage 1.0; rejections: `hedged` 3, `negated` 6,
`pronoun` 3, `question` 3 — the gate catching the local model's
adversarial-line proposals. Per-pair dedup halved the cascade false
facts versus keeping every relation (12 → 6); the remaining 6 are
the 2 `Dr. Dre` normalisation mismatches plus 4 local-only wrong
relations that are verbatim in their quotes (the gate checks
provenance in text, not relation semantics — that remains the
extractor's job). On this template-shaped corpus grammar alone
already saturates recall, so the local stage adds noise here; its
value is on phrasings the patterns miss, which this corpus does not
contain. A per-line (unbatched) local run gave near-identical raw
numbers (0.8005 / 0.9596), confirming the batched path.

Earlier grammar measurements (before the sentence-aware patterns and
asserts-nothing filtering) were coverage 0.457 / recall 0.395 on the
same corpus.

Reproduce anytime with `./loom bench-docs` (full) or
`./loom bench-docs --quick`.
