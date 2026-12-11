"""CLI end-to-end regression tests (subprocess, temp stores). Run: python3 prototype/test_cli.py"""
import csv, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
import loom_core
from linkutil import build_csr, normalize, trigrams
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = [sys.executable, os.path.join(ROOT, "prototype", "loom_cli.py")]

def run(*args):
    r = subprocess.run(CLI + list(args), capture_output=True, text=True, timeout=300)
    return r.returncode, json.loads(r.stdout) if r.stdout.strip() else {}

def check(name, cond, detail=None):
    print(("PASS" if cond else "FAIL"), name, "" if cond or detail is None else f":: {detail}")
    assert cond, f"{name} :: {detail}" if detail is not None else name

tmp = tempfile.mkdtemp(prefix="loom_cli_test_")
csv_path = os.path.join(tmp, "g.csv")
with open(csv_path, "w", newline="") as f:
    w = csv.writer(f)
    w.writerows([["entity", "attribute", "value"],
                 ["Lyon", "capital", "France"], ["Lyon", "population", "520000"],
                 ["Ada Lovelace", "employer", "self-employed"],
                 ["Paris", "capital", "France"]])
store = os.path.join(tmp, "store")
rc, out = run("ingest", "--csv", csv_path, "--store", store)
check("generic ingest ok", rc == 0 and out["ok"] and out["facts"] == 4)
rc, out = run("query-text", "--store", store, "--question", "What is the population of Lyon?")
check("generic query-text picks population attr", out.get("value") == "520000" and out.get("attribute") == "population")
rc, out = run("query-text", "--store", store, "--question", "who does lovelace work for?")
check("lowercase surname links + employer attr", out.get("entity") == "Ada Lovelace" and out.get("value") == "self-employed")
rc, out = run("update", "--store", store, "--entity", "Lyon", "--attr", "population", "--value", "530000")
check("cli update ok", rc == 0 and out.get("updated") and out.get("nodes_added", 1) > 0)
rc, out = run("query", "--store", store, "--entity", "Lyon", "--attr", "population")
check("update persists across processes", out.get("value") == "530000")
rc, out = run("query", "--store", store, "--entity", "Nobody", "--attr", "capital")
check("unknown entity abstains exit0", rc == 0 and out.get("answered") is False)
rc, out = run("query", "--store", store, "--entity", "Lyon", "--attr", "bogus")
check("unknown attr abstains as unknown-attribute (not an error)",
      rc == 0 and out.get("answered") is False and out.get("how") == "unknown-attribute")
rc, out = run("stats", "--store", os.path.join(tmp, "missing"))
check("missing store exits 2", rc == 2 and "error" in out)
# BOM csv accepted
bom = os.path.join(tmp, "bom.csv")
with open(bom, "wb") as f: f.write(b"\xef\xbb\xbfentity,attribute,value\nParis,capital,France\n")
rc, out = run("ingest", "--csv", bom, "--store", os.path.join(tmp, "s2"))
check("BOM csv ingests", rc == 0 and out.get("ok"))
# document ingest
doc = os.path.join(tmp, "doc.txt")
with open(doc, "w") as f:
    f.write("Marie Curie was born in Warsaw.\nMarie Curie works at Sorbonne University.\nNo fact here.\n")
rc, out = run("ingest-text", "--text", doc, "--store", os.path.join(tmp, "docstore"))
check("ingest-text extracts + reports unmatched", rc == 0 and out.get("extract", {}).get("facts") == 2 and out.get("extract", {}).get("unmatched") == 1)
rc, out = run("query-text", "--store", os.path.join(tmp, "docstore"), "--question", "Where was Marie Curie born?")
check("docstore query-text answers", out.get("value") == "Warsaw")
# ingest-text regressions (v9 external review): "The population of Lyon..."
# must yield entity Lyon (not "The"); landmark is-a sentences stay unmatched
doc2 = os.path.join(tmp, "doc2.txt")
with open(doc2, "w") as f:
    f.write("The population of Lyon is 520,000.\nThe Eiffel Tower is a famous landmark in Paris.\n")
