# Prose extraction

`loom ingest-text` reads one statement per line. A line either becomes facts or
is counted as skipped with a reason. Extraction is pattern-based on purpose: a
line that matches nothing is reported, never guessed.

## Relation table

| Sentence | Attribute on which entity | Value |
|---|---|---|
| `X was born in 1815` | `dob` (X) | year |
| `X was born on 10 December 1815` | `dob` (X) and `birthdate` (X) | year, and the date as written |
| `X was born in Paris` | `birthplace` (X) | place |
| `X was born in Paris in 1815` | `birthplace` (X) and `dob` (X) | place and year |
| `X died in 1852` / `died on 7 June 1954` | `dod` (X) | year or date as written |
| `X died in Paris in 1852` | `deathplace` (X) and `dod` (X) | place and year |
| `X works at Y` / `worked for Y` / `employed by Y` | `employer` (X) | Y |
| `X is in Y` / `is located in` / `are situated in` | `country` (X) when Y is a known country, else `located_in` (X) | Y |
| `X stands / sits / lies in Y` / `X is based in Y` | `country`/`located_in` (X) | Y |
| `X, in Y, ...` (a parenthetical place) | `country`/`located_in` (X) | Y |
| `X is the capital of Y` | `capital_of` (X) | Y |
| `The capital of Y is X` | `capital` (Y) | X |
| `X has a population of N` / `The population of X is N` | `population` (X) | N |
| `X was designed by Y` | `designer` (X) | Y |
| `X was written by Y` | `author` (X) | Y |
| `X is the CEO of Y` (also CTO, CFO, COO, founder, president, director, head) | `employer` (X) | Y |
| `The CEO of Y is X` | the role, lowercased (`ceo`), on Y | X |
| `X is a Y` / `X is an Y` | `occupation` (X) | Y |
| `X was founded in 1998` | `founded` (X) | year |
| `X is headquartered in Y` / `has been headquartered in Y since 1994` | `headquarters` (X) | Y |
| `X was born in London and died in Wilmslow` | `birthplace` (X) and `deathplace` (X) | both places |

A location sentence never claims `country` unless the value is a known country
name. When the value is a known country both facts are stored, the country and
the place, so `Lyon is in France` answers `country` and `located_in`.

## Lists in the subject

A subject list expands to one fact per entity. The list must use a comma:

| Line | Stored |
|---|---|
| `Lyon, Nice and Marseille are in France.` | three entities, each with `country` and `located_in` |
| `Barnes and Noble was founded in 1893.` | one entity `Barnes and Noble`, `founded = 1893` |
| `Procter and Gamble is headquartered in Cincinnati.` | one entity, `headquarters = Cincinnati` |

Without a comma, `and` is part of the name. That keeps company names whole. A
name that is itself a list is therefore a miss, not a false fact, and the caller
should use CSV triples for it.

A second clause after `and` keeps the subject of the first clause only when the
words after `and` start with a lower-case word, a verb:
`X was born in London and died in Wilmslow` gives two facts.
`Ada Lovelace and Charles Babbage met in 1833` stays one sentence with no fact.

An appositive is dropped: `Ada Lovelace, a mathematician, worked at Analytical
Engines` stores `Ada Lovelace.employer = Analytical Engines`.

## Hedges

One hedge anywhere in a line and the line stores nothing. The line is counted in
`hedged` and listed in `unmatched_lines` with `reason: "hedged"`.

Hedge words and phrases: `according to`, `reportedly`, `apparently`, `supposedly`,
`allegedly`, `unconfirmed`, `presumably`, `perhaps`, `possibly`, `probably`,
`rumour`, `rumours`, `rumor`, `rumors`, `sources say`, `sources suggest`,
`sources claim`, `some sources`, `it is claimed`, `it is said`, `I think`,
`we believe`, `may have`, `might`, `could`, `seems`, `there may be`.

A hedge beats every other rule, including pronoun resolution: a hedged `She ...`
line stores nothing even with `--resolve-pronouns`.

## Questions, negations and pronouns

Three kinds of line never become a fact:

- a question (`Who worked at Google?`), counted in `questions`;
- a negative claim (`Ada Lovelace did not work at Google`), counted in
  `negations`;
- a bare pronoun subject (`She worked for Microsoft`), counted in `pronouns`.

A pronoun inside a real name still works: `Sheila worked for Microsoft` is
stored.

Every skipped line appears in `extract.unmatched_lines` with a `reason`:
`no-pattern`, `question`, `negated`, `hedged`, `pronoun` or `bad-triple`.

## Pronoun resolution (opt-in)

`--resolve-pronouns` turns on a small, careful rule:

```bash
./loom ingest-text --text notes.txt --store ./s --resolve-pronouns
```

When a sentence starts with he, she, they or it, and the sentence before it in
the **same paragraph** has exactly one subject with a stored fact, the new fact
goes to that subject. `Ada Lovelace was born in London. She worked for Charles
Babbage.` stores `Ada Lovelace.employer = Charles Babbage`.

- The resolved fact is counted in `extract.coref`.
- Its row carries `coref` with the antecedent name.
- Its provenance carries `op: "coref"` and `antecedent`.

Nothing is guessed. A blank line ends the paragraph, so a pronoun after it does
not resolve. A previous sentence with two or more subjects does not resolve.

When it does not resolve, the line is counted in `pronouns`, as before.

The flag is `--resolve-pronouns` on the CLI, `resolve_pronouns` on the MCP tool
`loom_ingest_text`, and a checkbox in the web UI. It is off by default.

## Numbers and dates

- A value that is nothing but digits and separators loses its commas:
  `342,669` is stored as `342669`. A value with any other character is kept as
  written, so a name or a place never changes.
- A trailing `from <year>` or `since <year>` is not part of the value:
  `worked at Princeton University from 1933` stores `Princeton University`.
- A date of birth written out in full gives two facts: the year in `dob` and the
  date as written in `birthdate`.
- A birth year alone gives `dob` only. A place alone gives `birthplace` only.

## Duplicate and multi-valued facts

Two different values for the same entity and attribute make the fact ambiguous.
A query then abstains with `"how": "ambiguous"` and `"multi_valued": true`. LOOM
never shows one of the values as the answer.
