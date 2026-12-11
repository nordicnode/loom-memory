"""Gate + extractor tests (assert-style, like test_cli.py).

Covers: extractor registry (grammar default, local install hint only when
absent), every loom_gate rejection reason, gate-validated ingest-triples
via the CLI, conflict = no-overwrite + multi_valued + explain versions,
provenance extractor + stats by_extractor, ingest-text grammar
regression. Local e2e runs only when gliner2 is importable, else SKIP.
Run: python3 prototype/test_gate.py
"""
import importlib.util, json, os, subprocess, sys, tempfile, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
import loom_extract
import loom_gate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = [sys.executable, os.path.join(ROOT, "prototype", "loom_cli.py")]

def run(*args):
    r = subprocess.run(CLI + list(args), capture_output=True, text=True, timeout=300)
    return r.returncode, json.loads(r.stdout) if r.stdout.strip() else {}

def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    assert cond, name

def skip(name):
    print("SKIP", name)

tmp = tempfile.mkdtemp(prefix="loom_gate_test_")
has_local = importlib.util.find_spec("gliner2") is not None

# --- extractor registry ---
reg = {e["name"]: e for e in loom_extract.extractors()}
check("registry has grammar/local/llm", set(reg) == {"grammar", "local", "llm"})
check("grammar is installed + default", reg["grammar"]["installed"] is True and reg["grammar"]["default"] is True)
check("only grammar is default", sum(1 for e in reg.values() if e["default"]) == 1)
check("local installed flag matches gliner2 presence", reg["local"]["installed"] is has_local)
check("llm declared only (never installed)", reg["llm"]["installed"] is False and reg["llm"]["default"] is False)
check("local install hint names the extra", reg["local"]["install_hint"] == 'pip install "loom-memory[extract]"')

rc, out = run("extractors")
check("CLI extractors lists registry", rc == 0 and {e["name"] for e in out} == {"grammar", "local", "llm"})

check("get_extractor() defaults to grammar", type(loom_extract.get_extractor()).__name__ == "GrammarExtractor")
check("grammar extract yields candidate schema", loom_extract.extract_facts("Marie Curie was born in Warsaw.") == [{"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw", "quote": "Marie Curie was born in Warsaw.", "confidence": 1.0, "extractor": "grammar"}])

try:
    loom_extract.get_extractor("bogus")
    check("unknown extractor raises", False)
except ValueError as exc:
    check("unknown extractor raises", "bogus" in str(exc) and "grammar" in str(exc))

try:
    loom_extract.get_extractor("llm").extract("Marie Curie was born in Warsaw.")
    check("llm extractor raises declared-only", False)
except RuntimeError as exc:
    check("llm extractor raises declared-only", "declared only" in str(exc))

if not has_local:
    try:
        loom_extract.get_extractor("local").extract("Marie Curie was born in Warsaw.")
        check("local without gliner2 raises hint", False)
    except RuntimeError as exc:
        check("local without gliner2 raises hint", "loom-memory[extract]" in str(exc))
else:
    skip("local-without-gliner2 hint (gliner2 installed)")

# --- gate rejection reasons (validate_candidates, in check order) ---
TEXT = ("Marie Curie was born in Warsaw. Was Marie Curie born in Warsaw? "
        "Marie Curie never worked for Sorbonne. She may have been born in Warsaw. "
        "Marie Curie works at Sorbonne University. She was born in Warsaw.")
KNOWN = {"birthplace", "employer", "dob"}
def reason(cand, text=TEXT):
    res = loom_gate.validate_candidates(text, [cand], known_attrs=KNOWN, threshold=0.5)
    return res["rejected"][0]["reason"] if res["rejected"] else None

