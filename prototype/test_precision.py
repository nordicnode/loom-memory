"""Round-6 precision tests: a negated sentence and a question line must never
be stored as a fact. Run: python3 prototype/test_precision.py

Kept in its own file so the CLI suite (test_cli.py) keeps one block per round.
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import loom_core

CLI = [sys.executable, os.path.join(HERE, "loom_cli.py")]


def run(*args):
    r = subprocess.run(CLI + list(args), capture_output=True, text=True, timeout=300)
    out = {}
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            out = json.loads(line)
            break
        except Exception:
            continue
    return r.returncode, out


def check(name, cond, detail=None):
    print(("PASS" if cond else "FAIL"), name, "" if cond or detail is None else f":: {detail}")
    assert cond, f"{name} :: {detail}" if detail is not None else name


tmp = tempfile.mkdtemp(prefix="loom_precision_test_")


def doc(name, text):
    p = os.path.join(tmp, name)
    with open(p, "w") as f:
        f.write(text)
    return p


def q(store, ent, attr):
    return run("query", "--store", store, "--entity", ent, "--attr", attr)[1]


def val(store, ent, attr):
    return q(store, ent, attr).get("value")


# P1: "did not", "never", "was not" and "is not" are not facts. The sentence
# is skipped and counted, never stored with its meaning reversed.
neg_doc = doc("neg.txt",
              "Ada Lovelace did not work at Google.\n"
              "Alan Turing never worked for Microsoft.\n"
              "Marie Curie was not born in Warsaw.\n"
              "Paris is not the capital of France.\n"
              "Lyon does not have a population of 500000.\n"
              "Lyon's population is not 500000.\n")
neg_store = os.path.join(tmp, "negstore")
rc, out = run("ingest-text", "--text", neg_doc, "--store", neg_store)
ex = out.get("extract", {})
check("P1 a file of negative claims stores no fact", rc == 0 and out.get("facts") == 0, out)
check("P1 every negative line is counted as a negation",
      ex.get("negations") == 6 and ex.get("unmatched") == 6, ex)
check("P1 negative lines are listed with their reason",
      [u.get("reason") for u in ex.get("unmatched_lines", [])] == ["negated"] * 6, ex)
for ent, attr in [("Ada Lovelace", "employer"), ("Alan Turing", "employer"),
                  ("Marie Curie", "birthplace"), ("Paris", "capital_of"),
                  ("Lyon", "population")]:
    check(f"P1 no negated fact for {ent}/{attr}", val(neg_store, ent, attr) is None,
          q(neg_store, ent, attr))

# P2: a positive claim beside a negative one in the same line still lands.
mixed_doc = doc("mixed.txt",
                "Ada Lovelace did not work at Google. Ada Lovelace worked for Charles Babbage.\n"
                "Marie Curie was not born in Warsaw.\n"
                "Marie Curie was born in Paris.\n")
mixed_store = os.path.join(tmp, "mixedstore")
rc, out = run("ingest-text", "--text", mixed_doc, "--store", mixed_store)
ex = out.get("extract", {})
check("P2 mixed line keeps the positive sentence only",
      rc == 0 and ex.get("matched") == 2 and ex.get("negations") == 2, ex)
check("P2 the stored employer is the positive value",
      val(mixed_store, "Ada Lovelace", "employer") == "Charles Babbage",
      q(mixed_store, "Ada Lovelace", "employer"))
check("P2 the stored birthplace is the positive value",
      val(mixed_store, "Marie Curie", "birthplace") == "Paris",
      q(mixed_store, "Marie Curie", "birthplace"))

# P3: a line that ends in "?" is a question, not a fact.
q_doc = doc("qst.txt",
            "Who was born in Paris?\n"
            "What is the population of Lyon?\n"
            "When was Ada Lovelace born?\n")
q_store = os.path.join(tmp, "qststore")
rc, out = run("ingest-text", "--text", q_doc, "--store", q_store)
ex = out.get("extract", {})
check("P3 a file of questions ingests nothing",
      rc == 0 and out.get("facts") == 0 and ex.get("questions") == 3, out)
check("P3 question lines are listed as questions",
      [u.get("reason") for u in ex.get("unmatched_lines", [])] == ["question"] * 3, ex)
check("P3 no 'Who' entity is created", val(q_store, "Who", "birthplace") is None,
      q(q_store, "Who", "birthplace"))

# P4: the cleaner never keeps a question mark in a value.
check("P4 a trailing '?' is stripped from a value",
      loom_core._clean_value("Paris?") == "Paris", loom_core._clean_value("Paris?"))
check("P4 a trailing '?!' is stripped from a value",
      loom_core._clean_value("Paris ?!") == "Paris", loom_core._clean_value("Paris ?!"))
check("P4 a question sentence never matches a fact pattern",
      loom_core._match_sentence("Ada Lovelace worked at Google?") is None)

# P6 (round 10): a hedged claim is not a fact, and no hedge word becomes an entity.
HEDGES = [
    "According to rumours, Ada Lovelace worked at Google.",
    "Alan Turing may have lived in Cambridge.",
    "Marie Curie is reportedly the CEO of Curie Labs.",
    "Some sources say Paris has a population of 3000000.",
    "It is claimed that Berlin is the capital of Austria.",
    "Rumour says the Eiffel Tower is located in Lyon.",
    "Perhaps Lyon has a population of 999999.",
    "Apparently Acme Corp was founded in 1800.",
    "I think Marie Curie was born in Krakow.",
    "Sources suggest Alan Turing worked at Google.",
    "There may be a chance that Paris is the capital of Italy.",
    "Supposedly the Louvre is in Nice.",
    "Possibly Nice is in Italy.",
    "Acme Corp might be headquartered in Paris.",
    "It is said that Lyon has a population of 1.",
    "Allegedly Acme Corp was founded in 1700.",
    "Google is presumably in Zurich.",
    "Unconfirmed reports put Berlin in Austria.",
]
hedge_doc = doc("hedge.txt", "\n".join(HEDGES) + "\n")
hedge_store = os.path.join(tmp, "hedgestore")
rc, out = run("ingest-text", "--text", hedge_doc, "--store", hedge_store)
ex = out.get("extract", {})
check("P6 a file of hedged claims stores no fact", rc == 0 and out.get("facts") == 0, out)
check("P6 every hedged line is counted as hedged", ex.get("hedged") == len(HEDGES), ex)
check("P6 hedged lines are listed with their reason",
      [u.get("reason") for u in ex.get("unmatched_lines", [])] == ["hedged"] * len(HEDGES), ex)
for bad_ent in ("Some", "Perhaps Lyon", "Apparently Acme Corp", "Rumour", "It"):
    r = q(hedge_store, bad_ent, "population") or q(hedge_store, bad_ent, "employer") or {}
    check(f"P6 no hedge word became an entity ({bad_ent})", r.get("answered") is not True, r)

# P7 (round 10): a bare pronoun subject is skipped and said so; a name is not a pronoun.
PRONOUN_LINES = ["She worked for Microsoft.", "He was born in London in 1900.",
                 "It was founded in 1990.", "She has a population of 123456."]
pron_doc = doc("pron.txt", "\n".join(PRONOUN_LINES) + "\n")
pron_store = os.path.join(tmp, "pronstore")
rc, out = run("ingest-text", "--text", pron_doc, "--store", pron_store)
ex = out.get("extract", {})
check("P7 pronoun subjects store no fact", rc == 0 and out.get("facts") == 0, out)
check("P7 pronoun subjects are counted", ex.get("pronouns") == 4, ex)
check("P7 a pronoun line is listed with reason pronoun",
      "pronoun" in [u.get("reason") for u in ex.get("unmatched_lines", [])], ex)
check("P7 no pronoun became an entity",
      (q(pron_store, "She", "employer") or {}).get("answered") is not True)
name_doc = doc("names2.txt", "Sheila worked for Microsoft.\nIta was founded in 1990.\n")
name_store = os.path.join(tmp, "namestore")
run("ingest-text", "--text", name_doc, "--store", name_store)
check("P7 a pronoun inside a real name still stores",
      val(name_store, "Sheila", "employer") == "Microsoft"
      and val(name_store, "Ita", "founded") == "1990",
      {"sheila": q(name_store, "Sheila", "employer"), "ita": q(name_store, "Ita", "founded")})

# P5: the honest error for prose that matches nothing is unchanged.
nothing = doc("nothing.txt", "Nothing here matches a pattern.\nStill nothing.\n")
rc, out = run("ingest-text", "--text", nothing, "--store", os.path.join(tmp, "nostore"))
check("P5 unmatched prose is still a clean error with the counts",
      rc == 2 and "no facts matched" in out.get("error", ""), out)

print("ALL PRECISION TESTS PASSED")
