"""Robustness fuzz: malformed CLI inputs, corrupt stores, parallel updates.
Run: python3 prototype/fuzz_test.py
Contract for every case: exit code in {0,2}, stdout is one JSON object,
and stderr never contains a Python traceback.
"""
import csv, json, os, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = [sys.executable, os.path.join(ROOT, "prototype", "loom_cli.py")]
tmp = tempfile.mkdtemp(prefix="loom_fuzz_")

def run(args):
    r = subprocess.run(CLI + args, capture_output=True, text=True, timeout=120)
    assert r.returncode in (0, 2), f"{args}: rc={r.returncode}\nstdout={r.stdout[:400]}\nstderr={r.stderr[:400]}"
    assert "Traceback" not in r.stderr, f"{args}: traceback leaked:\n{r.stderr[:600]}"
    out = json.loads(r.stdout)
    assert isinstance(out, dict), f"{args}: stdout not a JSON object: {r.stdout[:200]}"
    return r.returncode, out

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    assert cond, name

# seed store
csv_path = os.path.join(tmp, "g.csv")
with open(csv_path, "w", newline="") as f:
    w = csv.writer(f)
    w.writerows([["entity", "attribute", "value"],
                 ["Lyon", "capital", "France"], ["Lyon", "population", "520000"],
                 ["Paris", "capital", "France"]])
store = os.path.join(tmp, "store")
rc, out = run(["ingest", "--csv", csv_path, "--store", store])
check("seed ingest", rc == 0 and out["ok"])

# prose file where no line matches any pattern: must be a clean JSON error
nomatch_txt = os.path.join(tmp, "nomatch.txt")
with open(nomatch_txt, "w") as f:
    f.write("Nothing here matches a pattern.\nStill nothing.\n")

cases = [
    (["query-text", "--store", store, "--question", ""], "empty question"),
    (["query-text", "--store", store, "--question", "x" * 100000], "100k-char question"),
    (["query-text", "--store", store, "--question", "Où est José 🇫🇷 né ?"], "unicode/emoji question"),
    (["query-text", "--store", store, "--question", "What is Lyon's favorite color?"], "unknown attribute question"),
    (["query-text", "--store", store, "--question", "What does Lyon no longer do?"], "negation question"),
    (["query", "--store", store, "--entity", "", "--attr", "capital"], "empty entity"),
    (["query", "--store", store, "--entity", "Lyon", "--attr", ""], "empty attr"),
    (["query", "--store", store, "--entity", "Lyon", "--attr", "population", "--root", "99"], "root out of range"),
    (["query", "--store", store, "--entity", "Lyon", "--attr", "population", "--root", "-1"], "negative root"),
    (["stats", "--store", csv_path], "store path is a file"),
    (["ingest", "--csv", os.path.join(tmp, "missing.csv"), "--store", os.path.join(tmp, "s2")], "missing csv"),
    (["ingest-text", "--text", nomatch_txt, "--store", os.path.join(tmp, "s_nomatch")], "prose with no matching line"),
]
for args, name in cases:
    rc, out = run(args)
    check(f"fuzz: {name} -> rc{rc} json", True)

# empty-entity query is now an abstention, and an unknown attribute keeps the
# single answer shape (rc 0), while a prose file with no facts errors cleanly
rc, out = run(["query", "--store", store, "--entity", "Lyon", "--attr", "shoesize"])
check("unknown attribute -> abstention, no error key",
      rc == 0 and out.get("answered") is False and out.get("how") == "unknown-attribute"
      and "error" not in out)
rc, out = run(["ingest-text", "--text", nomatch_txt, "--store", os.path.join(tmp, "s_nomatch2")])
check("no-matching-prose error reports the counts, no internal error",
      rc == 2 and "no facts matched" in out.get("error", "") and "NameError" not in out.get("error", ""))

# missing-fact semantics on the seed store (Paris has no population fact)
rc, out = run(["query", "--store", store, "--entity", "Paris", "--attr", "population"])
check("missing fact abstains (not fabricated)", out.get("answered") is False and out.get("how") == "missing-fact")
rc, out = run(["query-text", "--store", store, "--question", "What is Lyon's favorite color?"])
check("unknown attr question abstains", out.get("answered") is False)
rc, out = run(["query-text", "--store", store, "--question", "Who does Lyon no longer work for?"])
check("negation abstains", out.get("how") == "negation-unsupported")

# corrupt stores
broken = os.path.join(tmp, "broken")
shutil.copytree(store, broken)
with open(os.path.join(broken, "manifest.json"), "w") as f: f.write("{not json")
rc, out = run(["stats", "--store", broken])
check("corrupt manifest -> json error rc2", rc == 2 and "error" in out)

broken2 = os.path.join(tmp, "broken2")
shutil.copytree(store, broken2)
lp = os.path.join(broken2, "lattice.npz")
data = open(lp, "rb").read()
open(lp, "wb").write(data[: len(data) // 2])
rc, out = run(["query", "--store", broken2, "--entity", "Lyon", "--attr", "capital"])
check("truncated lattice -> json error rc2", rc == 2 and "error" in out and "corrupt" in out["error"])

broken3 = os.path.join(tmp, "broken3")
shutil.copytree(store, broken3)
man = json.load(open(os.path.join(broken3, "manifest.json")))
del man["depth"]
json.dump(man, open(os.path.join(broken3, "manifest.json"), "w"))
rc, out = run(["stats", "--store", broken3])
check("manifest missing field -> json error rc2", rc == 2 and "error" in out)

# garbage binary csv
garbage = os.path.join(tmp, "garbage.csv")
open(garbage, "wb").write(os.urandom(4096))
rc, out = run(["ingest", "--csv", garbage, "--store", os.path.join(tmp, "s3")])
check("garbage csv -> json error rc2", rc == 2 and "error" in out)

# parallel updates: 8 processes x distinct facts on the same store
procs = []
for i in range(8):
    procs.append(subprocess.Popen(
        CLI + ["update", "--store", store, "--entity", "Lyon", "--attr", f"attr{i}", "--value", f"v{i}"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
# attr{i} don't exist yet -> update should error cleanly; use population/capital instead below
for p in procs:
    p.communicate(timeout=120)
rc, out = run(["stats", "--store", store])
check("store intact after parallel unknown-attr updates", rc == 0 and out.get("persons") == 2)

procs = []
jobs = [("Lyon", "population", "111"), ("Paris", "population", "222"),
        ("Lyon", "capital", "France"), ("Paris", "capital", "France")]
# population attr exists only if at least one entity has it (Lyon does); update creates for Paris too.
for ent, at, val in jobs:
    procs.append(subprocess.Popen(
        CLI + ["update", "--store", store, "--entity", ent, "--attr", at, "--value", val],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
for p in procs:
    so, se = p.communicate(timeout=120)
    assert "Traceback" not in se, se[:500]
rc, out = run(["query", "--store", store, "--entity", "Lyon", "--attr", "population"])
check("parallel update Lyon population persisted", out.get("value") == "111")
rc, out = run(["query", "--store", store, "--entity", "Paris", "--attr", "population"])
check("parallel update Paris population persisted", out.get("value") == "222")
rc, out = run(["stats", "--store", store])
check("store loads after parallel updates", rc == 0 and out.get("facts") == 4)

print("ALL FUZZ TESTS PASSED")
