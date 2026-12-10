"""Round-11 tests: harder real sentences (subject lists, appositives, since
clauses, two relations in one sentence) and opt-in pronoun resolution.
Run: python3 prototype/test_hard.py
"""
import csv, json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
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


tmp = tempfile.mkdtemp(prefix="loom_hard_test_")


def doc(name, text):
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def val(store, ent, attr):
    return run("query", "--store", store, "--entity", ent, "--attr", attr)[1].get("value")


# H1: the harder sentences, one store, every stated fact.
HARD = [
    ("Ada Lovelace, a mathematician, worked at Analytical Engines.",
     [("Ada Lovelace", "employer", "Analytical Engines")]),
    ("Lyon, Nice and Marseille are located in France.",
     [("Lyon", "located_in", "France"), ("Nice", "located_in", "France"),
      ("Marseille", "located_in", "France")]),
    ("The CEO of Airbus is Guillaume Faury.", [("Airbus", "ceo", "Guillaume Faury")]),
    ("Acme Corp has been headquartered in Berlin since 1994.",
     [("Acme Corp", "headquarters", "Berlin")]),
    ("Nice has a population of 342,669.", [("Nice", "population", "342669")]),
    ("The Louvre, in Paris, holds the Mona Lisa.", [("Louvre", "located_in", "Paris")]),
    ("Alan Turing was born in London and died in Wilmslow.",
     [("Alan Turing", "birthplace", "London"), ("Alan Turing", "deathplace", "Wilmslow")]),
    ("The Eiffel Tower stands in Paris.", [("Eiffel Tower", "located_in", "Paris")]),
    ("The Eiffel Tower sits in Paris.", [("Eiffel Tower", "located_in", "Paris")]),
    ("Acme Ltd is based in Zurich.", [("Acme Ltd", "located_in", "Zurich")]),
    ("Albert Einstein worked at Princeton University from 1933.",
     [("Albert Einstein", "employer", "Princeton University")]),
    ("The capital of Canada is Ottawa.", [("Canada", "capital", "Ottawa")]),
]
hard_store = os.path.join(tmp, "hard")
rc, out = run("ingest-text", "--text", doc("hard.txt", "\n".join(l for l, _ in HARD) + "\n"),
              "--store", hard_store)
check("H1 the hard sentences ingest", rc == 0 and out.get("facts") > 0, out)
for sent, facts in HARD:
    for ent, attr, want in facts:
        got = val(hard_store, ent, attr)
        check(f"H1 {ent}/{attr} from {sent[:34]!r}", got is not None and want in str(got),
              {"entity": ent, "attribute": attr, "want": want, "got": got})

# H2: a subject list expands; the list never becomes one entity.
check("H2 no list entity is stored",
      run("query", "--store", hard_store, "--entity", "Lyon, Nice and Marseille",
          "--attr", "located_in")[1].get("answered") is not True)
check("H2 the country is stored too, so either question answers",
      val(hard_store, "Lyon", "country") == "France", val(hard_store, "Lyon", "country"))

# H3: numbers normalise, and a role/date tail never joins the value.
rows = list(csv.DictReader(open(os.path.join(hard_store + "_extracted.csv"), encoding="utf-8")))
nice_pop = [r["value"] for r in rows if r["entity"] == "Nice" and r["attribute"] == "population"]
check("H3 a thousands comma is removed", nice_pop == ["342669"], nice_pop)
ein = [r["value"] for r in rows if r["entity"] == "Albert Einstein" and r["attribute"] == "employer"]
check("H3 'from 1933' is not part of the employer", ein == ["Princeton University"], ein)
acme = [r["value"] for r in rows if r["entity"] == "Acme Corp" and r["attribute"] == "headquarters"]
check("H3 'since 1994' is not part of the place", acme == ["Berlin"], acme)

# H4: pronoun resolution is off by default.
coref_doc = doc("coref.txt", "Ada Lovelace was born in London in 1815. She worked for Charles Babbage.\n")
off_store = os.path.join(tmp, "off")
rc, out = run("ingest-text", "--text", coref_doc, "--store", off_store)
check("H4 off by default: no employer fact", val(off_store, "Ada Lovelace", "employer") is None, out)
check("H4 off by default: the line is still counted as a pronoun",
      out.get("extract", {}).get("pronouns") == 1 and out.get("extract", {}).get("coref") == 0,
      out.get("extract"))