rc, out = run("ingest-text", "--text", doc2, "--store", os.path.join(tmp, "docstore2"))
check("ingest-text Lyon population clean", rc == 0 and out.get("extract", {}).get("matched") == 1)
row = list(csv.DictReader(open(os.path.join(tmp, "docstore2_extracted.csv"))))
# round 11: a thousands comma is punctuation, so every number is normalised
# ("342,669" -> "342669") for every population form, not just one
check("entity is Lyon not The", row and row[0]["entity"] == "Lyon" and row[0]["value"] == "520000")
# v2-store merge regression (external review): append-path merge into a
# format-2 store must migrate the manifest, not silently lose new entities
v2store = os.path.join(tmp, "v2store")
rc, out = run("ingest", "--csv", csv_path, "--store", v2store)
man = json.load(open(os.path.join(v2store, "manifest.json")))
names = loom_core._store_names(v2store, man)
norms = [normalize(n) for n in names]
with open(os.path.join(v2store, "persons.tsv"), "w", encoding="utf-8") as f:
    for n, nn in zip(names, norms): f.write(f"{n}\t{nn}\n")
ex, tok, tri = defaultdict(list), defaultdict(list), defaultdict(list)
for i, nm in enumerate(norms):
    ex[nm].append(i)
    for t in sorted(set(nm.split())): tok[t].append(i)
    for t in sorted(trigrams(nm)): tri[t].append(i)
def _csr(d):
    v, o, ids = build_csr(d); return {"vocab": v, "offsets": o, "ids": ids}
json.dump({"exact": _csr(ex), "token": _csr(tok), "tri": _csr(tri)},
          open(os.path.join(v2store, "linker.json"), "w"), ensure_ascii=False)
