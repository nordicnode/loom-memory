"""Document-corpus benchmark: how much of a real document corpus LOOM reads.

`benchmark/docs_corpus.jsonl` holds labelled document lines: one JSON object per
line with `doc` (the document it came from), `text` (the line) and `facts` (the
triples that line must store, an empty list when it must store nothing).

`loom bench-docs` prepares every line exactly as `ingest-text` does (markdown
blocks skipped, bullet markers stripped), runs the prose extractor, and reports:

  recall      of the facts a line states, the share that was stored (mean over
              the lines that state at least one fact)
  precision   of the facts that were stored, the share the corpus states
  false_facts facts stored where the corpus states none
  coverage    share of lines that state a fact

A missed fact is a miss, never a wrong fact: recall can fall, precision and
`false_facts` say whether anything wrong entered the store (round-14 review).
"""
import json
import os
import time
from collections import defaultdict

import extractors
import loom_core

CORPUS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "benchmark", "docs_corpus.jsonl")


def load_corpus(path):
    items = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def _triples(rows):
    out = set()
    for r in rows:
        out.add((str(r.get("entity")), str(r.get("attribute")), str(r.get("value"))))
    return out


def run(path=None, extractor="grammar"):
    """Measure one extractor on the corpus, and report each stage it ran.

    The result names the extractor and lists its stages, so a later cascade
    (a local model for the lines the grammar missed, then an LLM) fits the same
    shape without changing the numbers a caller already reads. This round has
    one stage, the grammar, and its coverage is the number to move in round 16
    (round-15 review).
    """
    ext = extractors.require(extractor)
    path = path or CORPUS
    t0 = time.time()
    if not os.path.exists(path):
        raise FileNotFoundError(f"no corpus at {path}")
    items = load_corpus(path)
    per_doc = defaultdict(int)
    lines = with_facts = 0
    exp_total = got_total = false_total = missed_total = 0
    missed, false_examples = [], []
    for item in items:
        lines += 1
        per_doc[str(item.get("doc") or "corpus")] += 1
        expected = {tuple(str(x) for x in t) for t in (item.get("facts") or [])}
        prepared, _skipped, _kinds = loom_core.document_lines(str(item.get("text") or ""))
        text = "\n".join(p[1] for p in prepared)
        if ext.name == "local" and text:
            from extractors import LocalExtractor
            rows = LocalExtractor(threshold=0.5).extract(text)
        else:
            rows, _stats = loom_core.extract_text_facts(text, extractor=ext.name) if text else ([], {})
        got = _triples(rows)
        exp_total += len(expected)
        got_total += len(got)
        hits = got & expected
        false_total += len(got - expected)
        missed_total += len(expected - got)
        if expected:
            with_facts += 1
            if len(got - expected) == 0 and len(expected - got) and len(missed) < 8:
                missed.append({"text": item.get("text"), "missing": sorted(expected - got)})
        for extra in sorted(got - expected):
            if len(false_examples) < 8:
                false_examples.append({"text": item.get("text"), "stored": list(extra)})
        item["_hit"] = len(hits)
        item["_exp"] = len(expected)
    recall = (sum(min(i["_hit"], i["_exp"]) / i["_exp"] for i in items if i["_exp"]) / with_facts
              if with_facts else 0.0)
    precision = (exp_total - missed_total) / got_total if got_total else 1.0
    coverage = round(with_facts / lines, 4) if lines else 0.0
    stages = [{"name": ext.name, "tier": ext.tier, "lines_matched": with_facts,
               "lines": lines, "coverage": coverage}]
    return {"ok": True, "corpus": path, "extractor": ext.name,
            "extractor_version": extractors.label(ext.name),
            "stages": stages, "lines": lines, "documents": len(per_doc),
            "lines_with_facts": with_facts,
            "expected_facts": exp_total, "stored_facts": got_total,
            "recall": round(recall, 4), "precision": round(precision, 4),
            "false_facts": false_total, "missed_facts": missed_total,
            "coverage": coverage,
            "by_document": dict(sorted(per_doc.items())),
            "missed": missed, "false_examples": false_examples,
            "elapsed_s": round(time.time() - t0, 3)}