def cand(**kw):
    c = {"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
         "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9}
    c.update(kw)
    return c

check("gate accepts a clean candidate", reason(cand()) is None)
check("reject missing-field", reason({"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw"}) == "missing-field")
check("reject quote-not-in-text", reason(cand(quote="Fictional quote entirely.")) == "quote-not-in-text")
check("reject entity-not-in-quote", reason(cand(entity="Ada Lovelace")) == "entity-not-in-quote")
check("reject value-not-in-quote", reason(cand(value="Paris")) == "value-not-in-quote")
check("reject question", reason(cand(quote="Was Marie Curie born in Warsaw?")) == "question")
check("reject negated", reason(cand(attribute="employer", value="Sorbonne", quote="Marie Curie never worked for Sorbonne.")) == "negated")
check("reject hedged (before pronoun)", reason(cand(entity="She", quote="She may have been born in Warsaw.")) == "hedged")
check("reject pronoun", reason(cand(entity="She", quote="She was born in Warsaw.")) == "pronoun")
res = loom_gate.validate_candidates(TEXT, [cand(attribute="nickname")], known_attrs=KNOWN)
check("reject unknown-attribute with hint", res["rejected"][0]["reason"] == "unknown-attribute" and "birthplace" in res["rejected"][0]["detail"])
check("reject low-confidence", reason(cand(confidence=0.1)) == "low-confidence")
check("reject invalid confidence as low-confidence", reason(cand(confidence="high")) == "low-confidence")
ok, why, _ = loom_gate.check_quote(TEXT, "Marie Curie was born in Warsaw.", "Marie Curie", "Warsaw", "birthplace", KNOWN, 0.9)
check("check_quote clean passes", ok is True and why is None)

# --- ingest-triples via CLI: stored fact is queryable ---
text_path = os.path.join(tmp, "source.txt")
open(text_path, "w").write("Marie Curie was born in Warsaw.\nMarie Curie works at Sorbonne University.\n")
cands_path = os.path.join(tmp, "candidates.json")
json.dump([
    {"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw", "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9, "extractor": "grammar"},
    {"entity": "Marie Curie", "attribute": "employer", "value": "Sorbonne University", "quote": "Marie Curie works at Sorbonne University.", "confidence": 0.9, "extractor": "grammar"},
    {"entity": "Marie Curie", "attribute": "birthplace", "value": "Paris", "quote": "Marie Curie was born in Paris.", "confidence": 0.9, "extractor": "llm"},
], open(cands_path, "w"))
store = os.path.join(tmp, "store")
rc, out = run("ingest-triples", "--text", text_path, "--candidates", cands_path, "--store", store, "--extractor", "grammar")
check("ingest-triples stores 2, rejects 1", rc == 0 and out.get("stored") == 2 and out.get("accepted") == 2 and len(out.get("rejected", [])) == 1)
check("ingest-triples rejection is quote-not-in-text", out["rejected"][0]["reason"] == "quote-not-in-text" and out["rejected"][0]["index"] == 2)
rc, out = run("query", "--store", store, "--entity", "Marie Curie", "--attr", "birthplace")
check("stored candidate queryable", out.get("answered") is True and out.get("value") == "Warsaw")
check("provenance carries extractor", (out.get("provenance") or {}).get("extractor") == "grammar" and (out.get("provenance") or {}).get("confidence") == 0.9)
rc, out = run("stats", "--store", store)
check("stats by_extractor counts grammar", out.get("by_extractor") == {"grammar": 2})
rc, out = run("explain", "--store", store, "--entity", "Marie Curie", "--attr", "birthplace")
check("explain shows one version", out.get("value") == "Warsaw" and out.get("ambiguous") is False and len(out.get("versions", [])) == 1 and out["versions"][0]["extractor"] == "grammar" and out["versions"][0]["value"] == "Warsaw")

# --- conflict: never overwrite; multi_valued; explain keeps both ---
open(text_path, "a").write("Marie Curie was born in Paris.\n")
json.dump([{"entity": "Marie Curie", "attribute": "birthplace", "value": "Paris", "quote": "Marie Curie was born in Paris.", "confidence": 0.9, "extractor": "local"}], open(cands_path, "w"))
rc, out = run("ingest-triples", "--text", text_path, "--candidates", cands_path, "--store", store, "--extractor", "local")
check("conflict stored 0, skipped as conflict", rc == 0 and out.get("stored") == 0 and out.get("skipped_conflicts") == 1 and out.get("accepted") == 1)
rc, out = run("query", "--store", store, "--entity", "Marie Curie", "--attr", "birthplace")
check("conflict leaves stored value unchanged", out.get("value") == "Warsaw")
check("conflict flags multi_valued", out.get("multi_valued") is True)
rc, out = run("explain", "--store", store, "--entity", "Marie Curie", "--attr", "birthplace")
vs = out.get("versions", [])
check("explain: conflict version recorded, not chained", out.get("ambiguous") is True and out.get("value") == "Warsaw" and len(vs) == 2 and vs[1]["op"] == "ingest-triples-conflict" and vs[1]["value"] == "Paris" and vs[1]["previous_value"] == "Warsaw" and vs[1]["extractor"] == "local")
rc, out = run("stats", "--store", store)
check("stats by_extractor ignores rejected conflict", out.get("by_extractor") == {"grammar": 2})

# duplicate same-value candidate is a no-op, not a conflict
json.dump([{"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw", "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9, "extractor": "grammar"}], open(cands_path, "w"))
rc, out = run("ingest-triples", "--text", text_path, "--candidates", cands_path, "--store", store, "--extractor", "grammar")
check("same-value duplicate skipped, no new conflict", rc == 0 and out.get("stored") == 0 and out.get("skipped_duplicates") == 1 and out.get("skipped_conflicts") == 0)

# --- regression: one bad-quote candidate must not disable the
# unknown-attribute check for the rest of the batch ---
import loom_core as _lc_gate
_batch_text = "Marie Curie was born in Warsaw.\n"
_batch = [
    {"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
     "quote": "Fabricated quote entirely.", "confidence": 0.9},
    {"entity": "Marie Curie", "attribute": "favorite_color", "value": "Warsaw",
     "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9},
]
_acc, _rej = _lc_gate._gate_candidates(_batch_text, _batch, ["birthplace"], 0.5)
check("bad quote does not disable unknown-attr for batch",
      _acc == [] and [r["reason"] for r in _rej] == ["quote-not-in-text", "unknown-attribute"])

# apply_candidates: stored count reflects conflicts, not just accepted count
_conf_store = os.path.join(tmp, "confstore")
r1 = loom_gate.apply_candidates(_conf_store, _batch_text,
    [{"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
      "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9}])
r2 = loom_gate.apply_candidates(_conf_store,
    "Marie Curie was born in Paris.\n",
    [{"entity": "Marie Curie", "attribute": "birthplace", "value": "Paris",
      "quote": "Marie Curie was born in Paris.", "confidence": 0.9}],
    extractor="local")
check("apply_candidates stores clean fact", r1["stored"] == 1)
check("apply_candidates conflict stores 0", r2["stored"] == 0 and r2["n_accepted"] == 1)

# --- ingest-text grammar regression (default extractor untouched) ---
doc = os.path.join(tmp, "doc.txt")
open(doc, "w").write("Marie Curie was born in Warsaw.\nMarie Curie works at Sorbonne University.\nNo fact here.\n")
rc, out = run("ingest-text", "--text", doc, "--store", os.path.join(tmp, "docstore"))
check("ingest-text grammar regression", rc == 0 and out.get("extractor") == "grammar" and out.get("extract", {}).get("facts") == 2 and out.get("extract", {}).get("unmatched") == 1)
rc, out = run("query-text", "--store", os.path.join(tmp, "docstore"), "--question", "Where was Marie Curie born?")
check("ingest-text store answers", out.get("value") == "Warsaw")

# --- local extractor normalisation with a stub model (no gliner2 needed) ---
class _FakeBatchAuto:
    @classmethod
    def from_pretrained(cls, mid, **kw):
        return cls()
    def batch_extract_relations(self, texts, rel_types, threshold=0.0,
                                include_confidence=False, batch_size=8):
        out = []
        for t in texts:
            rels = {}
            if "Warsaw" in t:
                rels["born_in"] = [{"head": "Marie Curie", "tail": "Warsaw", "confidence": 0.9}]
                rels["located_in"] = [{"head": {"text": "Marie Curie"}, "tail": {"text": "Warsaw"}, "confidence": 0.8}]
            out.append({"relation_extraction": rels})
        return out

class _FakeSingleAuto:
    @classmethod
    def from_pretrained(cls, mid, **kw):
        return cls()
    def extract_relations(self, text, rel_types, threshold=0.0, include_confidence=False):
        return {"works_for": [["Marie Curie", "Sorbonne University"]]}

def _stubbed(auto_cls, fn):
    fake = types.ModuleType("gliner2")
    fake.AutoExtractor = auto_cls
    sys.modules["gliner2"] = fake
    loom_extract._MODEL_CACHE.update({"cls": None, "model": None})
    try:
        return fn()
    finally:
        sys.modules.pop("gliner2", None)
        loom_extract._MODEL_CACHE.update({"cls": None, "model": None})

def _stub_batch():
    ex = loom_extract.get_extractor("local")
    return ex.extract("Marie Curie was born in Warsaw in 1867.")

cands = _stubbed(_FakeBatchAuto, _stub_batch)
by_attr = {c["attribute"]: c for c in cands}
check("stub batch: birthplace candidate", by_attr.get("birthplace", {}).get("value") == "Warsaw"
      and by_attr["birthplace"]["confidence"] == 0.9 and by_attr["birthplace"]["extractor"] == "local")
check("stub batch: dob synthesised from born-year", by_attr.get("dob", {}).get("value") == "1867")
check("stub batch: located_in duplicate dropped", "location" not in by_attr)
check("stub batch: quote is the sentence", all(c["quote"] == "Marie Curie was born in Warsaw in 1867." for c in cands))

def _stub_high():
    return loom_extract.get_extractor("local", threshold=0.95).extract("Marie Curie was born in Warsaw in 1867.")
check("stub batch: high threshold filters all", _stubbed(_FakeBatchAuto, _stub_high) == [])

def _stub_single():
    return loom_extract.get_extractor("local").extract("Marie Curie works at Sorbonne University.")
sc = _stubbed(_FakeSingleAuto, _stub_single)
check("stub single: tuple relation normalised, conf defaults 1.0",
      len(sc) == 1 and sc[0]["attribute"] == "employer" and sc[0]["value"] == "Sorbonne University" and sc[0]["confidence"] == 1.0)

# --- local extractor e2e (only when gliner2 importable) ---
if has_local:
    rc, out = run("ingest-text", "--text", doc, "--store", os.path.join(tmp, "localstore"), "--extractor", "local")
    check("local ingest-text candidate flows through gate", rc == 0 and out.get("extractor") == "local" and out.get("stored", 0) >= 1)
else:
    skip("local e2e (gliner2 not installed)")

print("ALL GATE TESTS PASSED")
