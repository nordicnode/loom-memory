#!/usr/bin/env python3
"""LOOM MCP server (Model Context Protocol, stdio transport, no dependencies).

Speaks newline-delimited JSON-RPC 2.0 on stdin/stdout per the MCP spec
(2025-06-18; also accepts 2025-03-26 / 2024-11-05 at initialize).
stdout is reserved exclusively for protocol messages; logs go to stderr.

Tools (all paths are filesystem paths on the machine running this server):
  loom_ingest_csv    compile a CSV (wikidata_people format or entity,attribute,value) into a store
  loom_ingest_text   extract simple prose facts, then ingest (grammar or local extractors)
  loom_ingest_triples store proposed facts only when the source text proves them (gate)
  loom_extractors    list registered extractors (installed/default/install hints)
  loom_query         lookup by entity (+attribute), by entity alone, or by attribute + value (reverse)
  loom_who           reverse lookup: every entity holding one value (alias-aware)
  loom_query_text    natural-question lookup (linker + lattice)
  loom_query_texts   answer a list of natural questions in one call
  loom_update        persistent single-fact update (path-copying)
  loom_update_batch  many updates in one call (rows or a CSV), same counts as the CLI
  loom_compact       drop old roots (or dry_run to measure first)
  loom_alias         register attribute aliases (one relation, one name)
  loom_aliases       list the attribute aliases of a store
  loom_explain       history of one fact (ingest/update/delete, oldest first)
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
import loom_schema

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


def _str(extra=None):
    d = {"type": "string"}
    if extra: d.update(extra)
    return d


def _update_batch_tool(store, a):
    """Many updates in one call: inline `rows` are written to a temp CSV and
    handed to the same batch path the CLI uses, so the counts are identical."""
    rows = a.get("rows") or []
    path = a.get("csv_path")
    tmp = None
    if rows:
        import csv as _csv, tempfile
        fd, tmp = tempfile.mkstemp(suffix=".csv", prefix="loom_batch_")
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            w = _csv.writer(f)
            w.writerow(["entity", "attribute", "value"])
            for r in rows:
                w.writerow([r.get("entity", ""), r.get("attribute", ""), r.get("value", "")])
        path = tmp
    elif path:
        check_path(path, "csv_path")
    if not path:
        raise ValueError("give rows: [{entity, attribute, value}], or csv_path")
    try:
        return loom_schema.update_batch(store, path, source=a.get("source"),
                                        create_entity=bool(a.get("create_entity")),
                                        create_attribute=bool(a.get("create_attribute")))
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


TOOLS = {
    "loom_ingest_csv": (
        "Compile a CSV into a LOOM store. Accepts wikidata_people columns "
        "(person,personLabel,birthPlaceLabel,employerLabel,dob) or generic "
        "triples (entity,attribute,value), with or without a header row. "
        "Returns ingest summary.",
        _schema({"csv_path": _str(), "store_path": _str(),
                 "max_persons": {"type": "integer"},
                 "extractor": _str({"description": "extractor that proposed the facts (default grammar)"})},
                ["csv_path", "store_path"]),
        lambda a: loom_core.ingest_csv(
            check_path(a["csv_path"], "csv_path"), check_path(a["store_path"], "store_path"),
            a.get("max_persons"), extractor=a.get("extractor") or "grammar"),
    ),
    "loom_ingest_text": (
        "Extract facts from simple prose lines (born in / works at / employed by / "
        "possessive-is / is-a patterns, or 'entity | attribute | value' lines), "
        "then ingest them into a new store. Unmatched lines are counted, not guessed. "
        "Set resolve_pronouns to attach he/she/they/it to the one subject of the "
        "sentence before it in the same paragraph (off by default).",
        _schema({"text_path": _str(), "store_path": _str(),
                 "resolve_pronouns": {"type": "boolean",
                                     "description": "resolve he/she/they/it to the prior sentence's subject"},
                 "extractor": _str({"description": "extractor that reads the text (default grammar)"}),
                 "min_confidence": {"type": "number",
                                    "description": "local extractor: reject candidates below this confidence (default 0.6)"}},
                ["text_path", "store_path"]),
        lambda a: loom_core.ingest_text(
            check_path(a["text_path"], "text_path"), check_path(a["store_path"], "store_path"),
            resolve_pronouns=bool(a.get("resolve_pronouns")),
            extractor=a.get("extractor") or "grammar",
            min_confidence=a.get("min_confidence") if a.get("min_confidence") is not None else 0.6),
    ),
    "loom_ingest_triples": (
        "Store proposed facts only when the source text proves them: each "
        "candidate {entity, attribute, value, quote, confidence?} must have "
        "its quote verbatim in the text file, entity and value inside the "
        "quote, and no negation/hedge/question/pronoun. A candidate that "
        "contradicts a stored value never overwrites it.",
        _schema({"text_path": _str(), "candidates_path": _str(), "store_path": _str(),
                 "create_attribute": {"type": "boolean",
                                      "description": "add an attribute the store does not know instead of rejecting it"},
                 "extractor": _str({"description": "extractor that proposed the candidates (default grammar)"}),
                 "min_confidence": {"type": "number", "description": "reject candidates below this confidence (default 0.6)"}},
                ["text_path", "candidates_path", "store_path"]),
        lambda a: loom_core.ingest_triples(
            check_path(a["text_path"], "text_path"),
            check_path(a["candidates_path"], "candidates_path"),
            check_path(a["store_path"], "store_path"),
            create_attribute=bool(a.get("create_attribute")),
            extractor=a.get("extractor") or "grammar",
            min_confidence=a.get("min_confidence") if a.get("min_confidence") is not None else 0.6),
    ),
    "loom_extractors": (
        "List the registered extractors: which exist, which are installed, "
        "the default, and install hints for the rest.",
        _schema({}, []),
        lambda a: __import__("extractors").describe(),
    ),
    "loom_query": (
        "Look up a LOOM store. Give entity + attribute for \"what is X's Y\". "
        "Give entity alone for every fact stored about that entity. Give "
        "attribute + value for the reverse question \"which entities have "
        "this value\"; that answer carries {answered, attribute, value, "
        "entities} with the entity names sorted. answered=false means there "
        "is no answer -- how is 'abstain'/'ambiguous' for an unknown or "
        "duplicated entity, 'ambiguous' with multi_valued=true when the fact "
        "holds several values, 'missing-value' when no entity holds the "
        "value, and 'unknown-attribute' (with the available attribute list "
        "plus close-name suggestions) for an attribute the store does not "
        "have. A registered alias is accepted as the attribute name. Do not "
        "guess.",
        _schema({"store_path": _str(), "entity": _str(), "attribute": _str(),
                 "value": _str({"description": "reverse lookup: every entity holding this value (needs attribute)"}),
                 "root": {"type": "integer", "description": "temporal root index (0 = ingest snapshot); omit for latest"}},
                ["store_path"]),
        lambda a: _query_tool(check_path(a["store_path"], "store_path"), a),
    ),
    "loom_who": (
        "Reverse lookup: every entity that holds this value for this attribute, "
        "for example \"who works at Google\". Returns {answered, attribute, "
        "value, entities} with sorted entity names. An unknown value abstains "
        "with answered=false and how='missing-value'.",
        _schema({"store_path": _str(), "attribute": _str(), "value": _str()},
                ["store_path", "attribute", "value"]),
        lambda a: loom_core.reverse_lookup(check_path(a["store_path"], "store_path"),
                                           a["attribute"], a["value"]),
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
    "loom_update_batch": (
        "Apply many single-fact updates in one call: one store load, one new root, "
        "one write event per row. Give `rows` (a list of {entity, attribute, "
        "value}) or a `csv_path`. A malformed row, an unknown entity or an "
        "unknown attribute is skipped and counted unless create_entity / "
        "create_attribute is true. Returns {ok, updated, skipped_rows, "
        "root_index} — the same counts as `loom update-batch`.",
        _schema({"store_path": _str(),
                 "rows": {"type": "array", "description": "facts to write, in order",
                          "items": _schema({"entity": _str(), "attribute": _str(), "value": _str()},
                                           ["entity", "attribute", "value"])},
                 "csv_path": _str({"description": "entity,attribute,value CSV, instead of rows"}),
                 "create_entity": {"type": "boolean", "description": "add an unknown entity first"},
                 "create_attribute": {"type": "boolean", "description": "add an unknown attribute first"},
                 "source": _str({"description": "provenance source label recorded per fact"})},
                ["store_path"]),
        lambda a: _update_batch_tool(check_path(a["store_path"], "store_path"), a),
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
    "loom_stats": (
        "Describe a LOOM store: persons, facts, attributes, depth, nodes, bytes/fact.",
        _schema({"store_path": _str()}, ["store_path"]),
        lambda a: loom_core.store_stats(check_path(a["store_path"], "store_path")),
    ),
    "loom_compact": (
        "Keep only the newest versions of a LOOM store and drop the old roots, so a "
        "store that is written to often stops growing. Answers do not change, a "
        "deleted fact stays deleted, the alias map survives, and a second run is a "
        "no-op that reports dropped_roots 0. keep_roots defaults to 1 (newest only). "
        "dry_run measures bytes_before, bytes_after and dropped_roots and changes "
        "nothing on disk.",
        _schema({"store_path": _str(),
                 "keep_roots": {"type": "integer",
                                "description": "versions to keep, newest last (default 1)"},
                 "dry_run": {"type": "boolean",
                             "description": "report the result and change nothing"}},
                ["store_path"]),
        lambda a: loom_core.compact_store(check_path(a["store_path"], "store_path"),
                                          keep_roots=int(a.get("keep_roots") or 1),
                                          dry_run=bool(a.get("dry_run"))),
    ),
    "loom_list_stores": (
        "List LOOM stores (directories containing manifest.json) under a root directory.",
        _schema({"root": _str()}, ["root"]),
        lambda a: loom_core.list_stores(check_path(a["root"], "root")),
    ),
    "loom_alias": (
        "Register synonyms for one attribute, so every writer lands on the same "
        "canonical attribute name. A clash with another attribute is an error, "
        "never a silent overwrite.",
        _schema({"store_path": _str(), "attribute": _str(),
                 "aliases": {"type": "array", "items": {"type": "string"},
                             "description": "alias names for this attribute"}},
                ["store_path", "attribute", "aliases"]),
        lambda a: loom_core.register_alias(check_path(a["store_path"], "store_path"),
                                           a["attribute"], a["aliases"]),
    ),
    "loom_aliases": (
        "List the attribute aliases of a store (alias -> attribute and attribute -> aliases).",
        _schema({"store_path": _str()}, ["store_path"]),
        lambda a: loom_core.list_aliases(check_path(a["store_path"], "store_path")),
    ),
    "loom_explain": (
        "History of one fact: one entry per write (ingest/update/delete) with its "
        "value, root index and timestamp, oldest first. An unknown fact returns "
        "an empty history, not an error.",
        _schema({"store_path": _str(), "entity": _str(), "attribute": _str()},
                ["store_path", "entity", "attribute"]),
        lambda a: loom_core.explain_fact(check_path(a["store_path"], "store_path"),
                                         a["entity"], a["attribute"]),
    ),
    "loom_query_texts": (
        "Answer a list of natural questions in one call (one store load). Returns "
        "{results: [...]} in the same order; each result carries its question.",
        _schema({"store_path": _str(),
                 "questions": {"type": "array", "items": {"type": "string"},
                               "description": "questions to answer, in order"}},
                ["store_path", "questions"]),
        lambda a: loom_core.query_text_batch(check_path(a["store_path"], "store_path"),
                                             a["questions"]),
    ),
}


def _query_tool(store, a):
    """One tool for the three lookup shapes: entity+attribute, entity alone,
    attribute+value (reverse). The arguments decide which one runs."""
    entity, attr, value = a.get("entity"), a.get("attribute"), a.get("value")
    if entity is not None and value is not None:
        raise ValueError("use either entity or value, not both")
    if value is not None:
        if not attr:
            raise ValueError("value needs attribute: it answers 'which entities have this value'")
        return loom_core.reverse_lookup(store, attr, value, root_index=a.get("root"))
    if entity is None:
        raise ValueError("either entity or value is required")
    if not attr:
        return loom_core.entity_summary(store, entity, root_index=a.get("root"))
    return loom_core.query_entity(store, entity, attr, root_index=a.get("root"))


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