man["format"] = 2; man["persons_file"] = "persons.tsv"; man["linker_file"] = "linker.json"
json.dump(man, open(os.path.join(v2store, "manifest.json"), "w"))
os.remove(os.path.join(v2store, "persons.npz")); os.remove(os.path.join(v2store, "linker.npz"))
merge_csv_path = os.path.join(tmp, "merge2.csv")
with open(merge_csv_path, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"], ["Newbie", "population", "777"]])
rc, out = run("merge", "--store", v2store, "--csv", merge_csv_path)
check("v2 merge append reports success", rc == 0 and out.get("merged") and out.get("rebuilt") is False)
rc, out = run("query", "--store", v2store, "--entity", "Newbie", "--attr", "population")
check("v2 merge: new entity reachable", out.get("value") == "777")
man_after = json.load(open(os.path.join(v2store, "manifest.json")))
check("v2 merge migrates manifest to format 3", man_after.get("format") == 3)
rc, out = run("add-entity", "--store", v2store, "--name", "Second Newbie")
rc2, out2 = run("update", "--store", v2store, "--entity", "Second Newbie", "--attr", "population", "--value", "42")
check("add-entity then update on migrated store", out2.get("updated") is True)
# how-many-people routes to population (v10 paraphrase battery)
rc, out = run("query-text", "--store", store, "--question", "How many people live in Lyon?")
check("how-many-people -> population", out.get("attribute") == "population")
# capacity rebuild flags on update --create-entity (tiny store, ent_bits=1)
tiny_csv = os.path.join(tmp, "tiny.csv")
with open(tiny_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"], ["Alpha", "capital", "X1"], ["Beta", "capital", "X2"]])
tiny = os.path.join(tmp, "tinystore")
run("ingest", "--csv", tiny_csv, "--store", tiny)
rc, out = run("update", "--store", tiny, "--entity", "Gamma", "--attr", "capital", "--value", "X3", "--create-entity")
check("update at capacity flags rebuilt+history_reset", out.get("rebuilt") is True and out.get("history_reset") is True)
rc, out = run("query", "--store", tiny, "--entity", "Gamma", "--attr", "capital")
check("created entity reachable after rebuild", out.get("value") == "X3")
rc, out = run("query", "--store", tiny, "--entity", "Alpha", "--attr", "capital", "--root", "0")
check("facts preserved across rebuild (root0)", out.get("value") == "X1")
# demo fallback to bundled sample when csv missing (pip-installed layout)
rc, out = run("demo", "--csv", os.path.join(tmp, "nonexistent.csv"), "--store", os.path.join(tmp, "demo_fb"))
check("demo falls back to bundled sample", rc == 0 and out.get("source") == "bundled-sample" and len(out.get("demo_answers", [])) == 3)
# ingest hygiene (v11 review): negative dob, attr casing merge, empty rows, padded names
hyg_csv = os.path.join(tmp, "hyg.csv")
with open(hyg_csv, "w", newline="") as f:
    w = csv.writer(f)
    w.writerows([["entity", "attribute", "value"],
                 ["Bob Ancient", "dob", "-44"], ["Old Person", "dob", "1815"],
                 ["Casey", "Employer", "Acme"], ["Casey", "employer", "Globex"],
                 ["", "employer", "GhostInc"], ["  Padded Name  ", "employer", "PaddedCo"]])
hyg_store = os.path.join(tmp, "hygstore")
rc, out = run("ingest", "--csv", hyg_csv, "--store", hyg_store)
check("hygiene ingest ok + skipped counted", rc == 0 and out.get("skipped_rows", 0) >= 1)
rc, out = run("query", "--store", hyg_store, "--entity", "Bob Ancient", "--attr", "dob")
check("negative dob round-trips", out.get("value") == "-44")
rc, upper = run("query", "--store", hyg_store, "--entity", "Casey", "--attr", "Employer")
rc, out = run("query", "--store", hyg_store, "--entity", "Casey", "--attr", "employer")
check("attr casing merged into one multi-valued fact (both spellings abstain)",
      upper.get("how") == "ambiguous" and out.get("how") == "ambiguous"
      and out.get("multi_valued") is True and out.get("answered") is False)
rc, out = run("query", "--store", hyg_store, "--entity", "Padded Name", "--attr", "employer")
check("padded name stored clean", out.get("value") == "PaddedCo" and out.get("entity") == "Padded Name")
bad_csv = os.path.join(tmp, "bad.csv")
open(bad_csv, "w").write("entity,attribute,value\nBob,dob,abc\n")
rc, out = run("ingest", "--csv", bad_csv, "--store", os.path.join(tmp, "badstore"))
check("non-numeric dob -> clean error", rc == 2 and "invalid dob" in out.get("error", ""))
# --- regression round 1 (external review) ---------------------------------
# R1: an attribute the store does not have is "no answer", not an error.
# It must use the same shape as a missing fact, name the attribute, and keep
# the available list inside the answer.
rc, out = run("query", "--store", store, "--entity", "Lyon", "--attr", "shoe_size")
check("R1 unknown attribute abstains with rc 0", rc == 0 and out.get("answered") is False, out)
check("R1 unknown attribute names itself", out.get("how") == "unknown-attribute"
      and out.get("attribute") == "shoe_size", out)
check("R1 unknown attribute lists available attributes",
      "population" in out.get("available", []) and "error" not in out, out)
rc, missing = run("query", "--store", store, "--entity", "Nobody", "--attr", "population")
check("R1 unknown attribute and missing fact share one shape",
      missing.get("answered") is False and {"answered", "how", "attribute"} <= set(out), missing)

# R2: stats reports the ambiguous facts that queries actually abstain on
# (two entities whose names differ only in case).
amb_csv = os.path.join(tmp, "amb.csv")
with open(amb_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"],
                                    ["Foo", "bar", "1"], ["foo", "BAR", "2"]])
amb_store = os.path.join(tmp, "ambstore")
rc, out = run("ingest", "--csv", amb_csv, "--store", amb_store)
check("R2 ingest counts the ambiguous facts", out.get("ambiguous_facts") == 2, out)
rc, out = run("query", "--store", amb_store, "--entity", "Foo", "--attr", "bar")
check("R2 case-variant entities abstain as ambiguous", out.get("how") == "ambiguous", out)
rc, out = run("stats", "--store", amb_store)
check("R2 stats ambiguous_facts matches queries", out.get("ambiguous_facts", 0) >= 1, out)

# R3: provenance reports the root that was read, not the newest root.
prov_csv = os.path.join(tmp, "prov.csv")
with open(prov_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"],
                                    ["nordicnode", "os", "CachyOS"],
                                    ["nordicnode", "editor", "VS Code"]])
