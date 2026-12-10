"""Round-7 tests: attribute aliases, unknown-attribute suggestions, explain
(history of one fact), batch questions and richer stats. Run:
python3 prototype/test_schema.py
"""
import json, os, subprocess, sys, tempfile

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


tmp = tempfile.mkdtemp(prefix="loom_schema_test_")


def write(name, text):
    p = os.path.join(tmp, name)
    with open(p, "w") as f:
        f.write(text)
    return p


def q(store, ent, attr):
    return run("query", "--store", store, "--entity", ent, "--attr", attr)[1]


def val(store, ent, attr):
    return q(store, ent, attr).get("value")


# S1: one relation, one attribute name. Aliases are registered before the
# store exists, map at ingest, answer at query time and survive every process.
store = os.path.join(tmp, "store")
rc, out = run("alias", "--store", store, "--attribute", "employer",
              "--alias", "works_at", "--alias", "company")
check("S1 alias registers two names", rc == 0 and out.get("ok") is True, out)
csv = write("a.csv", "entity,attribute,value\n"
                     "Ada Lovelace,works_at,Google\n"
                     "Alan Turing,company,Bletchley Park\n"
                     "Charles Babbage,employer,Self\n")
rc, out = run("ingest", "--csv", csv, "--store", store)
check("S1 ingest accepts aliased attributes", rc == 0 and out.get("facts") == 3, out)
check("S1 alias lands on the canonical attribute", val(store, "Ada Lovelace", "employer") == "Google",
      q(store, "Ada Lovelace", "employer"))
check("S1 a second alias lands on the same attribute",
      val(store, "Alan Turing", "employer") == "Bletchley Park", q(store, "Alan Turing", "employer"))
check("S1 a query by the alias answers", val(store, "Ada Lovelace", "works_at") == "Google",
      q(store, "Ada Lovelace", "works_at"))
rc, out = run("aliases", "--store", store)
check("S1 aliases lists the map", out.get("aliases", {}).get("works_at") == "employer"
      and out.get("by_attribute", {}).get("employer") == ["company", "works_at"], out)
rc, st = run("stats", "--store", store)
txt = json.dumps(st)
check("S1 stats shows the canonical name only", "works_at" not in txt and "employer" in txt, st)
check("S1 the alias map lives with the store", os.path.exists(os.path.join(store, "aliases.json")))
rc, out = run("alias", "--store", store, "--attribute", "birthplace", "--alias", "works_at")
check("S1 an alias owned by another attribute is refused", rc == 2 and "error" in out, out)
rc, out = run("update", "--store", store, "--entity", "Ada Lovelace", "--attr", "works_at",
              "--value", "Analytical Engines Ltd")
check("S1 update accepts the alias", rc == 0 and out.get("updated") is True, out)
check("S1 update writes the canonical fact", val(store, "Ada Lovelace", "employer") == "Analytical Engines Ltd",
      q(store, "Ada Lovelace", "employer"))
rc, out = run("query-text", "--store", store, "--question", "Who does Ada Lovelace work for?")
check("S1 query-text still answers after an alias write", out.get("value") == "Analytical Engines Ltd", out)

# S2: an unknown attribute tells the caller which names exist.
g = os.path.join(tmp, "sugg")
run("ingest", "--csv", write("b.csv", "entity,attribute,value\n"
                                     "Ada Lovelace,birthplace,London\nAda Lovelace,employer,Google\n"),
    "--store", g)
r = q(g, "Ada Lovelace", "birthplce")
check("S2 unknown attribute abstains", r.get("answered") is False and r.get("how") == "unknown-attribute", r)
check("S2 abstention suggests the close name", "birthplace" in (r.get("suggestions") or []), r)
check("S2 abstention still lists the known attributes", "employer" in (r.get("available") or []), r)

# S3: the history of one fact.
h = os.path.join(tmp, "hist")
run("ingest", "--csv", write("c.csv", "entity,attribute,value\nParis,population,2100000\n"), "--store", h)
run("update", "--store", h, "--entity", "Paris", "--attr", "population", "--value", "2200000")
rc, out = run("explain", "--store", h, "--entity", "Paris", "--attr", "population")
hist = out.get("history") or []
check("S3 explain gives one entry per write", rc == 0 and len(hist) == 2, out)
check("S3 entries are in order with their values",
      [str(x.get("value")) for x in hist] == ["2100000", "2200000"], hist)
