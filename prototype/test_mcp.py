"""MCP server protocol test (subprocess, stdio NDJSON). Run: python3 prototype/test_mcp.py"""
import csv, json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = [sys.executable, os.path.join(ROOT, "prototype", "mcp_server.py")]

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    assert cond, name

class Client:
    def __init__(self, env=None):
        e = dict(os.environ); e.update(env or {})
        self.p = subprocess.Popen(SERVER, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=e)
        self.n = 0
    def send(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n"); self.p.stdin.flush()
    def recv(self):
        line = self.p.stdout.readline()
        assert line, "server closed stdout unexpectedly"
        return json.loads(line)
    def call(self, method, params=None):
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        r = self.recv()
        assert r.get("id") == self.n, f"id mismatch: {r}"
        return r
    def tool(self, name, args):
        return self.call("tools/call", {"name": name, "arguments": args})
    def close(self):
        self.p.stdin.close()
        return self.p.wait(timeout=30)

tmp = tempfile.mkdtemp(prefix="loom_mcp_test_")
csv_path = os.path.join(tmp, "g.csv")
with open(csv_path, "w", newline="") as f:
    w = csv.writer(f)
    w.writerows([["entity", "attribute", "value"],
                 ["Lyon", "capital", "France"], ["Lyon", "population", "520000"],
                 ["Ada Lovelace", "employer", "self-employed"]])
store = os.path.join(tmp, "store")

c = Client()
r = c.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                          "clientInfo": {"name": "loom-test", "version": "0"}})
check("initialize version negotiation", r["result"]["protocolVersion"] == "2025-06-18"
      and r["result"]["serverInfo"]["name"] == "loom")
c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
r = c.call("ping")
check("ping", r["result"] == {})
r = c.call("tools/list")
names = [t["name"] for t in r["result"]["tools"]]
check("tools/list has 20 loom tools",
      len(names) == 20 and "loom_query_text" in names and "loom_merge" in names
      and "loom_compact" in names
      and "loom_add_entity" in names
      and {"loom_alias", "loom_aliases", "loom_explain", "loom_query_texts",
           "loom_who", "loom_update_batch", "loom_ingest_triples",
           "loom_extractors"} <= set(names))
qt = [t for t in r["result"]["tools"] if t["name"] == "loom_query_text"][0]
check("query_text schema requires store+question", qt["inputSchema"]["required"] == ["store_path", "question"])

r = c.tool("loom_ingest_csv", {"csv_path": csv_path, "store_path": store})
sc = r["result"]["structuredContent"]
check("ingest via mcp", sc.get("ok") and sc.get("facts") == 3 and not r["result"]["isError"])
r = c.tool("loom_query_text", {"store_path": store, "question": "What is the population of Lyon?"})
check("query_text population", r["result"]["structuredContent"].get("value") == "520000")
r = c.tool("loom_update", {"store_path": store, "entity": "Lyon", "attribute": "population", "value": "530000"})
check("update via mcp", r["result"]["structuredContent"].get("updated") is True)
r = c.tool("loom_query", {"store_path": store, "entity": "Lyon", "attribute": "population"})
check("update persisted (same server)", r["result"]["structuredContent"].get("value") == "530000")

# round 10: many writes in one MCP call, same counts as the CLI
r = c.tool("loom_update_batch", {"store_path": store, "rows": [
    {"entity": "Lyon", "attribute": "population", "value": "540000"},
    {"entity": "Atlantis", "attribute": "population", "value": "1"}]})
sc = r["result"]["structuredContent"]
check("batch update via mcp writes the known row and skips the unknown entity",
      sc.get("ok") is True and sc.get("updated") == 1 and sc.get("skipped_rows") == 1)