prov_store = os.path.join(tmp, "provstore")
run("ingest", "--csv", prov_csv, "--store", prov_store)
run("update", "--store", prov_store, "--entity", "nordicnode", "--attr", "os", "--value", "Arch")
rc, out = run("query", "--store", prov_store, "--entity", "nordicnode", "--attr", "os", "--root", "0")
check("R3 root 0 value + provenance root_index 0",
      out.get("value") == "CachyOS" and (out.get("provenance") or {}).get("root_index") == 0, out)
rc, out = run("query", "--store", prov_store, "--entity", "nordicnode", "--attr", "os")
check("R3 latest value reports the update root",
      out.get("value") == "Arch" and (out.get("provenance") or {}).get("root_index") == 1, out)

# R4: ordinary pasted prose extracts, and unmatched lines are named.
prose = os.path.join(tmp, "notes.txt")
with open(prose, "w") as f:
    f.write("Ada Lovelace was born in 1815.\n"
            "Ada Lovelace worked for Charles Babbage.\n"
            "Charles Babbage was born in 1791.\n"
            "The Analytical Engine was designed by Charles Babbage.\n"
            "Ada Lovelace died in 1852.\n"
            "Alan Turing worked at Bletchley Park.\n"
            "Bletchley Park is in England.\n")
pstore = os.path.join(tmp, "prosestore")
rc, out = run("ingest-text", "--text", prose, "--store", pstore)
check("R4 prose matches all seven sentences", rc == 0 and out.get("extract", {}).get("matched") == 7, out)
for ent, attr, val in [("Ada Lovelace", "dob", "1815"),
                       ("Ada Lovelace", "employer", "Charles Babbage"),
                       ("Charles Babbage", "dob", "1791"),
                       ("Analytical Engine", "designer", "Charles Babbage"),
                       ("Ada Lovelace", "dod", "1852"),
                       ("Alan Turing", "employer", "Bletchley Park"),
                       ("Bletchley Park", "country", "England")]:
    rc, out = run("query", "--store", pstore, "--entity", ent, "--attr", attr)
    check(f"R4 prose fact {ent}/{attr}", out.get("value") == val, out)
doc3 = os.path.join(tmp, "doc3.txt")
with open(doc3, "w") as f:
    f.write("Ada Lovelace was born in 1815.\n"
            "The Eiffel Tower is a famous landmark in Paris.\n"
            "Nothing to see.\n")
rc, out = run("ingest-text", "--text", doc3, "--store", os.path.join(tmp, "docstore3"))
lines = [u.get("text") for u in out.get("extract", {}).get("unmatched_lines", [])]
check("R4 unmatched lines reported with their text",
      out.get("extract", {}).get("matched") == 1
      and "The Eiffel Tower is a famous landmark in Paris." in lines
      and "Nothing to see." in lines, out)

# R5: every CSV row that yields no fact is counted, including blank entity/value.
empty_csv = os.path.join(tmp, "empty.csv")
with open(empty_csv, "w") as f:
    f.write("entity,attribute,value\n\n,,,\nLyon,population,522250\n,population,1\n")
rc, out = run("ingest", "--csv", empty_csv, "--store", os.path.join(tmp, "emptystore"))
check("R5 blank-line CSV: 2 rows counted, 1 fact stored",
      out.get("skipped_rows") == 2 and out.get("facts") == 1, out)
