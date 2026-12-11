"""Round-11 tests: harder real sentences (subject lists, appositives, since
clauses, two relations in one sentence) and opt-in pronoun resolution.
Round 13 adds comma-less lists and store compaction.
Round 14 adds markdown blocks, plural-verb company names, the document corpus,
compact --dry-run, the MCP compact tool and the binary name index.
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

# H9: "and" in a subject: a plural verb means a list, a singular verb a name.
list_store = os.path.join(tmp, "lists13")
rc, out = run("ingest-text", "--text", doc("lists13.txt",
    "Lyon and Nice are in France.\n"
    "Paris and Lyon were founded in 1800.\n"
    "Barnes and Noble was founded in 1893.\n"
    "Procter and Gamble is headquartered in Cincinnati.\n"),
    "--store", list_store)
check("H9 'Lyon and Nice are in France' expands to two places",
      val(list_store, "Lyon", "located_in") == "France"
      and val(list_store, "Nice", "located_in") == "France", out)
check("H9 both places answer country=France",
      val(list_store, "Lyon", "country") == "France"
      and val(list_store, "Nice", "country") == "France")
check("H9 'Paris and Lyon were founded in 1800' gives both",
      val(list_store, "Paris", "founded") == "1800"
      and val(list_store, "Lyon", "founded") == "1800")
check("H9 'Barnes and Noble was founded in 1893' stays one name",
      val(list_store, "Barnes and Noble", "founded") == "1893")
check("H9 'Procter and Gamble is headquartered in Cincinnati' stays one name",
      val(list_store, "Procter and Gamble", "headquarters") == "Cincinnati")
check("H9 no list entity is stored",
      val(list_store, "Lyon and Nice", "located_in") is None
      and val(list_store, "Paris and Lyon", "founded") is None)

# H10: compaction keeps the newest versions and drops the rest.
comp_store = os.path.join(tmp, "comp13")
run("ingest", "--csv", doc("comp.csv", "entity,attribute,value\nLyon,population,1\nParis,population,2\n"),
    "--store", comp_store)
for i in range(12):
    run("update", "--store", comp_store, "--entity", "Lyon", "--attr", "population",
        "--value", str(500 + i))
before = run("stats", "--store", comp_store)[1]
check("H10 the store grew one root per update", before.get("roots") == 13, before.get("roots"))
rc, out = run("compact", "--store", comp_store)
check("H10 compact reports ok and its sizes",
      rc == 0 and out.get("ok") is True and isinstance(out.get("bytes_before"), int)
      and isinstance(out.get("bytes_after"), int), out)
check("H10 compact drops the old roots",
      out.get("roots_before") == 13 and out.get("roots_after") == 1
      and out.get("dropped_roots") == 12, out)
check("H10 compaction shrinks the store on disk",
      out.get("bytes_after") < out.get("bytes_before"), out)
check("H10 the newest value survives", val(comp_store, "Lyon", "population") == "511")
check("H10 the other fact survives", val(comp_store, "Paris", "population") == "2")
again = run("compact", "--store", comp_store)[1]
check("H10 a second compaction is a no-op",
      again.get("dropped_roots") == 0 and again.get("bytes_before") == again.get("bytes_after")
      and again.get("roots_after") == 1, again)
keep_store = os.path.join(tmp, "compkeep")
run("ingest", "--csv", doc("compk.csv", "entity,attribute,value\nLyon,population,1\n"),
    "--store", keep_store)
for i in range(8):
    run("update", "--store", keep_store, "--entity", "Lyon", "--attr", "population",
        "--value", str(700 + i))
rc, out = run("compact", "--store", keep_store, "--keep-roots", "3")
check("H10 --keep-roots 3 keeps three versions",
      out.get("roots_after") == 3, out)
check("H10 the newest kept version answers", val(keep_store, "Lyon", "population") == "707")
old = run("query", "--store", keep_store, "--entity", "Lyon", "--attr", "population",
          "--root", "0")[1]
check("H10 the oldest kept version still answers", old.get("value") is not None, old)
tomb_store = os.path.join(tmp, "comptomb")
run("ingest", "--csv", doc("compt.csv", "entity,attribute,value\nLyon,population,1\nParis,population,2\n"),
    "--store", tomb_store)
run("delete", "--store", tomb_store, "--entity", "Lyon", "--attr", "population")
run("compact", "--store", tomb_store)
check("H10 a tombstone stays dead after compaction",
      val(tomb_store, "Lyon", "population") is None
      and val(tomb_store, "Paris", "population") == "2")
rc, out = run("compact", "--store", tomb_store, "--keep-roots", "0")
check("H10 --keep-roots 0 refuses cleanly", rc != 0 and "keep-roots" in str(out), out)
check("H10 a refused compaction leaves the store answerable",
      val(tomb_store, "Paris", "population") == "2")

# H11: a markdown document is read as a document, and the report says what it skipped.
md_store = os.path.join(tmp, "mddoc")
md_doc = doc("cities.md", """# Cities of Europe

## France

Lyon is in France and has a population of 522969.
- Nice is in France.

```python
Madrid = "in Spain"
```

See https://example.com/Europe for more.

