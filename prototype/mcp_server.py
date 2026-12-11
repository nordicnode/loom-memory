#!/usr/bin/env python3
"""LOOM MCP server (Model Context Protocol, stdio transport, no dependencies).

Speaks newline-delimited JSON-RPC 2.0 on stdin/stdout per the MCP spec
(2025-06-18; also accepts 2025-03-26 / 2024-11-05 at initialize).
stdout is reserved exclusively for protocol messages; logs go to stderr.

Tools (all paths are filesystem paths on the machine running this server):
  loom_ingest_csv    compile a CSV (wikidata_people format or entity,attribute,value) into a store
  loom_ingest_text   extract simple prose facts, then ingest (grammar, or local GLiNER2)
  loom_ingest_triples gate-validated ingest of extractor candidates against source text
  loom_query         exact entity+attribute lookup in a store
  loom_query_text    natural-question lookup (linker + lattice)
  loom_update        persistent single-fact update (path-copying)
  loom_delete         delete a fact (tombstone; old roots still answer)
  loom_explain       version history (provenance) for one fact
  loom_extractors    list registered extractors (installed/default/hints)
  loom_stats         describe a store
  loom_list_stores   list stores under a root directory

Set LOOM_MCP_ROOT (os.pathsep-separated list) to confine all file access to those trees.

Run directly:  python3 prototype/mcp_server.py
Or via CLI:    ./loom mcp
Client config example (Claude Desktop / generic MCP client):
  {"mcpServers": {"loom": {"command": "python3",
                            "args": ["/abs/path/to/faktual/prototype/mcp_server.py"]}}}
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loom_core

SERVER_NAME = "loom"
SERVER_VERSION = "1.0.0"
LATEST_PROTOCOL = "2025-06-18"
SUPPORTED_PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
ROOTS = [r for r in (os.environ.get("LOOM_MCP_ROOT") or "").split(os.pathsep) if r] or None


def log(msg):
    print(f"[loom-mcp] {msg}", file=sys.stderr, flush=True)


class RpcError(Exception):
    def __init__(self, code, message):
        self.code = code; self.message = message


def check_path(p, label="path"):
    if ROOTS:
        rp = os.path.realpath(p)
        ok = any(rp == os.path.realpath(r) or rp.startswith(os.path.realpath(r) + os.sep) for r in ROOTS)
        if not ok:
            raise PermissionError(f"{label} {p!r} is outside LOOM_MCP_ROOT roots {ROOTS!r}")
    return p


def _schema(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _threshold(a):
    t = a.get("threshold")
    return 0.5 if t is None else t


def _ingest_text_tool(a):
    text_path = check_path(a["text_path"], "text_path")
    store = check_path(a["store_path"], "store_path")
    extractor = a.get("extractor") or "grammar"
    if extractor == "grammar":
        return loom_core.ingest_text(text_path, store)
    import loom_extract
    with open(text_path, encoding="utf-8-sig") as f:
        text = f.read()
    candidates = loom_extract.get_extractor(extractor, threshold=_threshold(a)).extract(text)
    return loom_core.ingest_triples(store, text=text, candidates=candidates,
                                    extractor=extractor, threshold=_threshold(a))


def _ingest_triples_tool(a):
    store = check_path(a["store_path"], "store_path")
    with open(check_path(a["text_path"], "text_path"), encoding="utf-8-sig") as f:
        text = f.read()
    return loom_core.ingest_triples(
        store, text=text, candidates=a["candidates"],
        extractor=a.get("extractor") or "grammar", threshold=_threshold(a),
        source=a.get("source"))


def _str(extra=None):
    d = {"type": "string"}
    if extra: d.update(extra)
    return d


TOOLS = {
    "loom_ingest_csv": (
        "Compile a CSV into a LOOM store. Accepts wikidata_people columns "
        "(person,personLabel,birthPlaceLabel,employerLabel,dob) or generic "
        "triples (entity,attribute,value). Returns ingest summary.",
        _schema({"csv_path": _str(), "store_path": _str(),
                 "max_persons": {"type": "integer"}}, ["csv_path", "store_path"]),
        lambda a: loom_core.ingest_csv(
            check_path(a["csv_path"], "csv_path"), check_path(a["store_path"], "store_path"),
            a.get("max_persons")),
    ),
    "loom_ingest_text": (
        "Extract facts from simple prose lines (born in / works at / employed by / "
        "possessive-is / is-a patterns, or 'entity | attribute | value' lines), "
        "then ingest them into a new store. Unmatched lines are counted, not guessed. "
        "With extractor='local' (GLiNER2, optional extra), candidates go through "
        "the gate and merge into an existing store without overwriting proven facts.",
        _schema({"text_path": _str(), "store_path": _str(),
                 "extractor": _str({"description": "'grammar' (default) or 'local'"}),
                 "threshold": {"type": "number", "description": "minimum candidate confidence for non-grammar extractors"}},
                ["text_path", "store_path"]),
        _ingest_text_tool,
    ),
    "loom_ingest_triples": (
        "Gate-validated ingest: store extractor candidates only when each "
        "candidate's quote is verbatim source text containing the entity "
        "and value. Accepted facts never overwrite a different stored "
        "value (conflicts are recorded and mark the fact multi_valued). "
        "Candidates are objects {entity, attribute, value, quote, confidence}.",
        _schema({"store_path": _str(), "text_path": _str(),
                 "candidates": {"type": "array", "items": {"type": "object"}},
                 "extractor": _str({"description": "extractor label recorded in provenance"}),
                 "threshold": {"type": "number"},
                 "source": _str()}, ["store_path", "text_path", "candidates"]),
        _ingest_triples_tool,
    ),
    "loom_query": (
        "Exact lookup in a LOOM store: entity name + attribute name. "
        "Returns {answered, how, entity, attribute, value}; answered=false "
        "means the linker abstained (ambiguous/unknown) -- do not guess.",
        _schema({"store_path": _str(), "entity": _str(), "attribute": _str(),
                 "root": {"type": "integer", "description": "temporal root index (0 = ingest snapshot); omit for latest"}},
                ["store_path", "entity", "attribute"]),
        lambda a: loom_core.query_entity(
            check_path(a["store_path"], "store_path"), a["entity"], a["attribute"], root_index=a.get("root")),
    ),
    "loom_query_text": (
        "Natural-question lookup: links the mentioned entity, parses the "
        "attribute, and reads the exact stored value from the lattice. "
        "Ambiguous entities return answered=false with how='ambiguous'.",
        _schema({"store_path": _str(), "question": _str(),
                 "root": {"type": "integer", "description": "temporal root index; omit for latest"}},
                ["store_path", "question"]),
        lambda a: loom_core.query_text(
            check_path(a["store_path"], "store_path"), a["question"], root_index=a.get("root")),
    ),
    "loom_update": (
        "Persistent single-fact update in a LOOM store (path-copying; old "
        "versions remain valid in-process). Returns the new value and the "
        "number of new lattice nodes created.",
        _schema({"store_path": _str(), "entity": _str(), "attribute": _str(), "value": _str(),
                 "create_entity": {"type": "boolean", "description": "add the entity first if unknown"},
                 "create_attribute": {"type": "boolean", "description": "add the attribute first if unknown"},
                 "source": _str({"description": "provenance source label recorded with the fact"}),
                 "confidence": {"type": "number", "description": "provenance confidence 0..1"}},
                ["store_path", "entity", "attribute", "value"]),
        lambda a: loom_core.update_fact(
            check_path(a["store_path"], "store_path"), a["entity"], a["attribute"], a["value"],
            create_entity=bool(a.get("create_entity")), create_attribute=bool(a.get("create_attribute")),
            source=a.get("source"), confidence=a.get("confidence")),
    ),
    "loom_add_entity": (
        "Append a new entity to a store without recompiling (rebuilds only "
        "when entity-bit capacity is exhausted; duplicates are detected).",
        _schema({"store_path": _str(), "name": _str()}, ["store_path", "name"]),
        lambda a: loom_core.add_entity(check_path(a["store_path"], "store_path"), a["name"]),
    ),
    "loom_add_attribute": (
        "Append a new attribute to a store's schema without recompiling "
        "(rebuilds only when attribute-bit capacity is exhausted).",
        _schema({"store_path": _str(), "attribute": _str()}, ["store_path", "attribute"]),
        lambda a: loom_core.add_attribute(check_path(a["store_path"], "store_path"), a["attribute"]),
    ),
    "loom_merge": (
        "Bulk-merge a CSV of facts into an existing store in one pass "
        "(new entities/attributes appended; rebuild only at bit capacity). "
        "Each merged fact gets a provenance record.",
        _schema({"store_path": _str(), "csv_path": _str(), "source": _str()},
                ["store_path", "csv_path"]),
        lambda a: loom_core.merge_csv(
            check_path(a["store_path"], "store_path"), check_path(a["csv_path"], "csv_path"),
            source=a.get("source")),
    ),
    "loom_delete": (
        "Delete a fact from a LOOM store (tombstone; earlier temporal roots "
        "still return the old value via the root parameter).",
        _schema({"store_path": _str(), "entity": _str(), "attribute": _str()},
                ["store_path", "entity", "attribute"]),
        lambda a: loom_core.delete_fact(
            check_path(a["store_path"], "store_path"), a["entity"], a["attribute"]),
    ),
    "loom_explain": (
        "Version history for one fact from provenance: every update/delete/"
        "merge/ingest-triples version oldest-first, including rejected "
        "conflict values, each with source, confidence and extractor.",
        _schema({"store_path": _str(), "entity": _str(), "attribute": _str()},
                ["store_path", "entity", "attribute"]),
        lambda a: loom_core.explain_fact(
            check_path(a["store_path"], "store_path"), a["entity"], a["attribute"]),
    ),
    "loom_extractors": (
        "List registered text extractors (grammar installed/default, local "
        "GLiNER2 when the [extract] extra is installed, llm declared only) "
        "with install hints.",
        _schema({}, []),
        lambda a: __import__("loom_extract").extractors(),
    ),
    "loom_stats": (
        "Describe a LOOM store: persons, facts, attributes, depth, nodes, bytes/fact.",
        _schema({"store_path": _str()}, ["store_path"]),
        lambda a: loom_core.store_stats(check_path(a["store_path"], "store_path")),
    ),
    "loom_list_stores": (
        "List LOOM stores (directories containing manifest.json) under a root directory.",
        _schema({"root": _str()}, ["root"]),
        lambda a: loom_core.list_stores(check_path(a["root"], "root")),
    ),
}


def tools_list():
    return [{"name": name, "description": desc, "inputSchema": schema}
            for name, (desc, schema, _fn) in TOOLS.items()]


def handle(msg):
    """Dispatch one JSON-RPC message. Returns a response dict or None (notification)."""
    if not isinstance(msg, dict) or "method" not in msg:
        raise RpcError(-32600, "invalid request: missing method")
    method = msg["method"]
    params = msg.get("params") or {}
    mid = msg.get("id")

    if method == "initialize":
        want = params.get("protocolVersion")
        version = want if want in SUPPORTED_PROTOCOLS else LATEST_PROTOCOL
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": ("LOOM is an exact compiled fact store. Create a store with "
                             "loom_ingest_csv/loom_ingest_text, then use loom_query_text for "
                             "natural questions or loom_query for exact entity+attribute lookup. "
                             "When answered=false, do not guess -- the entity was ambiguous or unknown."),
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools_list()}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in TOOLS:
            raise RpcError(-32602, f"unknown tool: {name!r}")
        _desc, schema, fn = TOOLS[name]
        missing = [k for k in schema["required"] if k not in args]
        if missing:
            raise RpcError(-32602, f"tool {name!r} missing required arguments: {missing}")
        try:
            result = fn(args)
            is_error = False
        except (ValueError, FileNotFoundError, PermissionError, RuntimeError) as e:
            result = {"error": str(e)}
            is_error = True
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "structuredContent": result,
            "isError": is_error,
        }}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"resources": []}}
    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"resourceTemplates": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"prompts": []}}
    if method == "logging/setLevel":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if mid is None:
        return None  # unknown notification: ignore per spec tolerance
    raise RpcError(-32601, f"method not found: {method}")


def run():
    log(f"starting (protocol {LATEST_PROTOCOL}, root restriction: {ROOTS or 'none'})")
    out = sys.stdout.buffer
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except Exception:
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "parse error: invalid JSON"}}
            out.write((json.dumps(resp) + "\n").encode("utf-8")); out.flush()
            continue
        try:
            resp = handle(msg)
        except RpcError as e:
            resp = {"jsonrpc": "2.0", "id": msg.get("id"),
                    "error": {"code": e.code, "message": e.message}}
        except Exception as e:  # never crash the transport on one bad message
            log(f"internal error handling {msg.get('method')!r}: {type(e).__name__}: {e}")
            resp = {"jsonrpc": "2.0", "id": msg.get("id"),
                    "error": {"code": -32603, "message": f"internal error: {type(e).__name__}"}}
        if resp is not None:
            out.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            out.flush()
    log("stdin closed; exiting")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