empty_csv2 = os.path.join(tmp, "empty2.csv")
with open(empty_csv2, "w") as f:
    f.write("entity,attribute,value\nLyon,population,1\nParis,capital,\n")
rc, out = run("ingest", "--csv", empty_csv2, "--store", os.path.join(tmp, "emptystore2"))
check("R5 empty value row counted", out.get("skipped_rows") == 1 and out.get("facts") == 1, out)

# R6 (round 2): "X is in Y" must not claim Y is a country. A known country
# keeps country; anything else is stored under the neutral located_in.
isin_doc = os.path.join(tmp, "isin.txt")
with open(isin_doc, "w") as f:
    f.write("The tower is in Paris.\nBletchley Park is in England.\n")
isin_store = os.path.join(tmp, "isinstore")
rc, out = run("ingest-text", "--text", isin_doc, "--store", isin_store)
check("R6 'is in' lines ingest", rc == 0 and out.get("extract", {}).get("matched") == 2, out)
rc, out = run("query", "--store", isin_store, "--entity", "The tower", "--attr", "country")
check("R6 'The tower is in Paris' never answers country", out.get("answered") is not True, out)
rc, out = run("query", "--store", isin_store, "--entity", "The tower", "--attr", "located_in")
check("R6 non-country object stored as located_in", out.get("value") == "Paris", out)
rc, out = run("query", "--store", isin_store, "--entity", "Bletchley Park", "--attr", "country")
check("R6 country object still stored as country", out.get("value") == "England", out)

# R7 (round 2): several values for one fact must never come back as "exact".
mv_csv = os.path.join(tmp, "mv.csv")
with open(mv_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"],
                                    ["Ada Lovelace", "occupation", "mathematician"],
                                    ["Ada Lovelace", "occupation", "writer"]])
mv_store = os.path.join(tmp, "mvstore")
run("ingest", "--csv", mv_csv, "--store", mv_store)
rc, out = run("query", "--store", mv_store, "--entity", "Ada Lovelace", "--attr", "occupation")
check("R7 multi-valued fact abstains as ambiguous",
      rc == 0 and out.get("answered") is False and out.get("how") == "ambiguous", out)
check("R7 multi-valued keeps flag + warning and shows no value",
      out.get("multi_valued") is True and bool(out.get("warning")) and "value" not in out, out)
rc, out = run("query-text", "--store", mv_store, "--question", "What is the occupation of Ada Lovelace?")
check("R7 query-text abstains on a multi-valued fact too",
      out.get("answered") is not True and out.get("how") == "ambiguous", out)
dup_csv = os.path.join(tmp, "dup.csv")
with open(dup_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"],
                                    ["Lyon", "population", "522250"],
                                    ["Lyon", "population", "522250"]])
dup_store = os.path.join(tmp, "dupstore")
run("ingest", "--csv", dup_csv, "--store", dup_store)
rc, out = run("query", "--store", dup_store, "--entity", "Lyon", "--attr", "population")
check("R7 duplicate identical rows stay exact", out.get("how") == "exact" and out.get("value") == "522250", out)

# R8 (round 2): the README says "a CSV of triples", so a plain three-column
# file with no header must work.
nohdr = os.path.join(tmp, "nohdr.csv")
with open(nohdr, "w") as f:
    f.write("Lyon,population,522250\nParis,population,2100000\n")
nohdr_store = os.path.join(tmp, "nohdrstore")
rc, out = run("ingest", "--csv", nohdr, "--store", nohdr_store)
check("R8 headerless triples CSV accepted", rc == 0 and out.get("ok") is True and out.get("facts") == 2, out)
rc, out = run("query", "--store", nohdr_store, "--entity", "Paris", "--attr", "population")
check("R8 headerless values stored", out.get("value") == "2100000", out)
rc, out = run("merge", "--store", nohdr_store, "--csv", nohdr)
check("R8 headerless merge works", rc == 0 and out.get("merged") is True and out.get("facts") == 2, out)