check("S3 entries carry op, root and time",
      [x.get("op") for x in hist] == ["ingest", "update"]
      and all("root_index" in x and "ts" in x for x in hist), hist)
rc, out = run("explain", "--store", h, "--entity", "Nowhere", "--attr", "population")
check("S3 an unknown fact is an empty history, not an error",
      rc == 0 and out.get("history") == [], out)
rc, out = run("explain", "--store", h, "--entity", "Paris", "--attr", "population")
check("S3 explain reports the current value", out.get("current_value") == "2200000", out)

# S4: many questions in one process, in order.
b = os.path.join(tmp, "batch")
run("ingest", "--csv", write("d.csv", "entity,attribute,value\nAda Lovelace,employer,Google\n"
                                     "Lyon,population,522250\nParis,capital_of,France\n"), "--store", b)
qf = write("qs.txt", "Who employs Ada Lovelace?\nWhat is the population of Lyon?\nWhat is the capital of Paris?\n")
rc, out = run("query-text", "--store", b, "--questions", qf)
res = out.get("results") or []
check("S4 batch answers every question in order",
      rc == 0 and len(res) == 3 and "Lovelace" in res[0]["question"] and "Lyon" in res[1]["question"], out)
check("S4 batch agrees with a single query", str(res[1].get("value")) == str(val(b, "Lyon", "population")), res)
rc, out = run("query-text", "--store", b, "--question", "Who employs Ada Lovelace?", "--questions", qf)
check("S4 --question and --questions together is an error", rc == 2 and "error" in out, out)
rc, out = run("query-text", "--store", b)
check("S4 no question at all is an error", rc == 2 and "error" in out, out)

# S5: stats counts facts per attribute.
rc, st = run("stats", "--store", b)
check("S5 by_attribute counts each attribute",
      (st.get("by_attribute") or {}) == {"capital_of": 1, "employer": 1, "population": 1}, st.get("by_attribute"))

# S6: prose. "X is the CEO of Y" is employment, and a miss says why.
p = os.path.join(tmp, "prose")
run("ingest-text", "--text", write("f.txt",
    "Ada Lovelace is the CEO of Analytical Engines.\n"
    "Zzz qqq wibble.\n"
    "Who employs Ada Lovelace?\n"
    "Ada Lovelace never worked for Google.\n"), "--store", p)
check("S6 'is the CEO of' stores the organisation as the employer",
      val(p, "Ada Lovelace", "employer") == "Analytical Engines", q(p, "Ada Lovelace", "employer"))
checks = loom_core.extract_text_facts(
    "Zzz qqq wibble.\nWho employs Ada Lovelace?\nAda Lovelace never worked for Google.\n")[1]
reasons = [u.get("reason") for u in checks["unmatched_lines"]]
check("S6 every unmatched line carries a reason",
      reasons == ["no-pattern", "question", "negated"], reasons)

# S7: the MCP server exposes the same alias and suggestion behaviour.
os.environ["LOOM_MCP_ROOT"] = tmp
sys.path.insert(0, HERE)
import mcp_server


def tool(name, args):
    return mcp_server.TOOLS[name][2](args)


names = set(mcp_server.TOOLS)
check("S7 MCP exposes alias, aliases and explain tools",
      {"loom_alias", "loom_aliases", "loom_explain", "loom_query_texts"} <= names, sorted(names))
res = tool("loom_query", {"store_path": g, "entity": "Ada Lovelace", "attribute": "birthplce"})
check("S7 MCP query returns suggestions", "birthplace" in (res.get("suggestions") or []), res)
res = tool("loom_query", {"store_path": store, "entity": "Ada Lovelace", "attribute": "works_at"})
check("S7 MCP query resolves an alias", res.get("value") == "Analytical Engines Ltd", res)
res = tool("loom_alias", {"store_path": store, "attribute": "birthplace", "aliases": ["born_in"]})
check("S7 MCP alias registers a synonym", res.get("aliases", {}).get("born_in") == "birthplace", res)
res = tool("loom_explain", {"store_path": h, "entity": "Paris", "attribute": "population"})
check("S7 MCP explain returns the history", len(res.get("history") or []) == 2, res)

print("ALL SCHEMA TESTS PASSED")
