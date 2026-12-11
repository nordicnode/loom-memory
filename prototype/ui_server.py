#!/usr/bin/env python3
"""LOOM web UI server (stdlib http.server only, no dependencies).

Run:  ./loom ui [--port 8765] [--host 127.0.0.1] [--store DIR]
      python3 prototype/ui_server.py --port 8765

Pages/API:
  GET  /                    the single-page UI
  GET  /api/stores?root=DIR list stores under a root
  GET  /api/stats?store=DIR store summary (+attrs for the lookup form)
  POST /api/query-text      {store, question}      (also answers "who works at X")
  POST /api/query           {store, entity, attribute} or {store, entity} or {store, attribute, value}
  POST /api/update          {store, entity, attribute, value}
  POST /api/delete          {store, entity, attribute}
  POST /api/ingest-text     {store, text, resolve_pronouns}   (prose paste/upload)
  POST /api/ingest-csv      {store, csv_text}      (triples or wikidata CSV content)

All store/file paths must live under LOOM_UI_ROOT (os.pathsep list;
default: repo root + system temp dir). Binds 127.0.0.1 by default.
"""
import argparse, json, os, sys, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loom_core

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOTS = [r for r in (os.environ.get("LOOM_UI_ROOT") or "").split(os.pathsep) if r] \
    or [REPO, "/tmp"]


def check_path(p):
    rp = os.path.realpath(p)
    for r in ROOTS:
        rr = os.path.realpath(r)
        if rp == rr or rp.startswith(rr + os.sep):
            return p
    raise PermissionError(f"path {p!r} is outside allowed roots {ROOTS!r}")


HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LOOM — ask your facts</title>
<style>
:root{--bg:#0f1216;--panel:#171c22;--panel2:#1d242e;--line:#2a333f;--text:#e8edf2;--muted:#93a1b0;
--accent:#4da3ff;--green:#3fb97a;--amber:#e0a53c;--red:#e05c5c;--radius:16px}
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
.wrap{max-width:680px;margin:0 auto;padding:36px 20px 28px}
h1{font-size:34px;margin:0;text-align:center}h1 span{color:var(--accent)}
.tag{text-align:center;color:var(--muted);margin:8px 0 28px;font-size:15px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:20px;margin-bottom:16px}
label{display:block;font-size:13px;color:var(--muted);margin:0 0 6px}
input[type=text],textarea{width:100%;background:var(--panel2);border:1px solid var(--line);color:var(--text);
border-radius:12px;padding:12px 14px;font-size:16px;font-family:inherit}
textarea{min-height:96px;resize:vertical;font-size:14px}
button{background:var(--accent);color:#06121f;border:0;border-radius:12px;padding:12px 20px;font-weight:600;cursor:pointer;font-size:15px}
button:hover{filter:brightness(1.12)}
#askRow{display:flex;gap:10px}#askInput{flex:1}
.example{margin-top:10px;font-size:13px;color:var(--muted);cursor:pointer}
.example:hover{color:var(--text)}
#answer{margin-top:18px;min-height:8px}
.big-value{font-size:32px;font-weight:700;line-height:1.25}
.answer-meta{color:var(--muted);margin-top:6px;font-size:14px}
.badge{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;margin-left:10px;vertical-align:middle}
.badge.ok{background:#123324;color:var(--green)}.badge.warn{background:#33270f;color:var(--amber)}.badge.bad{background:#331818;color:var(--red)}
.msg{font-size:13px;margin-top:10px}.msg.err{color:var(--red)}.msg.ok{color:var(--green)}
.statsline{color:var(--muted);font-size:13px;margin-top:8px}
.row{display:flex;gap:10px;align-items:center;margin-top:12px;flex-wrap:wrap}
.filebtn{background:var(--panel2);color:var(--text);border:1px solid var(--line)}
details{margin-top:12px}details summary{color:var(--muted);cursor:pointer;font-size:13px}
pre{background:var(--panel2);padding:12px;border-radius:10px;overflow:auto;font-size:12px}
footer{color:var(--muted);font-size:12px;text-align:center;padding-top:6px}
.hidden{display:none}
</style>
</head>
<body>
<div class="wrap">
  <h1>LO<span>O</span>M</h1>
  <div class="tag">Ask a question. Get the exact stored answer — or an honest “I don’t know”.</div>

  <div class="card">
    <label for="storePath">Your library (store folder)</label>
    <input type="text" id="storePath" value="__DEFAULT_STORE__">
    <div class="statsline" id="statsLine">add some facts below to create this library</div>
  </div>

  <div class="card">
    <label for="askInput">Ask a question</label>
    <div id="askRow">
      <input type="text" id="askInput" placeholder="e.g. Who does Alan Turing work for?" autocomplete="off">
      <button id="askBtn">Ask</button>
    </div>
    <div class="example" id="exampleQ">Try: “When was Marie Curie born?”</div>
    <div id="answer"></div>
  </div>

  <div class="card">
    <label for="docText">Add facts</label>
    <textarea id="docText" placeholder="Paste fact sentences or CSV, one fact per line. Examples:&#10;Marie Curie was born in Warsaw.&#10;Marie Curie works at Sorbonne University.&#10;Paris,capital,France"></textarea>
    <div class="row">
      <button id="addBtn">Add facts</button>
      <button id="fileBtn" class="filebtn" type="button">Choose a file…</button>
      <input type="file" id="docFile" accept=".txt,.md,.csv,text/plain,text/csv" class="hidden">
      <label style="display:flex;gap:8px;align-items:center;color:var(--muted);font-size:13px;margin:0">
        <input type="checkbox" id="corefBox"> Resolve pronouns (she/he/they/it)
      </label>
    </div>
    <div id="addMsg" class="msg"></div>
  </div>

  <footer>Missing facts show as abstentions, never guesses. · CLI &amp; MCP: <code>./loom</code> in the repo</footer>
</div>

<script>
const $ = id => document.getElementById(id);
let store = $("storePath").value.trim();

async function api(path, body) {
  const opts = body ? {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)} : {};
  const r = await fetch(path, opts);
  const j = await r.json();
  if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
function esc(s){ return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function setMsg(text, ok){ const el = $("addMsg"); el.textContent = text || ""; el.className = "msg" + (text ? (ok ? " ok" : " err") : ""); }

async function loadStats() {
  store = $("storePath").value.trim();
  if (!store) { $("statsLine").textContent = "type a library path above"; return; }
  try {
    const s = await api("/api/stats?store=" + encodeURIComponent(store));
    $("statsLine").textContent = `${s.persons} entities · ${s.facts} facts`;
  } catch (e) {
    $("statsLine").textContent = "new library — add facts below to create it";
  }
}

function badge(how, answered) {
  if (!answered) return `<span class="badge bad">${esc(how)}</span>`;
  return `<span class="badge ${how === "exact" ? "ok" : "warn"}">${esc(how)}</span>`;
}

async function ask(qOverride) {
  const q = (qOverride || $("askInput").value).trim();
  if (!q) return;
  const box = $("answer");
  box.innerHTML = '<div class="answer-meta">Asking…</div>';
  try {
    const r = await api("/api/query-text", {store, question: q});
    if (r.answered && Array.isArray(r.entities)) {
      // reverse answer: "Who works at Google?" returns entities, not one value
      box.innerHTML = `<div class="big-value">${esc(r.entities.join(", ") || r.value)}${badge(r.how, true)}</div>
        <div class="answer-meta">${esc(r.attribute)} = ${esc(r.value)}</div>
        <details><summary>details</summary><pre>${esc(JSON.stringify(r, null, 2))}</pre></details>`;
    } else if (r.answered) {
      box.innerHTML = `<div class="big-value">${esc(r.value)}${badge(r.how, true)}</div>
        <div class="answer-meta">${esc(r.entity)} · ${esc(r.attribute)}${r.warning ? " · " + esc(r.warning) : ""}</div>
        <details><summary>details</summary><pre>${esc(JSON.stringify(r, null, 2))}</pre></details>`;
    } else {
      box.innerHTML = `<div class="big-value" style="font-size:20px;color:var(--amber)">I don’t know${badge(r.how, false)}</div>
        <div class="answer-meta">LOOM abstains rather than guess${r.how === "missing-fact" ? " — that fact isn’t stored" : ""}.</div>`;
    }
  } catch (e) {
    box.innerHTML = `<div class="answer-meta" style="color:var(--red)">${esc(e.message)}</div>`;
  }
}

async function addFacts() {
  const text = $("docText").value;
  if (!text.trim()) { setMsg("Paste some facts first.", false); return; }
  if (!store) { setMsg("Type a library path at the top first.", false); return; }
  const isCsv = /^\s*entity\s*,\s*attribute\s*,\s*value/i.test(text)
             || text.trim().split("\n").every(l => {
                  if (!l.trim()) return true;
                  const cols = l.split(",");
                  const attr = (cols[1] || "").trim();
                  return cols.length >= 3 && attr.length > 0 && attr.length <= 40 && !/\s/.test(attr);
                });
  try {
    const r = isCsv
      ? await api("/api/ingest-csv", {store, csv_text: text})
      : await api("/api/ingest-text", {store, text, resolve_pronouns: $("corefBox").checked});
    const ex = r.extract ? ` (${r.extract.matched}/${r.extract.lines} lines matched)` : "";
    setMsg(`Added ${r.facts} facts${ex}. Now ask a question above.`, true);
    loadStats();
  } catch (e) { setMsg(e.message, false); }
}

$("askBtn").onclick = () => ask();
$("askInput").addEventListener("keydown", e => { if (e.key === "Enter") ask(); });
$("exampleQ").onclick = () => { $("askInput").value = "When was Marie Curie born?"; ask("When was Marie Curie born?"); };
$("storePath").addEventListener("change", loadStats);
$("addBtn").onclick = addFacts;
$("fileBtn").onclick = () => $("docFile").click();
$("docFile").addEventListener("change", () => {
  const f = $("docFile").files[0]; if (!f) return;
  const rd = new FileReader(); rd.onload = () => { $("docText").value = String(rd.result); }; rd.readAsText(f);
});
loadStats();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep stdout clean-ish; log to stderr default is fine but quieter:
        sys.stderr.write("[loom-ui] %s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json")

    def _body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10_000_000:
            raise ValueError("request body too large (max 10 MB)")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                import html as _html
                html = HTML.replace("__DEFAULT_STORE__",
                                    _html.escape(self.server.default_store or "", quote=True))
                self._send(200, html, "text/html; charset=utf-8")
            elif parsed.path == "/api/health":
                self._json(200, {"ok": True, "roots": ROOTS})
            elif parsed.path == "/api/stats":
                self._json(200, loom_core.store_stats(check_path(qs["store"][0])))
            elif parsed.path == "/api/stores":
                import tempfile as _tf2
                root = qs.get("root", [_tf2.gettempdir()])[0]
                self._json(200, loom_core.list_stores(check_path(root)))
            else:
                self._json(404, {"error": f"not found: {parsed.path}"})
        except PermissionError as e:
            self._json(403, {"error": str(e)})
        except (ValueError, FileNotFoundError, KeyError) as e:
            self._json(400, {"error": str(e)})
        except Exception as e:
            self._json(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            body = self._body_json()
            store = check_path(body.get("store") or "")
            if parsed.path == "/api/query-text":
                self._json(200, loom_core.query_text(store, body.get("question", ""), root_index=body.get("root")))
            elif parsed.path == "/api/query":
                # three shapes: entity+attribute, entity alone (summary),
                # attribute+value (reverse: every entity holding the value)
                entity = body.get("entity") or ""
                attr = body.get("attribute") or ""
                value = body.get("value")
                if value not in (None, ""):
                    self._json(200, loom_core.reverse_lookup(store, attr, value,
                                                            root_index=body.get("root")))
                elif entity and not attr:
                    self._json(200, loom_core.entity_summary(store, entity,
                                                             root_index=body.get("root")))
                else:
                    self._json(200, loom_core.query_entity(store, entity, attr, root_index=body.get("root")))
            elif parsed.path == "/api/update":
                self._json(200, loom_core.update_fact(store, body.get("entity", ""), body.get("attribute", ""), body.get("value", "")))
            elif parsed.path == "/api/delete":
                self._json(200, loom_core.delete_fact(store, body.get("entity", ""), body.get("attribute", "")))
            elif parsed.path == "/api/ingest-text":
                # "Add facts" to an existing library merges; a fresh
                # build would silently delete everything already there.
                exists = os.path.exists(os.path.join(store, "manifest.json"))
                self._json(200, loom_core.ingest_text_content(
                    body.get("text", ""), store,
                    resolve_pronouns=bool(body.get("resolve_pronouns")),
                    merge=exists))
            elif parsed.path == "/api/ingest-csv":
                import tempfile
                fd, tmp = tempfile.mkstemp(suffix=".csv", prefix="loom_ui_")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(body.get("csv_text", ""))
                try:
                    if os.path.exists(os.path.join(store, "manifest.json")):
                        self._json(200, loom_core.merge_csv(store, tmp))
                    else:
                        self._json(200, loom_core.ingest_csv(tmp, store))
                finally:
                    os.unlink(tmp)
            else:
                self._json(404, {"error": f"not found: {parsed.path}"})
        except PermissionError as e:
            self._json(403, {"error": str(e)})
        except (ValueError, FileNotFoundError, KeyError) as e:
            self._json(400, {"error": str(e)})
        except Exception as e:
            self._json(500, {"error": f"{type(e).__name__}: {e}"})


def make_server(host="127.0.0.1", port=8765, default_store=""):
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.default_store = default_store
    return srv


def run(host="127.0.0.1", port=8765, default_store=""):
    srv = make_server(host, port, default_store)
    bound_host, bound_port = srv.server_address
    print(f"LOOM UI on http://{bound_host}:{bound_port}  (allowed roots: {ROOTS}; Ctrl-C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="loom-ui", description="LOOM web UI server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--store", default="", help="default store path preselected in the UI")
    args = ap.parse_args(argv)
    return run(args.host, args.port, args.store)


if __name__ == "__main__":
    raise SystemExit(main())