# H5: --resolve-pronouns attaches the fact to the one prior subject.
on_store = os.path.join(tmp, "on")
rc, out = run("ingest-text", "--text", coref_doc, "--store", on_store, "--resolve-pronouns")
check("H5 the fact lands on the prior subject",
      val(on_store, "Ada Lovelace", "employer") == "Charles Babbage", out)
check("H5 the resolved fact is counted as coref",
      out.get("extract", {}).get("coref") == 1 and out.get("extract", {}).get("pronouns") == 0,
      out.get("extract"))
prov = run("query", "--store", on_store, "--entity", "Ada Lovelace", "--attr", "employer")[1]
check("H5 provenance says the fact came from a pronoun",
      (prov.get("provenance") or {}).get("op") == "coref"
      and (prov.get("provenance") or {}).get("antecedent") == "Ada Lovelace", prov)
check("H5 no 'She' entity is created", val(on_store, "She", "employer") is None)

# H6: a paragraph break ends resolution; two subjects mean no guess.
para = os.path.join(tmp, "para")
run("ingest-text", "--text", doc("para.txt",
                                 "Ada Lovelace was born in London in 1815.\n\n"
                                 "She worked for Charles Babbage.\n"),
    "--store", para, "--resolve-pronouns")
check("H6 never resolves across a paragraph break", val(para, "Ada Lovelace", "employer") is None)
amb = os.path.join(tmp, "amb")
run("ingest-text", "--text", doc("amb.txt",
                                 "Ada Lovelace and Charles Babbage met in 1833. "
                                 "She worked for the government.\n"),
    "--store", amb, "--resolve-pronouns")
check("H6 two possible subjects means no guess",
      val(amb, "Ada Lovelace", "employer") is None and val(amb, "Charles Babbage", "employer") is None)
hedge = os.path.join(tmp, "hedge")
rc, out = run("ingest-text", "--text", doc("hedge.txt",
                                           "Ada Lovelace was born in London in 1815.\n"
                                           "She reportedly worked at Google.\n"),
              "--store", hedge, "--resolve-pronouns")
check("H6 a hedge wins over coref",
      val(hedge, "Ada Lovelace", "employer") is None and out.get("extract", {}).get("hedged") == 1,
      out.get("extract"))

# H7: the MCP tool takes the same flag.
sys.path.insert(0, os.path.join(HERE, ".."))
mcp_client = subprocess.Popen([sys.executable, os.path.join(HERE, "mcp_server.py")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)


def mcp_call(name, args, mid):
    mcp_client.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": "tools/call",
                                       "params": {"name": name, "arguments": args}}) + "\n")
    mcp_client.stdin.flush()
    return json.loads(mcp_client.stdout.readline())


mcp_call("loom_ingest_text", {"text_path": coref_doc, "store_path": os.path.join(tmp, "mcp_on"),
                              "resolve_pronouns": True}, 1)
check("H7 MCP loom_ingest_text resolves pronouns",
      val(os.path.join(tmp, "mcp_on"), "Ada Lovelace", "employer") == "Charles Babbage")
mcp_call("loom_ingest_text", {"text_path": coref_doc, "store_path": os.path.join(tmp, "mcp_off")}, 2)
check("H7 MCP default keeps the pronoun out",
      val(os.path.join(tmp, "mcp_off"), "Ada Lovelace", "employer") is None)
mcp_client.stdin.close()
check("H7 MCP server exits cleanly", mcp_client.wait(timeout=30) == 0)

# H8: a name with "and" stays one entity; a real list still expands.
and_store = os.path.join(tmp, "and")
rc, out = run("ingest-text", "--text", doc("and.txt",
    "Barnes and Noble was founded in 1893.\n"
    "Procter and Gamble is headquartered in Cincinnati.\n"
    "Lyon, Nice and Marseille are in France.\n"),
    "--store", and_store)
check("H8 'Barnes and Noble' is one entity",
      val(and_store, "Barnes and Noble", "founded") == "1893", out)
check("H8 'Procter and Gamble' is one entity",
      val(and_store, "Procter and Gamble", "headquarters") == "Cincinnati")
check("H8 no half-name entity is stored",
      val(and_store, "Barnes", "founded") is None
      and val(and_store, "Procter", "headquarters") is None)
check("H8 a comma list still expands",
      [val(and_store, c, "located_in") for c in ("Lyon", "Nice", "Marseille")]
      == ["France", "France", "France"],
      [val(and_store, c, "located_in") for c in ("Lyon", "Nice", "Marseille")])

print("\nALL HARD-SENTENCE TESTS PASSED")