| Name | Country |
| --- | --- |
| Bern | Switzerland |
""")
rc, out = run("ingest-text", "--text", md_doc, "--store", md_store)
ex = out.get("extract") or {}
check("H11 a heading is skipped and counted", (ex.get("skipped_kinds") or {}).get("heading") == 2, ex)
check("H11 a code fence, a table row and a URL line are counted",
      ex.get("skipped_blocks") and ex["skipped_blocks"] >= 4
      and (ex.get("skipped_kinds") or {}).get("url") == 1, ex)
check("H11 a bullet line stores its fact", val(md_store, "Nice", "located_in") == "France")
check("H11 a plain paragraph stores its fact", val(md_store, "Lyon", "located_in") == "France")
check("H11 nothing from a fence, a URL or a table is stored",
      val(md_store, "Madrid", "located_in") is None and val(md_store, "Bern", "located_in") is None
      and run("query", "--store", md_store, "--entity", "See")[1].get("answered") is False)

# H12: a company name with a plural verb keeps its name and stores the fact.
co_store = os.path.join(tmp, "companies")
run("ingest-text", "--text", doc("co.txt", "Barnes and Noble are headquartered in New York.\n"
                                        "Procter and Gamble are headquartered in Cincinnati.\n"
                                        "Lyon and Nice are in France.\n"),
    "--store", co_store)
check("H12 a plural-verb company stays one entity",
      val(co_store, "Barnes and Noble", "headquarters") == "New York")
check("H12 the second plural-verb company too",
      val(co_store, "Procter and Gamble", "headquarters") == "Cincinnati")
check("H12 a real list still expands",
      val(co_store, "Lyon", "located_in") == "France" and val(co_store, "Nice", "located_in") == "France")

# H13: the document corpus benchmark reports what it measured.
import bench_docs
bd = bench_docs.run()
check("H13 the corpus is at least 200 lines over 8 documents",
      bd["lines"] >= 200 and bd["documents"] >= 8, bd)
check("H13 recall on stated facts is at least 0.75", bd["recall"] >= 0.75, bd["recall"])
check("H13 no fact is stored where the corpus states none", bd["false_facts"] == 0, bd["false_facts"])

# H14: compact --dry-run reports a real rebuild and changes nothing.
dry_store = os.path.join(tmp, "dry")
run("ingest", "--csv", doc("dry.csv", "entity,attribute,value\nLyon,population,1\n"), "--store", dry_store)
rows = "entity,attribute,value\n" + "".join("Lyon,population,%d\n" % (100 + i) for i in range(5))
run("update-batch", "--store", dry_store, "--csv", doc("dryu.csv", rows))
roots_before = run("stats", "--store", dry_store)[1].get("roots")
rc, out = run("compact", "--store", dry_store, "--dry-run")
check("H14 --dry-run reports the sizes",
      rc == 0 and isinstance(out.get("bytes_before"), int) and isinstance(out.get("bytes_after"), int)
      and out.get("bytes_after") < out.get("bytes_before"), out)
check("H14 --dry-run drops no root from disk",
      run("stats", "--store", dry_store)[1].get("roots") == roots_before, roots_before)

# H15: the MCP server offers loom_compact with the same result shape.
import mcp_server
check("H15 loom_compact is an MCP tool", "loom_compact" in mcp_server.TOOLS)
_desc, schema, fn = mcp_server.TOOLS["loom_compact"]
check("H15 the tool takes store_path, keep_roots and dry_run",
      set(schema["properties"]) >= {"store_path", "keep_roots", "dry_run"}, schema)
mcp_out = fn({"store_path": dry_store, "keep_roots": 1, "dry_run": True})
check("H15 the tool returns the CLI result shape",
      mcp_out.get("ok") is True and "bytes_before" in mcp_out and "dropped_roots" in mcp_out, mcp_out)

# H16: a store above the index threshold keeps binary index files.
import hashlib
import fastidx
big_dir = os.path.join(tmp, "bigidx")
people = {"p%d" % i: {"name": "Person %05d" % i, "dob": {1900 + i % 100}} for i in range(fastidx.LARGE_NAMES + 1)}
loom_core._build_store(people, ["dob"], big_dir)
man = json.load(open(os.path.join(big_dir, "manifest.json")))
check("H16 the manifest keeps the human-readable part only",
      bool(man.get("index")) and "vocab" not in man and man["index"]["n_names"] == len(people), man)
check("H16 names.idx and values.idx are written",
      all(os.path.exists(os.path.join(big_dir, f)) for f in (fastidx.NAME_FILE, fastidx.VALUE_FILE)))
check("H16 the binary index answers an exact name",
      fastidx.lookup(big_dir, "person 00007")[0] == 7)
h1 = hashlib.sha256(open(os.path.join(big_dir, fastidx.NAME_FILE), "rb").read()).hexdigest()
fastidx.write_name_index(big_dir, [p["name"] for p in people.values()])
h2 = hashlib.sha256(open(os.path.join(big_dir, fastidx.NAME_FILE), "rb").read()).hexdigest()
check("H16 the same store writes the same index bytes", h1 == h2)
fast = fastidx.try_query(big_dir, "Person 00007", "dob")
check("H16 the numpy-free path answers that store", fast is not None and fast.get("value") == "1907", fast)
check("H16 the CLI answers it too", val(big_dir, "Person 00007", "dob") == "1907")
check("H16 stats reports the binary index",
      run("stats", "--store", big_dir)[1].get("name_index", {}).get("binary") is True)

print("\nALL HARD-SENTENCE TESTS PASSED")
