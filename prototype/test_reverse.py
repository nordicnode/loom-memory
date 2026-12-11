"""Round-8 tests: reverse lookup (entities by value), the entity summary and
the reverse question forms. Run: python3 prototype/test_reverse.py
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


tmp = tempfile.mkdtemp(prefix="loom_reverse_test_")


def write(name, text):
    p = os.path.join(tmp, name)
    with open(p, "w") as f:
        f.write(text)
    return p


def q(store, *args):
    return run("query", "--store", store, *args)[1]


# R1: reverse lookup - which entities hold this value.
store = os.path.join(tmp, "rev")
run("ingest", "--csv", write("a.csv", "entity,attribute,value\n"
                            "Ada Lovelace,employer,Google\n"
                            "Alan Turing,employer,Bletchley Park\n"
                            "Marie Curie,employer,Google\n"
                            "Paris,country,France\n"), "--store", store)
r = q(store, "--attr", "employer", "--value", "Google")
check("R1 reverse returns every entity, sorted",
      r.get("answered") is True and r.get("entities") == ["Ada Lovelace", "Marie Curie"], r)
check("R1 reverse echoes the attribute and the stored value",
      r.get("attribute") == "employer" and r.get("value") == "Google", r)
check("R1 reverse is marked with how=reverse", r.get("how") == "reverse", r)
r = q(store, "--attr", "employer", "--value", "google")
check("R1 the value match ignores case", r.get("entities") == ["Ada Lovelace", "Marie Curie"], r)
r = q(store, "--attr", "employer", "--value", "  GOOGLE  ")
check("R1 the value match ignores padding", r.get("entities") == ["Ada Lovelace", "Marie Curie"], r)
rc, r = run("query", "--store", store, "--attr", "employer", "--value", "Nowhere Inc")
check("R1 an unknown value abstains cleanly with rc 0",
      rc == 0 and r.get("answered") is False and r.get("entities") == [], r)
check("R1 an unknown value says why", r.get("how") == "missing-value", r)
r = q(store, "--attr", "works_at", "--value", "Google")
check("R1 an unregistered alias name is not a crash",
      r.get("answered") is False and r.get("entities") == [] and "error" not in r, r)
run("alias", "--store", store, "--attribute", "employer", "--alias", "works_at")
r = q(store, "--attr", "works_at", "--value", "Google")
check("R1 a registered alias answers the reverse query",
      r.get("entities") == ["Ada Lovelace", "Marie Curie"], r)
rc, out = run("query", "--store", store, "--value", "Google")
check("R1 --value without --attr is a clean error", rc == 2 and "error" in out, out)
rc, out = run("query", "--store", store, "--entity", "Ada Lovelace", "--value", "Google")
check("R1 --entity and --value together is a clean error", rc == 2 and "error" in out, out)
rc, out = run("query", "--store", store)
check("R1 no entity and no value is a clean error", rc == 2 and "error" in out, out)

# R2: the same question in prose.
r = run("query-text", "--store", store, "--question", "Who works at Google?")[1]
check("R2 'who works at' answers with the entity list",
      r.get("how") == "reverse" and r.get("entities") == ["Ada Lovelace", "Marie Curie"], r)
r = run("query-text", "--store", store, "--question", "Who is employed by Google?")[1]
check("R2 'who is employed by' answers with the entity list",
      r.get("entities") == ["Ada Lovelace", "Marie Curie"], r)
r = run("query-text", "--store", store, "--question", "Which cities are in France?")[1]
check("R2 'which X are in Y' answers with the entity list", r.get("entities") == ["Paris"], r)
r = run("query-text", "--store", store, "--question", "Who works at Nowhere Inc?")[1]
check("R2 a reverse question with no answer abstains",
      r.get("answered") is False and r.get("entities") == [], r)
run("merge", "--store", store, "--csv", write("b.csv", "entity,attribute,value\n"
                            "Lyon,population,522250\nParis,capital_of,France\n"))
r = run("query-text", "--store", store, "--question", "What is the population of Lyon?")[1]
check("R2 a direct question still answers with one value", r.get("value") == "522250", r)

# R3: `query --entity X` with no --attr gives the whole summary.
r = q(store, "--entity", "Ada Lovelace")
check("R3 an entity summary lists every fact", r.get("answered") is True
      and r.get("facts") == {"employer": "Google"}, r)
check("R3 the summary names the entity", r.get("entity") == "Ada Lovelace", r)
r = q(store, "--entity", "Nobody")
check("R3 an unknown entity abstains instead of erroring", r.get("answered") is False, r)

# R4: one pass over the attribute. A 5000-entity store answers fast.
big = os.path.join(tmp, "big")
rows = "".join(f"Person {i},employer,Company {i % 50}\n" for i in range(5000))
run("ingest", "--csv", write("big.csv", "entity,attribute,value\n" + rows), "--store", big)
t0 = time.time()
r = q(big, "--attr", "employer", "--value", "Company 7")
el5k = time.time() - t0
check("R4 the reverse answer on 5000 entities is complete",
      len(r.get("entities") or []) == 100 and "Person 7" in r["entities"], len(r.get("entities") or []))
check("R4 the reverse answer on 5000 entities is fast", el5k < 2.5, round(el5k, 3))
t0 = time.time()
loom_core.reverse_lookup(big, "employer", "Company 7")
print("TIME reverse 5000 entities:", round(time.time() - t0, 3), "s (process start included:",
      round(el5k, 3), "s)")
r = q(big, "--attr", "employer", "--value", "Company 999")
check("R4 a value nobody holds on a big store abstains",
      r.get("answered") is False and r.get("entities") == [], r)

# R5: the MCP server and the UI expose the same three shapes.
os.environ["LOOM_MCP_ROOT"] = tmp
import mcp_server


def tool(name, args):
    return mcp_server.TOOLS[name][2](args)


res = tool("loom_query", {"store_path": store, "attribute": "employer", "value": "Google"})
check("R5 MCP loom_query answers a reverse lookup",
      res.get("entities") == ["Ada Lovelace", "Marie Curie"], res)
res = tool("loom_query", {"store_path": store, "entity": "Ada Lovelace"})
check("R5 MCP loom_query answers an entity summary", res.get("facts") == {"employer": "Google"}, res)
res = tool("loom_who", {"store_path": store, "attribute": "employer", "value": "google"})
check("R5 MCP loom_who answers a reverse lookup", res.get("entities") == ["Ada Lovelace", "Marie Curie"], res)
res = tool("loom_who", {"store_path": store, "attribute": "employer", "value": "Nobody"})
check("R5 MCP loom_who abstains on an unknown value", res.get("answered") is False, res)

print("ALL REVERSE TESTS PASSED")