r = c.tool("loom_query", {"store_path": store, "entity": "Lyon", "attribute": "population"})
check("batch update value is visible", r["result"]["structuredContent"].get("value") == "540000")
r = c.tool("loom_query", {"store_path": store, "entity": "Lyon", "attribute": "population", "root": 0})
check("temporal root 0 returns pre-update value", r["result"]["structuredContent"].get("value") == "520000")
r = c.tool("loom_delete", {"store_path": store, "entity": "Lyon", "attribute": "population"})
check("delete via mcp", r["result"]["structuredContent"].get("deleted") is True)
r = c.tool("loom_query", {"store_path": store, "entity": "Lyon", "attribute": "population"})
check("deleted fact -> missing-fact abstention", r["result"]["structuredContent"].get("how") == "missing-fact")
r = c.tool("loom_query", {"store_path": store, "entity": "Lyon", "attribute": "population", "root": 0})
check("old root still returns deleted value", r["result"]["structuredContent"].get("value") == "520000")
r = c.tool("loom_add_entity", {"store_path": store, "name": "New Person"})
check("add_entity via mcp", r["result"]["structuredContent"].get("added") is True)
r = c.tool("loom_update", {"store_path": store, "entity": "New Person", "attribute": "dob", "value": "1990", "create_attribute": True})
check("update creates attribute via mcp", r["result"]["structuredContent"].get("updated") is True)
r = c.tool("loom_query_text", {"store_path": store, "question": "When was New Person born?"})
check("query created dob fact", r["result"]["structuredContent"].get("value") == "1990")
r = c.tool("loom_stats", {"store_path": store})
check("stats via mcp", r["result"]["structuredContent"].get("facts") == 3)

# round 10: create_entity on its own store (a grow rebuilds, so it is reported)
create_store = os.path.join(tmp, "createstore")
c.tool("loom_ingest_csv", {"csv_path": csv_path, "store_path": create_store})
r = c.tool("loom_update_batch", {"store_path": create_store, "create_entity": True, "rows": [
    {"entity": "Atlantis", "attribute": "population", "value": "7"}]})
sc = r["result"]["structuredContent"]
check("batch update with create_entity adds a new entity",
      sc.get("updated") == 1 and sc.get("skipped_rows") == 0)
r = c.tool("loom_query", {"store_path": create_store, "entity": "Atlantis", "attribute": "population"})
check("created entity answers", r["result"]["structuredContent"].get("value") == "7")
r = c.tool("loom_list_stores", {"root": tmp})
check("list_stores finds store", any(s["path"] == store for s in r["result"]["structuredContent"]["stores"]))
r = c.tool("loom_extractors", {})
regs = {e["name"]: e for e in r["result"]["structuredContent"]["extractors"]}
check("extractors tool lists registry", set(regs) == {"grammar", "local", "llm"} and regs["grammar"]["default"] is True)
src_text = os.path.join(tmp, "src.txt")
open(src_text, "w").write("Grace Hopper works at US Navy.\n")
cands_path = os.path.join(tmp, "cands.json")
json.dump([{"entity": "Grace Hopper", "attribute": "employer", "value": "US Navy",
            "quote": "Grace Hopper works at US Navy.", "confidence": 0.9},
           {"entity": "Grace Hopper", "attribute": "employer", "value": "Paris",
            "quote": "Grace Hopper was born in Paris.", "confidence": 0.9}],
          open(cands_path, "w"))
r = c.tool("loom_ingest_triples", {"store_path": store, "text_path": src_text,
                                  "candidates_path": cands_path, "extractor": "grammar"})
sc = r["result"]["structuredContent"]
check("ingest_triples via mcp stores 1 rejects 1", sc.get("stored") == 1 and len(sc.get("rejected", [])) == 1
      and sc["rejected"][0]["reason"] == "quote-not-in-text")
r = c.tool("loom_query", {"store_path": store, "entity": "Grace Hopper", "attribute": "employer"})
check("gated fact queryable via mcp", r["result"]["structuredContent"].get("value") == "US Navy")
r = c.tool("loom_query", {"store_path": store, "entity": "Nobody", "attribute": "capital"})
check("abstention is a successful tool result", r["result"]["structuredContent"].get("answered") is False and not r["result"]["isError"])
r = c.call("tools/call", {"name": "loom_nope", "arguments": {}})
check("unknown tool -> -32602", r["error"]["code"] == -32602)
r = c.call("tools/call", {"name": "loom_who", "arguments": {"store_path": store}})
check("missing arg -> -32602", r["error"]["code"] == -32602)
r = c.call("no/such/method")
check("unknown method -> -32601", r["error"]["code"] == -32601)
r = c.tool("loom_query", {"store_path": os.path.join(tmp, "missing"), "entity": "X", "attribute": "capital"})
check("missing store -> isError tool result", r["result"]["isError"] is True and "error" in r["result"]["structuredContent"])
check("clean exit on stdin close", c.close() == 0)

# root restriction
c2 = Client(env={"LOOM_MCP_ROOT": tmp})
c2.call("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
r = c2.tool("loom_stats", {"store_path": "/etc"})
check("LOOM_MCP_ROOT blocks outside paths", r["result"]["isError"] is True)
check("root-restricted clean exit", c2.close() == 0)
print("ALL MCP TESTS PASSED")
