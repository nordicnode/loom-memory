"""Round-15 tests: the extractor registry, the verification gate and conflicts.

Run: python3 prototype/test_gate.py
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import extractors
import gate
import loom_core

CLI = [sys.executable, os.path.join(HERE, "loom_cli.py")]
TMP = tempfile.mkdtemp(prefix="loom_gate_test_")


def run(*args):
    r = subprocess.run(CLI + list(args), capture_output=True, text=True, timeout=300)
    out = {}
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            out = json.loads(line)
            break
        except Exception:
            continue
    return r.returncode, out, (r.stdout or "") + (r.stderr or "")


def check(name, cond, detail=None):
    print(("PASS" if cond else "FAIL"), name, "" if cond or detail is None else f":: {detail}")
    assert cond, f"{name} :: {detail}" if detail is not None else name


def write(name, text):
    p = os.path.join(TMP, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def val(store, ent, attr):
    return run("query", "--store", store, "--entity", ent, "--attr", attr)[1].get("value")


TEXT = ("Marie Curie was born in Warsaw.\n"
        "Acme Corp is headquartered in Boston.\n"
        "Lyon is in France.\n")
SRC = write("src.txt", TEXT)

# G1: the registry names the three tiers and says which are installed.
r = extractors.describe()
names = {e["name"]: e for e in r["extractors"]}
check("G1 grammar is installed and is the default",
      names["grammar"]["installed"] is True and names["grammar"]["default"] is True
      and r["default"] == "grammar", r)
import importlib.util as _ilu
_local_avail = _ilu.find_spec("gliner2") is not None
check("G1 local installed iff gliner2 importable, llm declared only",
      names["local"]["installed"] is _local_avail and names["llm"]["installed"] is False
      and "pip install" in names["local"]["install"], names["local"])
rc, d, raw = run("extractors")
check("G1 `loom extractors` prints the registry", rc == 0 and len(d["extractors"]) == 3, raw[-200:])

# G2: an unknown extractor is a usage error that names the alternatives.
rc, d, raw = run("ingest-text", "--text", SRC, "--store", os.path.join(TMP, "x"), "--extractor", "nope")
check("G2 an unknown extractor exits 2 and names the alternatives",
      rc == 2 and "grammar" in raw and "Traceback" not in raw, raw[-200:])
rc, d, raw = run("bench-docs", "--json", "--extractor", "local")
if _local_avail:
    check("G2 installed local backend runs the bench", rc == 0 and d.get("extractor") == "local", raw[-200:])
else:
    check("G2 a declared backend that is not installed says how to install it",
          rc == 2 and "install" in raw.lower() and "Traceback" not in raw, raw[-200:])

# G3: the report names the extractor that produced the facts.
S = os.path.join(TMP, "g3")
rc, d, raw = run("ingest-text", "--text", SRC, "--store", S, "--extractor", "grammar")
check("G3 ingest-text reports the extractor",
      rc == 0 and d.get("extractor") == "grammar" and d["extract"]["extractor"] == "grammar",
      {k: v for k, v in (d or {}).items() if k != "extract"})
check("G3 facts still land", val(S, "Marie Curie", "birthplace") == "Warsaw")

# G4: the three text rules, checked directly and through the CLI.
src = gate.Source(TEXT)
base = {"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
        "quote": "Marie Curie was born in Warsaw."}
known = set(loom_core.grammar_attributes())
check("G4 a proven candidate is accepted", gate.check(base, src, known) == (None, None),
      gate.check(base, src, known))
c = dict(base, quote="Marie Curie was born in Krakow.")
check("G4 a quote that is not in the text is rejected",
      gate.check(c, src, known)[0] == "quote-not-in-text")
c = dict(base, value="Krakow")
check("G4 a value that is not inside the quote is rejected",
      gate.check(c, src, known)[0] == "value-not-in-quote")
c = dict(base, entity="Irene Curie")
check("G4 an entity that is not inside the quote is rejected",
      gate.check(c, src, known)[0] == "entity-not-in-quote")
c = dict(base, quote="MARIE CURIE was born in Warsaw.")  # case only: still the source
check("G4 case and whitespace are normalised, nothing else",
      gate.check(c, src, known) == (None, None))
c = dict(base, quote="Marie Curie was born in Warsaw in 1867.")
check("G4 a quote with one extra word is not the source, so it is rejected",
      gate.check(c, src, known)[0] == "quote-not-in-text")

# G5: the sentence shape rules. The quote must be in the text first, so each
# case gets a source that really says it.
nsrc = gate.Source("Marie Curie was not born in Warsaw.\n"
                   "Marie Curie was possibly born in Warsaw.\n"
                   "Was Marie Curie born in Warsaw?\n"
                   "She worked for Acme Corp.\n")
c = dict(base, quote="Marie Curie was not born in Warsaw.")
check("G5 a negated quote is rejected", gate.check(c, nsrc, known)[0] == "negated",
      gate.check(c, nsrc, known))
c = dict(base, quote="Marie Curie was possibly born in Warsaw.")
check("G5 a hedged quote is rejected", gate.check(c, nsrc, known)[0] == "hedged")
c = dict(base, quote="Was Marie Curie born in Warsaw?")
check("G5 a question is rejected", gate.check(c, nsrc, known)[0] == "question")
c = {"entity": "Acme Corp", "attribute": "employer", "value": "Acme Corp",
     "quote": "She worked for Acme Corp."}
check("G5 a bare pronoun subject is rejected", gate.check(c, nsrc, known)[0] == "pronoun")
c = dict(base, confidence=0.2)
check("G5 confidence below the threshold is rejected",
      gate.check(c, src, known)[0] == "low-confidence")
c = {"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw"}
check("G5 a candidate with no quote is incomplete",
      gate.check(c, src, known)[0] == "incomplete-candidate")

# G6: the schema rule, with a hint and an opt-in.
U = os.path.join(TMP, "g6")
cand = write("mascot.json", json.dumps([{"entity": "Lyon", "attribute": "mascot",
                                        "value": "France", "quote": "Lyon is in France."}]))
rc, d, raw = run("ingest-triples", "--text", SRC, "--candidates", cand, "--store", U)
rej = (d or {}).get("rejected") or [{}]
check("G6 an unknown attribute is rejected with a reason and a hint",
      rc == 0 and rej[0].get("reason") == "unknown-attribute"
      and ("did you mean" in str(rej[0].get("detail"))
           or "known attribute" in str(rej[0].get("detail"))), rej[0])
check("G6 a rejection stores nothing", val(U, "Lyon", "mascot") is None)
rc, d, raw = run("ingest-triples", "--text", SRC, "--candidates", cand, "--store", U,
                 "--create-attribute")
check("G6 --create-attribute stores the fact", rc == 0 and val(U, "Lyon", "mascot") == "France", d)

# G7: rejected candidates never reach the store, and the count says so.
R = os.path.join(TMP, "g7")
mixed = write("mixed.json", json.dumps([
    {"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
     "quote": "Marie Curie was born in Warsaw."},
    {"entity": "Marie Curie", "attribute": "birthplace", "value": "Krakow",
     "quote": "Marie Curie was born in Krakow."},
]))
rc, d, raw = run("ingest-triples", "--text", SRC, "--candidates", mixed, "--store", R)
check("G7 the result counts candidates, stored facts and rejections",
      rc == 0 and d["candidates"] == 2 and d["stored"] == 1 and d["rejected_count"] == 1
      and d["rejected"][0]["reason"] == "quote-not-in-text", d)
check("G7 the rejected value is not in the store", val(R, "Marie Curie", "birthplace") == "Warsaw")

# G8: a conflict is marked, never overwritten.
C = os.path.join(TMP, "g8")
run("ingest", "--csv", write("c.csv", "entity,attribute,value\nParis,population,2000000\n"),
    "--store", C)
conf = write("conf.json", json.dumps([{"entity": "Paris", "attribute": "population",
                                      "value": "3000000",
                                      "quote": "Paris has a population of 3000000."}]))
ct = write("conf.txt", "Paris has a population of 3000000.\n")
rc, d, raw = run("ingest-triples", "--text", ct, "--candidates", conf, "--store", C)
r = run("query", "--store", C, "--entity", "Paris", "--attr", "population")[1]
check("G8 a contradicting fact is marked multi-valued, not overwritten",
      r.get("how") == "ambiguous" and r.get("multi_valued") is True, r)
ex = run("explain", "--store", C, "--entity", "Paris", "--attr", "population")[1]
values = [v for item in ex.get("history") or [] for v in (item.get("values") or [])]
check("G8 both values are in the write log",
      "2000000" in values and "3000000" in values, ex.get("history"))
# the ambiguity flag is per fact, not per root, so an older root abstains too:
# it may answer the one stored value, but it must never pick one of two
r0 = run("query", "--store", C, "--entity", "Paris", "--attr", "population", "--root", "0")[1]
check("G8 an older root never turns a conflict into a guess",
      r0.get("how") == "ambiguous" or r0.get("value") == "2000000", r0)

# G9: per-extractor provenance in the answer, stats and explain.
prov = (run("query", "--store", R, "--entity", "Marie Curie", "--attr", "birthplace")[1]
        .get("provenance") or {})
check("G9 a query names the extractor that proposed the fact",
      prov.get("extractor") == "grammar/15", prov)
st = run("stats", "--store", R)[1]
check("G9 stats counts live facts by extractor",
      (st.get("by_extractor") or {}).get("grammar/15") == 1, st.get("by_extractor"))
hist = run("explain", "--store", R, "--entity", "Marie Curie", "--attr", "birthplace")[1]
check("G9 explain shows the extractor per version",
      all(("extractor" in item) for item in hist.get("history") or []), hist.get("history"))

# G10: the batch path keeps one root and stays cheap.
B = os.path.join(TMP, "g10")
lines = ["Thing%d is in Country%d." % (i, i % 7) for i in range(500)]
bt = write("bulk.txt", "\n".join(lines) + "\n")
bc = write("bulk.json", json.dumps([{"entity": "Thing%d" % i, "attribute": "located_in",
                                     "value": "Country%d" % (i % 7),
                                     "quote": lines[i]} for i in range(500)]))
rc, d, raw = run("ingest-triples", "--text", bt, "--candidates", bc, "--store", B)
check("G10 500 candidates go in as one write", rc == 0 and d["stored"] == 500
      and run("stats", "--store", B)[1].get("roots") == 1, d)
check("G10 the facts answer", val(B, "Thing123", "located_in") == "Country4")

# G11: bench-docs reports the stage it ran and the extractor.
rc, bd, raw = run("bench-docs", "--json", "--extractor", "grammar")
check("G11 bench-docs names the extractor and its stage",
      rc == 0 and bd.get("extractor") == "grammar"
      and isinstance(bd.get("stages"), list) and bd["stages"][0]["name"] == "grammar"
      and bd["stages"][0]["coverage"] == bd["coverage"], {k: bd.get(k) for k in ("extractor", "stages")})
check("G11 the cascade does not change the numbers yet",
      bd.get("coverage") == 0.5808 and bd.get("recall") == 1.0 and bd.get("false_facts") == 0,
      {k: bd.get(k) for k in ("coverage", "recall", "false_facts")})

# R16 integration: a bad-quote candidate must not disable the
# unknown-attribute check for the rest of a batch (gate.check is
# per-candidate; this pins that behaviour).
_src = gate.Source("Marie Curie was born in Warsaw.\n")
_r1, _d1 = gate.check({"entity": "Marie Curie", "attribute": "birthplace", "value": "Warsaw",
                       "quote": "Fabricated quote entirely.", "confidence": 0.9}, _src, {"birthplace"})
_r2, _d2 = gate.check({"entity": "Marie Curie", "attribute": "favorite_color", "value": "Warsaw",
                       "quote": "Marie Curie was born in Warsaw.", "confidence": 0.9}, _src, {"birthplace"})
check("R16 bad quote does not disable unknown-attr for batch",
      _r1 == "quote-not-in-text" and _r2 == "unknown-attribute", (_r1, _d1, _r2, _d2))

# R16 integration: LocalExtractor normalisation with a stub model
# (runs without gliner2 installed; the real model is exercised only
# where gliner2 is present).
import types as _types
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
    fake = _types.ModuleType("gliner2")
    fake.AutoExtractor = auto_cls
    sys.modules["gliner2"] = fake
    extractors._MODEL_CACHE.update({"cls": None, "model": None})
    try:
        return fn()
    finally:
        sys.modules.pop("gliner2", None)
        extractors._MODEL_CACHE.update({"cls": None, "model": None})

_cands = _stubbed(_FakeBatchAuto, lambda: extractors.LocalExtractor().extract("Marie Curie was born in Warsaw in 1867."))
_by_attr = {c["attribute"]: c for c in _cands}
check("R16 stub batch: birthplace candidate",
      _by_attr.get("birthplace", {}).get("value") == "Warsaw" and _by_attr["birthplace"]["confidence"] == 0.9)
check("R16 stub batch: dob synthesised from born-year", _by_attr.get("dob", {}).get("value") == "1867")
check("R16 stub batch: located_in duplicate dropped", "location" not in _by_attr)
check("R16 stub batch: high threshold filters all",
      _stubbed(_FakeBatchAuto, lambda: extractors.LocalExtractor(threshold=0.95).extract("Marie Curie was born in Warsaw in 1867.")) == [])
_sc = _stubbed(_FakeSingleAuto, lambda: extractors.LocalExtractor().extract("Marie Curie works at Sorbonne University."))
check("R16 stub single: tuple relation normalised, conf defaults 1.0",
      len(_sc) == 1 and _sc[0]["attribute"] == "employer" and _sc[0]["value"] == "Sorbonne University" and _sc[0]["confidence"] == 1.0)

print("\nALL GATE TESTS PASSED")
