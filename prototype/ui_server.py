#!/usr/bin/env python3
"""LOOM web UI server (stdlib http.server only, no dependencies).

Run:  ./loom ui [--port 8765] [--host 127.0.0.1] [--store DIR]
      python3 prototype/ui_server.py --port 8765

Pages/API:
  GET  /                    the single-page UI
  GET  /api/stores?root=DIR list stores under a root
  GET  /api/stats?store=DIR store summary (+attrs for the lookup form)
  POST /api/query-text      {store, question}
  POST /api/query           {store, entity, attribute}
  POST /api/update          {store, entity, attribute, value}
  POST /api/delete          {store, entity, attribute}
  POST /api/ingest-text     {store, text}          (prose paste/upload)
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
<title>LOOM — exact compiled memory for LLMs</title>
<style>
:root{--bg:#0f1216;--panel:#171c22;--panel2:#1d242e;--line:#2a333f;--text:#e8edf2;--muted:#93a1b0;
--accent:#4da3ff;--green:#3fb97a;--amber:#e0a53c;--red:#e05c5c;--radius:14px}
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
header{padding:20px 28px 8px;display:flex;align-items:baseline;gap:16px;flex-wrap:wrap}
h1{font-size:28px;margin:0;letter-spacing:.5px}h1 span{color:var(--accent)}
.sub{color:var(--muted);font-size:14px}
main{display:grid;grid-template-columns:360px 1fr;gap:18px;padding:16px 28px 32px;max-width:1280px;margin:0 auto}
@media(max-width:900px){main{grid-template-columns:1fr}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:18px;margin-bottom:18px}
.card h2{font-size:15px;margin:0 0 12px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted)}
label{display:block;font-size:13px;color:var(--muted);margin:10px 0 4px}
input,select,textarea{width:100%;background:var(--panel2);border:1px solid var(--line);color:var(--text);
border-radius:10px;padding:10px 12px;font-size:14px;font-family:inherit}
textarea{min-height:120px;resize:vertical}
button{background:var(--accent);color:#06121f;border:0;border-radius:10px;padding:10px 16px;font-weight:600;cursor:pointer;font-size:14px}
button:hover{filter:brightness(1.12)}button.secondary{background:var(--panel2);color:var(--text);border:1px solid var(--line)}
button.danger{background:transparent;color:var(--red);border:1px solid var(--red)}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:end}.row>*{flex:1}.row>button{flex:0 0 auto}
#askBox{display:flex;gap:10px}#askInput{flex:1;font-size:16px;padding:14px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.chip{font-size:12px;padding:5px 10px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);color:var(--muted);cursor:pointer}
.chip:hover{color:var(--text)}
#answer{margin-top:16px}
.big-value{font-size:30px;font-weight:700;line-height:1.2}
.answer-meta{color:var(--muted);margin-top:6px;font-size:14px}
.badge{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;margin-left:8px;vertical-align:middle}
.badge.ok{background:#123324;color:var(--green)}.badge.warn{background:#33270f;color:var(--amber)}.badge.bad{background:#331818;color:var(--red)}
.hidden{display:none}
.msg{font-size:13px;margin-top:10px}.msg.err{color:var(--red)}.msg.ok{color:var(--green)}
.store-chip{display:inline-block;margin:4px 6px 0 0;padding:6px 12px;border-radius:999px;border:1px solid var(--line);background:var(--panel2);cursor:pointer;font-size:13px}
.store-chip.active{border-color:var(--accent);color:var(--accent)}
.hist-item{border-top:1px solid var(--line);padding:10px 0;font-size:14px}
.hist-item .q{color:var(--muted)} .hist-item .a{font-weight:600}
details{margin-top:10px}pre{background:var(--panel2);padding:12px;border-radius:10px;overflow:auto;font-size:12px}
.stats{display:flex;gap:18px;flex-wrap:wrap}.stat b{display:block;font-size:20px}.stat span{color:var(--muted);font-size:12px}
.tabs{display:flex;gap:8px;margin-bottom:8px}
.tabs button{background:var(--panel2);color:var(--muted);border:1px solid var(--line)}
.tabs button.on{color:var(--accent);border-color:var(--accent)}
footer{color:var(--muted);font-size:12px;text-align:center;padding:0 20px 24px}
</style>
</head>
<body>
<header><h1>LO<span>O</span>M</h1><div class="sub">Exact compiled memory for LLMs — ask, and get the stored answer or an honest abstention.</div></header>
<main>
<section>
  <div class="card">
    <h2>Store</h2>
    <label>Store path</label>
    <input id="storePath" value="">
    <div id="storeChips" style="margin-top:8px"></div>
    <div class="stats" id="stats" style="margin-top:14px"></div>
    <div id="storeMsg" class="msg"></div>
  </div>

  <div class="card">
    <h2>Add documents</h2>
    <div class="tabs">
      <button type="button" data-tab="text" class="on">Paste text</button>
      <button type="button" data-tab="csv">CSV facts</button>
    </div>
    <div id="tab-text">
      <textarea id="docText" placeholder="Paste fact sentences, one per line, e.g.&#10;Marie Curie was born in Warsaw.&#10;Marie Curie works at Sorbonne University."></textarea>
      <label>…or upload a .txt file <input type="file" id="docFile" accept=".txt,.md,text/*" style="padding:4px"></label>
    </div>
    <div id="tab-csv" class="hidden">
      <textarea id="csvText" placeholder="entity,attribute,value&#10;Paris,capital,France&#10;Paris,population,2140000"></textarea>
      <label>…or upload a .csv file <input type="file" id="csvFile" accept=".csv,text/csv" style="padding:4px"></label>
    </div>
    <label>New store path</label>
    <input id="newStore" placeholder="/tmp/opencode/my-store">
    <div style="margin-top:12px"><button id="ingestBtn">Ingest into store</button></div>
    <div id="ingestMsg" class="msg"></div>
  </div>

  <div class="card">
    <h2>Manage a fact</h2>
    <label>Entity</label><input id="mgEntity" placeholder="Marie Curie">
    <label>Attribute</label><select id="mgAttr"></select>
    <label>Value (for update)</label><input id="mgValue" placeholder="New value">
    <div class="row" style="margin-top:12px">
      <button id="mgUpdate" class="secondary">Update</button>
      <button id="mgDelete" class="danger">Delete fact</button>
    </div>
    <div id="mgMsg" class="msg"></div>
  </div>
</section>

<section>
  <div class="card">
    <h2>Ask</h2>
    <div id="askBox">
      <input id="askInput" placeholder="Ask e.g. \u201cWhen was Marie Curie born?\u201d" autocomplete="off">
      <button id="askBtn">Ask LOOM</button>
    </div>
    <div class="chips">
      <span class="chip" data-q="Who does A. Charles Muller work for?">Wikidata demo: employer</span>
      <span class="chip" data-q="When was A. Charles Muller born?">Wikidata demo: birth year</span>
      <span class="chip" data-q="Who does Muller work for?">Ambiguous surname (should abstain)</span>
    </div>
    <div id="answer"></div>
  </div>

  <div class="card">
    <h2>History</h2>
    <div id="history"><div class="hist-item" style="color:var(--muted)">No questions yet in this session.</div></div>
  </div>
</section>
</main>
<footer>LOOM UI · local server · exact lookups abstain instead of guessing · <a href="/api/health" style="color:var(--muted)">health</a></footer>

<script>
const $ = id => document.getElementById(id);
const historyItems = [];
let currentStore = "";

async function api(path, body) {
  const opts = body ? {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)} : {};
  const r = await fetch(path, opts);
  const j = await r.json();
  if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
function setMsg(id, text, ok) { const el = $(id); el.textContent = text || ""; el.className = "msg" + (text ? (ok ? " ok" : " err") : ""); }

async function loadStats() {
  currentStore = $("storePath").value.trim();
  if (!currentStore) return;
  try {
    const s = await api("/api/stats?store=" + encodeURIComponent(currentStore));
    $("stats").innerHTML =
      `<div class="stat"><b>${s.persons}</b><span>entities</span></div>` +
      `<div class="stat"><b>${s.facts}</b><span>facts</span></div>` +
      `<div class="stat"><b>${s.bytes_per_fact} B</b><span>per fact</span></div>` +
      `<div class="stat"><b>${s.roots || 1}</b><span>versions</span></div>`;
    const sel = $("mgAttr");
    sel.innerHTML = s.attrs.map(a => `<option>${a}</option>`).join("");
    setMsg("storeMsg", "", true);
  } catch (e) { setMsg("storeMsg", e.message, false); }
}

async function listStores() {
  try {
    const r = await api("/api/stores?root=" + encodeURIComponent("/tmp/opencode"));
    $("storeChips").innerHTML = r.stores.map(s =>
      `<span class="store-chip${s.path===currentStore?' active':''}" data-p="${s.path}">${s.path.split('/').pop()} · ${s.facts} facts</span>`).join("")
      || '<span style="color:var(--muted);font-size:13px">no stores yet — ingest one below</span>';
    document.querySelectorAll(".store-chip").forEach(c => c.onclick = () => { $("storePath").value = c.dataset.p; loadStats(); });
  } catch (e) { setMsg("storeMsg", e.message, false); }
}

function badgeFor(how, answered) {
  if (!answered) return `<span class="badge bad">${how}</span>`;
  if (how === "exact") return `<span class="badge ok">exact</span>`;
  return `<span class="badge warn">${how}</span>`;
}

async function ask(qOverride) {
  const q = (qOverride || $("askInput").value).trim();
  if (!q || !currentStore) { setMsg("storeMsg", "Pick or create a store first, then ask.", false); return; }
  const box = $("answer");
  box.innerHTML = '<div class="answer-meta">Asking LOOM…</div>';
  try {
    const r = await api("/api/query-text", {store: currentStore, question: q});
    let html;
    if (r.answered) {
      html = `<div class="big-value">${escapeHtml(r.value)}${badgeFor(r.how, true)}</div>
              <div class="answer-meta">${escapeHtml(r.entity)} · ${escapeHtml(r.attribute)}${r.multi_valued ? " · <b>multi-valued fact</b> (first stored value shown)" : ""}</div>`;
    } else {
      html = `<div class="big-value" style="font-size:20px;color:var(--amber)">No confident answer${badgeFor(r.how, false)}</div>
              <div class="answer-meta">LOOM abstains rather than guess${r.how === "missing-fact" ? " — this fact is not stored" : ""}.</div>`;
    }
    html += `<details><summary style="color:var(--muted);cursor:pointer">raw JSON</summary><pre>${escapeHtml(JSON.stringify(r, null, 2))}</pre></details>`;
    box.innerHTML = html;
    historyItems.unshift({q, a: r.answered ? r.value : `(${r.how})`});
    $("history").innerHTML = historyItems.map(h =>
      `<div class="hist-item"><div class="q">${escapeHtml(h.q)}</div><div class="a">${escapeHtml(h.a)}</div></div>`).join("");
  } catch (e) {
    box.innerHTML = `<div class="answer-meta" style="color:var(--red)">${escapeHtml(e.message)}</div>`;
  }
}
function escapeHtml(s){ return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }

document.querySelectorAll(".tabs button").forEach(b => b.onclick = () => {
  document.querySelectorAll(".tabs button").forEach(x => x.classList.remove("on"));
  b.classList.add("on");
  $("tab-text").classList.toggle("hidden", b.dataset.tab !== "text");
  $("tab-csv").classList.toggle("hidden", b.dataset.tab !== "csv");
});
function wireFile(inputId, targetId) {
  const inp = $(inputId);
  if (inp) inp.addEventListener("change", () => {
    const f = inp.files[0]; if (!f) return;
    const r = new FileReader(); r.onload = () => { $(targetId).value = String(r.result); }; r.readAsText(f);
  });
}
wireFile("docFile", "docText"); wireFile("csvFile", "csvText");

$("askBtn").onclick = () => ask();
$("askInput").addEventListener("keydown", e => { if (e.key === "Enter") ask(); });
document.querySelectorAll(".chip").forEach(c => c.onclick = () => { $("askInput").value = c.dataset.q; ask(c.dataset.q); });
$("storePath").addEventListener("change", loadStats);

$("ingestBtn").onclick = async () => {
  const store = $("newStore").value.trim();
  if (!store) { setMsg("ingestMsg", "Give the new store a path first.", false); return; }
  const isCsv = !$("tab-csv").classList.contains("hidden");
  try {
    const r = isCsv
      ? await api("/api/ingest-csv", {store, csv_text: $("csvText").value})
      : await api("/api/ingest-text", {store, text: $("docText").value});
    const ex = r.extract ? ` · extracted ${r.extract.matched}/${r.extract.lines} lines` : "";
    setMsg("ingestMsg", `Ingested ${r.facts} facts, ${r.persons} entities${ex}.`, true);
    $("storePath").value = store; await loadStats(); await listStores();
  } catch (e) { setMsg("ingestMsg", e.message, false); }
};

$("mgUpdate").onclick = async () => {
  try {
    const r = await api("/api/update", {store: currentStore, entity: $("mgEntity").value, attribute: $("mgAttr").value, value: $("mgValue").value});
    setMsg("mgMsg", r.updated ? `Updated: ${r.entity} ${r.attribute} = ${r.value} (${r.nodes_added} new nodes, root ${r.root_index})` : `Not updated (${r.how})`, r.updated);
    loadStats();
  } catch (e) { setMsg("mgMsg", e.message, false); }
};
$("mgDelete").onclick = async () => {
  try {
    const r = await api("/api/delete", {store: currentStore, entity: $("mgEntity").value, attribute: $("mgAttr").value});
    setMsg("mgMsg", r.deleted ? `Deleted (previous: ${r.previous_value ?? "—"}; old roots still readable)` : `Nothing deleted (${r.how})`, r.deleted);
    loadStats();
  } catch (e) { setMsg("mgMsg", e.message, false); }
};

// initial store from server-injected default (set by /api/health-config replacement below)
const DEFAULT_STORE = "__DEFAULT_STORE__";
if (DEFAULT_STORE && !DEFAULT_STORE.startsWith("__")) $("storePath").value = DEFAULT_STORE;
loadStats(); listStores();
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
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                html = HTML.replace("__DEFAULT_STORE__", self.server.default_store or "")
                self._send(200, html, "text/html; charset=utf-8")
            elif parsed.path == "/api/health":
                self._json(200, {"ok": True, "roots": ROOTS})
            elif parsed.path == "/api/stats":
                self._json(200, loom_core.store_stats(check_path(qs["store"][0])))
            elif parsed.path == "/api/stores":
                root = qs.get("root", ["/tmp/opencode"])[0]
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
                self._json(200, loom_core.query_entity(store, body.get("entity", ""), body.get("attribute", ""), root_index=body.get("root")))
            elif parsed.path == "/api/update":
                self._json(200, loom_core.update_fact(store, body.get("entity", ""), body.get("attribute", ""), body.get("value", "")))
            elif parsed.path == "/api/delete":
                self._json(200, loom_core.delete_fact(store, body.get("entity", ""), body.get("attribute", "")))
            elif parsed.path == "/api/ingest-text":
                self._json(200, loom_core.ingest_text_content(body.get("text", ""), store))
            elif parsed.path == "/api/ingest-csv":
                import tempfile
                fd, tmp = tempfile.mkstemp(suffix=".csv", prefix="loom_ui_")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(body.get("csv_text", ""))
                try:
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
