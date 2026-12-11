"""Web UI server test (in-process server thread + real HTTP). Run: python3 prototype/test_ui.py"""
import json, os, sys, tempfile, threading, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_server

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    assert cond, name

tmp = tempfile.mkdtemp(prefix="loom_ui_test_")
store = os.path.join(tmp, "store")
srv = ui_server.make_server("127.0.0.1", 0, default_store=store)
port = srv.server_address[1]
th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
base = f"http://127.0.0.1:{port}"

def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

status, html = req("GET", "/")
check("index serves UI html", status == 200 and "LOOM" in html and "askInput" in html and store in html)

csv_text = "entity,attribute,value\nMarie Curie,birthplace,Warsaw\nMarie Curie,dob,1867\nMarie Curie,employer,Sorbonne University\n"
status, body = req("POST", "/api/ingest-csv", {"store": store, "csv_text": csv_text})
out = json.loads(body)
check("ingest-csv via UI api", status == 200 and out.get("facts") == 3)

status, body = req("POST", "/api/query-text", {"store": store, "question": "When was Marie Curie born?"})
out = json.loads(body)
check("query-text dob", out.get("value") == "1867" and out.get("answered") is True)

status, body = req("POST", "/api/query-text", {"store": store, "question": "Where was Marie Curie born?"})
check("query-text birthplace", json.loads(body).get("value") == "Warsaw")

status, body = req("POST", "/api/ingest-text", {"store": os.path.join(tmp, "docs"),
    "text": "Alan Turing was born in London.\nAlan Turing works at Bletchley Park.\nUnmatched line here.\n"})
out = json.loads(body)
check("ingest-text via UI api", status == 200 and out.get("extract", {}).get("matched") == 2)

# round 11: the UI passes the pronoun-resolution flag through to the extractor
ui_coref_store = os.path.join(tmp, "uidocs")
status, body = req("POST", "/api/ingest-text", {"store": ui_coref_store,
    "text": "Ada Lovelace was born in London in 1815. She worked for Charles Babbage.\n",
    "resolve_pronouns": True})
out = json.loads(body)
check("UI ingest-text passes resolve_pronouns through",
      status == 200 and out.get("extract", {}).get("coref") == 1)
status, body = req("POST", "/api/query", {"store": ui_coref_store, "entity": "Ada Lovelace",
                                           "attribute": "employer"})
check("UI coref fact is readable", json.loads(body).get("value") == "Charles Babbage")

status, body = req("POST", "/api/query", {"store": os.path.join(tmp, "docs"), "entity": "Alan Turing", "attribute": "employer"})
check("exact query after text ingest", json.loads(body).get("value") == "Bletchley Park")

# adding facts to an existing library must merge, not replace it
status, body = req("POST", "/api/ingest-text", {"store": store,
    "text": "Alan Turing was born in London.\n"})
check("ingest-text into existing store merges", status == 200 and json.loads(body).get("merged") is True)
status, body = req("POST", "/api/query-text", {"store": store, "question": "Where was Marie Curie born?"})
check("pre-existing fact survives UI add-facts merge", json.loads(body).get("value") == "Warsaw")
status, body = req("POST", "/api/query", {"store": store, "entity": "Alan Turing", "attribute": "birthplace"})
check("merged-in fact queryable", json.loads(body).get("value") == "London")

# headerless triple CSV (the UI placeholder example format)
hl_store = os.path.join(tmp, "hlstore")
status, body = req("POST", "/api/ingest-csv", {"store": hl_store, "csv_text": "Paris,capital,France\nLyon,capital,France\n"})
check("headerless csv via UI api", status == 200 and json.loads(body).get("facts") == 2)
status, body = req("POST", "/api/query", {"store": hl_store, "entity": "Paris", "attribute": "capital"})
check("headerless csv fact queryable", json.loads(body).get("value") == "France")

status, body = req("POST", "/api/update", {"store": store, "entity": "Marie Curie", "attribute": "employer", "value": "Paris University"})
check("update via UI api", json.loads(body).get("updated") is True)
status, body = req("POST", "/api/delete", {"store": store, "entity": "Marie Curie", "attribute": "employer"})
check("delete via UI api", json.loads(body).get("deleted") is True)
status, body = req("POST", "/api/query", {"store": store, "entity": "Marie Curie", "attribute": "employer"})
check("deleted fact abstains missing-fact", json.loads(body).get("how") == "missing-fact")

status, body = req("GET", "/api/stats?store=" + store)
# 3 original Marie Curie facts + 1 merged Alan Turing fact - 1 deleted
# employer tombstone (n_facts tracks live facts)
check("stats endpoint", status == 200 and json.loads(body).get("facts") == 3)

status, body = req("POST", "/api/query-text", {"store": "/etc", "question": "x"})
check("path outside roots -> 403", status == 403)

# XSS guard (round 4): the API returns stored text as plain data, and the
# answer renderer puts every stored string through esc() before innerHTML.
xss_csv = ('entity,attribute,value\n'
           '"<script>alert(1)</script>",note,"<img src=x onerror=alert(2)>"\n')
status, body = req("POST", "/api/ingest-csv", {"store": store, "csv_text": xss_csv})
check("markup payload ingests as data", status == 200)
status, body = req("POST", "/api/query", {"store": store,
    "entity": "<script>alert(1)</script>", "attribute": "note"})
check("api returns the stored value verbatim",
      json.loads(body).get("value") == "<img src=x onerror=alert(2)>")
for frag in ["function esc(s)", "${esc(r.value)}", "${esc(r.entity)}",
             "${esc(r.attribute)}", "esc(r.warning)"]:
    check(f"renderer escapes {frag}", frag in html)
check("esc() escapes the five HTML characters",
      all(s in html for s in ['"&":"&amp;"', '"<":"&lt;"', '">":"&gt;"',
                                "&quot;", "&#39;"]))

status, body = req("GET", "/api/health")
check("health endpoint", status == 200 and json.loads(body).get("ok") is True)

srv.shutdown()
print("ALL UI TESTS PASSED")
