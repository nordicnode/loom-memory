"""Round-9 tests: batch writes in one process, reverse lookup through the value
index, and location questions across any location attribute.
Run: python3 prototype/test_batch.py
"""
import json, os, subprocess, sys, tempfile, time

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


tmp = tempfile.mkdtemp(prefix="loom_batch_test_")


def write(name, text):
    p = os.path.join(tmp, name)
    with open(p, "w") as f:
        f.write(text)
    return p


def q(store, *args):
    return run("query", "--store", store, *args)[1]


# B1: update-batch - many updates, one process, one new root.
store = os.path.join(tmp, "batch")
run("ingest", "--csv", write("s.csv", "entity,attribute,value\n"
                             + "".join("e%d,size,%d\n" % (i, i) for i in range(50))),
    "--store", store)
rows = write("rows.csv", "entity,attribute,value\n"
             + "".join("e%d,size,%d\n" % (i, 5000 + i) for i in range(50)))
t0 = time.time()
rc, r = run("update-batch", "--store", store, "--csv", rows)
elapsed = time.time() - t0
check("B1 update-batch returns ok", rc == 0 and r.get("ok") is True, r)
check("B1 update-batch counts the rows it applied", r.get("updated") == 50, r)
check("B1 update-batch reports no skipped rows", r.get("skipped_rows") == 0, r)
check("B1 every batch value is visible",
      all(str((q(store, "--entity", "e%d" % i, "--attr", "size") or {}).get("value")) == str(5000 + i)
          for i in range(50)), q(store, "--entity", "e0", "--attr", "size"))
check("B1 the batch adds one root", isinstance(r.get("root_index"), int) and r["root_index"] > 0, r)
stats = run("stats", "--store", store)[1]
check("B1 fifty rows take one root, not fifty",
      stats.get("roots") == 2, stats.get("roots"))
check("B1 50 rows stay well under a second per row", elapsed < 3.0, round(elapsed, 2))

# B2: the alias map canonicalises batch rows, like update and merge.
store2 = os.path.join(tmp, "alias")
run("ingest", "--csv", write("a.csv", "entity,attribute,value\nAda Lovelace,employer,Google\n"),
    "--store", store2)
run("alias", "--store", store2, "--attribute", "employer", "--alias", "works_at")
rc, r = run("update-batch", "--store", store2,
            "--csv", write("a2.csv", "entity,attribute,value\nAda Lovelace,works_at,Analytical Engines\n"))
check("B2 an alias row lands on the canonical attribute",
      r.get("updated") == 1 and (q(store2, "--entity", "Ada Lovelace", "--attr", "employer")
                                 or {}).get("value") == "Analytical Engines", r)
r = q(store2, "--attr", "employer", "--value", "Analytical Engines")
check("B2 the reverse lookup sees the batch value", r.get("entities") == ["Ada Lovelace"], r)

# B3: a malformed row is skipped and counted; the good rows still apply.
store3 = os.path.join(tmp, "mixed")
run("ingest", "--csv", write("m.csv", "entity,attribute,value\ne1,size,1\ne2,size,2\ne3,size,3\n"),
    "--store", store3)
rc, r = run("update-batch", "--store", store3,
            "--csv", write("m2.csv", "entity,attribute,value\ne1,size,11\ne2,size,2,3,4\n"
                                      "ghost,size,9\ne3,size,33\n"))
check("B3 a bad row does not stop the batch", rc == 0 and r.get("updated") == 2, r)
check("B3 the skipped rows are counted", r.get("skipped_rows") == 2, r)
check("B3 the good rows are visible",
      (q(store3, "--entity", "e1", "--attr", "size") or {}).get("value") == "11"
      and (q(store3, "--entity", "e3", "--attr", "size") or {}).get("value") == "33", r)
check("B3 a bad row writes nothing",
      (q(store3, "--entity", "e2", "--attr", "size") or {}).get("value") == "2", r)
rc, r = run("update-batch", "--store", store3, "--csv", write("allbad.csv", "nope\nalso,nope\n"))
check("B3 a file with no good row is still a clean answer",
      rc == 0 and r.get("updated") == 0 and r.get("skipped_rows") == 2, r)

# B4: every batch write keeps its own provenance event.
hist = run("explain", "--store", store, "--entity", "e7", "--attr", "size")[1]
check("B4 explain shows the ingest and the batch write",
      [h.get("value") for h in hist.get("history", [])] == ["7", "5007"], hist)

# B5: location questions follow the alias map to every location attribute.
store4 = os.path.join(tmp, "loc")
run("ingest", "--csv", write("l.csv", "entity,attribute,value\nLyon,located_in,France\n"
                                      "Nice,located_in,France\nBerlin,country,Germany\n"),
    "--store", store4)
r = run("query-text", "--store", store4, "--question", "Which cities are in France?")[1]
check("B5 a located_in store answers the location question",
      r.get("entities") == ["Lyon", "Nice"] and r.get("how") == "reverse", r)
check("B5 the answer names the attribute it used", r.get("attribute") == "located_in", r)
r = run("query-text", "--store", store4, "--question", "Which cities are in Germany?")[1]
check("B5 the country attribute still answers", r.get("entities") == ["Berlin"], r)
store5 = os.path.join(tmp, "loc_region")
run("ingest", "--csv", write("r.csv", "entity,attribute,value\nLyon,region,France\nNice,region,France\n"),
    "--store", store5)
r = run("query-text", "--store", store5, "--question", "Which cities are in France?")[1]
check("B5 a region store answers the location question",
      r.get("entities") == ["Lyon", "Nice"], r)
check("B5 the answer names the stored attribute", r.get("attribute") == "region", r)
check("B5 the reverse flag reaches the CLI",
      q(store5, "--attr", "region", "--value", "France").get("entities") == ["Lyon", "Nice"])
store6 = os.path.join(tmp, "loc_alias")
run("ingest", "--csv", write("r2.csv", "entity,attribute,value\nLyon,ortsbezug,France\n"),
    "--store", store6)
run("alias", "--store", store6, "--attribute", "located_in", "--alias", "ortsbezug")
r = run("query-text", "--store", store6, "--question", "Which cities are in France?")[1]
check("B5 a registered alias of located_in answers the question",
      r.get("entities") == ["Lyon"], r)
check("B5 the answer names the alias attribute", r.get("attribute") == "ortsbezug", r)

# B6 (round 10): --create adds unknown entities and attributes first.
store7 = os.path.join(tmp, "create")
run("ingest", "--csv", write("c1.csv", "entity,attribute,value\nLyon,population,1\n"), "--store", store7)
rc, r = run("update-batch", "--store", store7, "--create", "--csv",
            write("c2.csv", "entity,attribute,value\nMarseille,mayor,Benoit Payan\nLyon,population,2\n"))
check("B6 --create adds the entity and the attribute", rc == 0 and r.get("updated") == 2, r)
check("B6 the new fact is readable",
      (q(store7, "--entity", "Marseille", "--attr", "mayor") or {}).get("value") == "Benoit Payan", r)
rc, r = run("update-batch", "--store", store7, "--csv",
            write("c3.csv", "entity,attribute,value\nGhost,mayor,Nobody\n"))
check("B6 without --create an unknown entity is skipped",
      rc == 0 and r.get("updated") == 0 and r.get("skipped_rows") == 1, r)

print("\nall batch checks passed")
