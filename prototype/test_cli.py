"""CLI end-to-end regression tests (subprocess, temp stores). Run: python3 prototype/test_cli.py"""
import csv, json, os, subprocess, sys, tempfile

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
print("ALL CLI TESTS PASSED")
