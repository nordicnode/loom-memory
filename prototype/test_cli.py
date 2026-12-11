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

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    assert cond, name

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
check("unknown attr exits 2 with error json", rc == 2 and "error" in out)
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
check("entity is Lyon not The", row and row[0]["entity"] == "Lyon" and row[0]["value"] == "520,000")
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
rc, out = run("query", "--store", hyg_store, "--entity", "Casey", "--attr", "Employer")
v1 = out.get("value")
rc, out = run("query", "--store", hyg_store, "--entity", "Casey", "--attr", "employer")
check("attr casing merged (same answer, multi_valued flagged)", out.get("value") == v1 and out.get("multi_valued") is True)
rc, out = run("query", "--store", hyg_store, "--entity", "Padded Name", "--attr", "employer")
check("padded name stored clean", out.get("value") == "PaddedCo" and out.get("entity") == "Padded Name")
bad_csv = os.path.join(tmp, "bad.csv")
open(bad_csv, "w").write("entity,attribute,value\nBob,dob,abc\n")
rc, out = run("ingest", "--csv", bad_csv, "--store", os.path.join(tmp, "badstore"))
check("non-numeric dob -> clean error", rc == 2 and "invalid dob" in out.get("error", ""))
# dob update must report the year itself, not the offset-encoded code
rc, out = run("update", "--store", hyg_store, "--entity", "Old Person", "--attr", "dob", "--value", "1816")
check("dob update returns year value", rc == 0 and out.get("value") == "1816")
# negative ISO dob round-trips as the full year (not s[:4] = -4)
bc_csv = os.path.join(tmp, "bc.csv")
open(bc_csv, "w").write("entity,attribute,value\nBob Ancient,dob,-0044-03-15T00:00:00Z\n")
rc, out = run("ingest", "--csv", bc_csv, "--store", os.path.join(tmp, "bcstore"))
rc, out = run("query", "--store", os.path.join(tmp, "bcstore"), "--entity", "Bob Ancient", "--attr", "dob")
check("negative ISO dob round-trips", out.get("value") == "-44")
# headerless triple CSV (UI placeholder format)
hl_csv = os.path.join(tmp, "hl.csv")
open(hl_csv, "w").write("Paris,capital,France\n")
rc, out = run("ingest", "--csv", hl_csv, "--store", os.path.join(tmp, "hlstore"))
check("headerless csv ingests", rc == 0 and out.get("facts") == 1)
rc, out = run("query", "--store", os.path.join(tmp, "hlstore"), "--entity", "Paris", "--attr", "capital")
check("headerless csv fact queryable", out.get("value") == "France")
# ingest-text with no extractable facts -> JSON error rc2, not a crash
nothing_doc = os.path.join(tmp, "nothing.txt")
open(nothing_doc, "w").write("Nothing extractable here.\n")
rc, out = run("ingest-text", "--text", nothing_doc, "--store", os.path.join(tmp, "nothingstore"))
check("ingest-text no-facts -> rc2 json error", rc == 2 and "no facts matched" in out.get("error", ""))
# negated prose lines never become facts on the direct ingest-text path
neg_doc = os.path.join(tmp, "neg.txt")
open(neg_doc, "w").write("Marie Curie was born in Warsaw.\nMarie Curie never worked for Sorbonne.\n")
rc, out = run("ingest-text", "--text", neg_doc, "--store", os.path.join(tmp, "negstore"))
check("negated line not extracted", rc == 0 and out.get("extract", {}).get("facts") == 1 and out.get("extract", {}).get("matched") == 1)
# sentence-final single letter must not swallow the next sentence:
# the valid fact after it is still extracted (regression: "Y. Marie"
# was treated as an initial, so the whole line counted as negated)
neg2_doc = os.path.join(tmp, "neg2.txt")
open(neg2_doc, "w").write("Marie Curie never worked for Y. Alan Turing was born in London.\n")
rc, out = run("ingest-text", "--text", neg2_doc, "--store", os.path.join(tmp, "neg2store"))
check("fact after sentence-final initial extracted", rc == 0 and out.get("extract", {}).get("facts") == 1)
rc, out = run("query", "--store", os.path.join(tmp, "neg2store"), "--entity", "Alan Turing", "--attr", "birthplace")
check("post-initial fact queryable", out.get("value") == "London")
print("ALL CLI TESTS PASSED")