# R9 (round 3): a fuzzy match that is not clearly ahead of a neighbour must
# abstain. "John Smyth" is close to both stored names.
lnk_csv = os.path.join(tmp, "link.csv")
with open(lnk_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"],
                                    ["John Smith", "employer", "Acme"],
                                    ["Jon Smith", "employer", "Globex"],
                                    ["Jane Doe", "employer", "Initech"]])
lnk_store = os.path.join(tmp, "linkstore")
run("ingest", "--csv", lnk_csv, "--store", lnk_store)
rc, out = run("query-text", "--store", lnk_store, "--question", "Who does John Smith work for?")
check("R9 exact name still resolves next to a near-duplicate",
      out.get("value") == "Acme" and out.get("entity") == "John Smith", out)
rc, out = run("query-text", "--store", lnk_store, "--question", "Who does Jon Smith work for?")
check("R9 second near-duplicate resolves to its own fact",
      out.get("value") == "Globex" and out.get("entity") == "Jon Smith", out)
rc, out = run("query-text", "--store", lnk_store, "--question", "Who does John Smyth work for?")
check("R9 one-edit name between two rivals abstains",
      rc == 0 and out.get("answered") is False and out.get("how") == "ambiguous", out)
solo_csv = os.path.join(tmp, "solo.csv")
with open(solo_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerows([["entity", "attribute", "value"],
                                    ["John Smith", "employer", "Acme"]])
solo_store = os.path.join(tmp, "solostore")
run("ingest", "--csv", solo_csv, "--store", solo_store)
rc, out = run("query-text", "--store", solo_store, "--question", "Who does John Smyth work for?")
check("R9 a near-miss with no rival still resolves (fuzzy, flagged)",
      out.get("value") == "Acme" and out.get("fuzzy_link") is True, out)

# R10 (round 3): a written-out date of birth/death is not thrown away.
date_doc = os.path.join(tmp, "dates.txt")
with open(date_doc, "w") as f:
    f.write("Ada Lovelace was born on 10 December 1815.\n"
            "Charles Babbage was born on 1791-12-26.\n"
            "Alan Turing died on 7 June 1954.\n"
            "Marie Curie was born in 1867.\n"
            "Marie Curie was born in Warsaw.\n")
date_store = os.path.join(tmp, "datestore")
rc, out = run("ingest-text", "--text", date_doc, "--store", date_store)
check("R10 all five date/birth lines ingest", rc == 0 and out.get("extract", {}).get("matched") == 5, out)
rc, out = run("query", "--store", date_store, "--entity", "Ada Lovelace", "--attr", "dob")
check("R10 'born on 10 December 1815' answers dob", out.get("value") == "1815", out)
rc, out = run("query", "--store", date_store, "--entity", "Ada Lovelace", "--attr", "birthdate")
check("R10 full date is kept as written", out.get("value") == "10 December 1815", out)
rc, out = run("query", "--store", date_store, "--entity", "Charles Babbage", "--attr", "birthdate")
check("R10 ISO date is kept as written", out.get("value") == "1791-12-26", out)
rc, out = run("query", "--store", date_store, "--entity", "Alan Turing", "--attr", "dod")
check("R10 'died on' keeps the date", out.get("value") == "7 June 1954", out)
rc, out = run("query", "--store", date_store, "--entity", "Marie Curie", "--attr", "dob")
check("R10 'born in 1867' still a dob", out.get("value") == "1867", out)
rc, out = run("query", "--store", date_store, "--entity", "Marie Curie", "--attr", "birthplace")
check("R10 'born in Warsaw' still a birthplace", out.get("value") == "Warsaw", out)

# R11 (round 3): "X is the capital of Y".
cap_doc = os.path.join(tmp, "capitals.txt")
with open(cap_doc, "w") as f:
    f.write("Paris is the capital of France.\nThe capital of Italy is Rome.\n")
cap_store = os.path.join(tmp, "capstore")
rc, out = run("ingest-text", "--text", cap_doc, "--store", cap_store)
check("R11 capital lines ingest", rc == 0 and out.get("extract", {}).get("matched") == 2, out)
rc, out = run("query", "--store", cap_store, "--entity", "Paris", "--attr", "capital_of")
check("R11 'X is the capital of Y' -> X.capital_of = Y", out.get("value") == "France", out)
rc, out = run("query", "--store", cap_store, "--entity", "Italy", "--attr", "capital")
check("R11 'The capital of Y is X' still -> Y.capital = X", out.get("value") == "Rome", out)

# R12 (round 3): one location relation, one attribute name.
loc_doc = os.path.join(tmp, "locations.txt")
with open(loc_doc, "w") as f:
    f.write("The Eiffel Tower is in Paris.\n"
            "The Louvre is located in Paris.\n"
            "The Pyramids are located in Egypt.\n"
            "The Colosseum is situated in Italy.\n"
            "The tower is in Paris.\n")
loc_store = os.path.join(tmp, "locstore")
rc, out = run("ingest-text", "--text", loc_doc, "--store", loc_store)
check("R12 all location lines ingest", rc == 0 and out.get("extract", {}).get("matched") == 5, out)
for ent, attr, val in [("Eiffel Tower", "located_in", "Paris"),
                       ("Louvre", "located_in", "Paris"),
                       ("Pyramids", "country", "Egypt"),
                       ("Colosseum", "country", "Italy"),
                       ("The tower", "located_in", "Paris")]:
    rc, out = run("query", "--store", loc_store, "--entity", ent, "--attr", attr)
    check(f"R12 location fact {ent}/{attr}", out.get("value") == val, out)
rc, out = run("query", "--store", loc_store, "--entity", "The tower", "--attr", "country")
check("R12 a non-country object is never answered as country", out.get("answered") is not True, out)
rc, out = run("query", "--store", loc_store, "--entity", "Louvre", "--attr", "location")
check("R12 no stray 'location' attribute is created",
      out.get("answered") is False and out.get("how") == "unknown-attribute", out)

# R13 (round 4): --pretty is advertised as a global flag, so it must work
# before the command as well as after it.
def run_raw(*args):
    r = subprocess.run(CLI + list(args), capture_output=True, text=True, timeout=300)
    return r.returncode, r.stdout
rc, out = run_raw("--pretty", "stats", "--store", store)
check("R13 --pretty before the command indents JSON", rc == 0 and "\n  " in out, out[:120])
rc, out = run_raw("stats", "--store", store, "--pretty")
check("R13 --pretty after the command indents JSON", rc == 0 and "\n  " in out, out[:120])
rc, out = run_raw("stats", "--store", store)
check("R13 default output stays compact", rc == 0 and "\n" not in out.strip(), out[:120])

# R14 (round 4): the README lists every command the CLI offers.
readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
missing = [c for c in ("merge", "stats", "stores", "bench", "test")
           if ("./loom " + c) not in readme]
check("R14 README documents merge/stats/stores/bench/test", not missing, missing)

# R15 (round 5): one sentence can state two facts. "born in Paris in 1815"
# keeps the place and the year; "died in Paris in 1852" keeps place and year.
two_doc = os.path.join(tmp, "twofacts.txt")
with open(two_doc, "w") as f:
    f.write("Ada Lovelace was born in Paris in 1815.\n"
            "Ada Lovelace died in Paris in 1852.\n"
            "Alan Turing was born in 1815 in London.\n")
two_store = os.path.join(tmp, "twostore")
rc, out = run("ingest-text", "--text", two_doc, "--store", two_store)
check("R15 two-fact sentences ingest", rc == 0 and out.get("extract", {}).get("matched") == 3, out)
rc, out = run("query", "--store", two_store, "--entity", "Ada Lovelace", "--attr", "dob")
check("R15 'born in Paris in 1815' keeps the year", out.get("value") == "1815", out)
rc, out = run("query", "--store", two_store, "--entity", "Ada Lovelace", "--attr", "birthplace")
check("R15 'born in Paris in 1815' keeps the place", out.get("value") == "Paris", out)
rc, out = run("query", "--store", two_store, "--entity", "Ada Lovelace", "--attr", "dod")
check("R15 'died in Paris in 1852' keeps the year", out.get("value") == "1852", out)
rc, out = run("query", "--store", two_store, "--entity", "Ada Lovelace", "--attr", "deathplace")
check("R15 'died in Paris in 1852' keeps the place", out.get("value") == "Paris", out)
rc, out = run("query", "--store", two_store, "--entity", "Alan Turing", "--attr", "dob")
check("R15 'born in 1815 in London' keeps the year", out.get("value") == "1815", out)
rc, out = run("query", "--store", two_store, "--entity", "Alan Turing", "--attr", "birthplace")
check("R15 'born in 1815 in London' keeps the place", out.get("value") == "London", out)
rc, out = run("query", "--store", date_store, "--entity", "Marie Curie", "--attr", "dob")
check("R15 bare 'born in 1867' is still only a year", out.get("value") == "1867", out)

# R16 integration regressions: dob update reports the year (not the
# offset code), negative ISO years round-trip, unmatched prose is a
# clean rc2, and a fact after a sentence-final single letter survives.
rc, out = run("update", "--store", hyg_store, "--entity", "Old Person", "--attr", "dob", "--value", "1816")
check("R16 dob update returns year value", rc == 0 and out.get("value") == "1816", out)
bc_csv = os.path.join(tmp, "bc.csv")
open(bc_csv, "w").write("entity,attribute,value\nBob Ancient,dob,-0044-03-15T00:00:00Z\n")
rc, out = run("ingest", "--csv", bc_csv, "--store", os.path.join(tmp, "bcstore"))
rc, out = run("query", "--store", os.path.join(tmp, "bcstore"), "--entity", "Bob Ancient", "--attr", "dob")
check("R16 negative ISO dob round-trips", out.get("value") == "-44", out)
nothing_doc = os.path.join(tmp, "nothing.txt")
open(nothing_doc, "w").write("Nothing extractable here.\n")
rc, out = run("ingest-text", "--text", nothing_doc, "--store", os.path.join(tmp, "nothingstore"))
check("R16 ingest-text no-facts -> rc2 json error", rc == 2 and "no facts matched" in out.get("error", ""), out)
neg2_doc = os.path.join(tmp, "neg2.txt")
open(neg2_doc, "w").write("Marie Curie never worked for Y. Alan Turing was born in London.\n")
rc, out = run("ingest-text", "--text", neg2_doc, "--store", os.path.join(tmp, "neg2store"))
check("R16 fact after sentence-final initial extracted", rc == 0 and out.get("extract", {}).get("facts") == 1, out)
rc, out = run("query", "--store", os.path.join(tmp, "neg2store"), "--entity", "Alan Turing", "--attr", "birthplace")
check("R16 post-initial fact queryable", out.get("value") == "London", out)
# R16: reversed/fronted grammar phrasings + initials stay whole
pat_doc = os.path.join(tmp, "pat.txt")
open(pat_doc, "w").write("Warsaw is the birthplace of Marie Curie.\n"
                         "Marie Curie joined Sorbonne University in 1906.\n"
                         "Sorbonne University employs Alan Turing.\n"
                         "Martin M. Wattenberg works at Google.\n")
rc, out = run("ingest-text", "--text", pat_doc, "--store", os.path.join(tmp, "patstore"))
check("R16 reversed/fronted patterns ingest", rc == 0 and out.get("extract", {}).get("facts") == 4, out)
rc, out = run("query", "--store", os.path.join(tmp, "patstore"), "--entity", "Martin M. Wattenberg", "--attr", "employer")
check("R16 initialled name stays whole", out.get("value") == "Google", out)

print("ALL CLI TESTS PASSED")
