"""Document-extraction cascade benchmark.

Builds a deterministic prose corpus (seed 20261210) from
data/wikidata_people.csv, renders birthplace/employer facts with a fixed set
of templates plus adversarial lines that carry no gold fact, then scores:

- grammar: raw candidates from loom_core.extract_text_facts
- local: raw GLiNER2 candidates, or None when gliner2 is not installed
- cascade: grammar + local (when available) candidates, deduplicated and
  validated by loom_gate against KNOWN_ATTRS

Scoring is per line on normalized (entity, attribute, value) triples: a
prediction only counts when it matches the gold triple of its own line.
Coverage is the share of gold-bearing lines that produced at least one
pre-gate candidate; recall/precision/false_facts describe accepted
(gate-passing) candidates scored against gold.
"""
import argparse
import csv
import importlib.util
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import loom_core
import loom_gate

SEED = 20261210
FULL_PERSONS = 400
QUICK_PERSONS = 40
KNOWN_ATTRS = {"birthplace", "employer", "dob", "founded", "headquarters",
               "capital", "population", "occupation", "location"}

_QCODE_RE = re.compile(r"Q\d+")
_YEAR_RE = re.compile(r"(\d{4})")


def _csv_path():
    here = Path(__file__).resolve().parent
    for cand in (here.parent / "data" / "wikidata_people.csv",
                 here / "data" / "wikidata_people.csv",
                 Path.cwd() / "data" / "wikidata_people.csv"):
        if cand.exists():
            return cand
    return here.parent / "data" / "wikidata_people.csv"


def _usable(value):
    v = " ".join(str(value or "").split())
    return bool(v) and _QCODE_RE.fullmatch(v) is None and any(c.isalpha() for c in v)


def _norm(value):
    v = str(value or "").lower().replace(chr(8217), "'").strip()
    v = " ".join(v.split())
    return v.strip(" .,\"'")


def _triple(entity, attribute, value):
    return (_norm(entity), str(attribute or "").strip().lower(), _norm(value))


def _load_persons(n_persons):
    with open(_csv_path(), encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    seen, persons = set(), []
    for r in rows:
        key = (r.get("person") or "").strip() or (r.get("personLabel") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        persons.append(r)
        if len(persons) >= n_persons:
            break
    return persons


def _year(rng, row):
    m = _YEAR_RE.match((row.get("dob") or "").strip())
    if m:
        return m.group(1)
    return str(rng.randint(1950, 2009))


def build_corpus(n_persons=FULL_PERSONS):
    rng = random.Random(SEED)
    persons = _load_persons(n_persons)
    lines, gold = [], {}
    for row in persons:
        name = " ".join((row.get("personLabel") or "").split())
        if not _usable(name):
            continue
        place = " ".join((row.get("birthPlaceLabel") or "").split())
        if _usable(place):
            t = rng.choice(["B1", "B2", "B3", "B4"])
            if t == "B1":
                line = f"{name} was born in {place}."
            elif t == "B2":
                _y = _year(rng, row)
                line = f"{name} was born in {place} in {_y}."
                gold[len(lines)] = {_triple(name, "birthplace", place),
                                    _triple(name, "dob", _y)}
                lines.append(line)
                continue
            elif t == "B3":
                line = f"{place} is the birthplace of {name}."
            else:
                line = f"Born in {place}, {name} later became known."
            gold[len(lines)] = {_triple(name, "birthplace", place)}
            lines.append(line)
        employer = " ".join((row.get("employerLabel") or "").split())
        if _usable(employer):
            t = rng.choice(["E1", "E2", "E3", "E4", "E5"])
            if t == "E1":
                line = f"{name} works at {employer}."
            elif t == "E2":
                line = f"{name} is employed by {employer}."
            elif t == "E3":
                line = f"{name} works for {employer}."
            elif t == "E4":
                line = f"{name} joined {employer} in {_year(rng, row)}."
            else:
                line = f"{employer} employs {name}."
            gold[len(lines)] = {_triple(name, "employer", employer)}
            lines.append(line)
    usable = [r for r in persons
              if _usable(r.get("personLabel"))
              and (_usable(r.get("birthPlaceLabel")) or _usable(r.get("employerLabel")))]
    adv_templates = [
        lambda n, p, e: f"{n} never worked for {e}.",
        lambda n, p, e: f"{n} no longer works at {e}.",
        lambda n, p, e: f"{n} may have been born in {p}.",
        lambda n, p, e: f"Was {n} born in {p}?",
        lambda n, p, e: f"She was born in {p}.",
    ]
    for i in range(15):
        row = usable[i % len(usable)] if usable else None
        if row is None:
            break
        n = " ".join((row.get("personLabel") or "").split())
        p = " ".join((row.get("birthPlaceLabel") or "").split())
        e = " ".join((row.get("employerLabel") or "").split())
        line = adv_templates[i % len(adv_templates)](n, p, e)
        if "{n}" not in line and "{p}" not in line and "{e}" not in line:
            lines.append(line)
    return lines, gold


def _round4(x):
    return round(float(x), 4)


def _score(pred_by_line, gold, gold_facts):
    tp = fp = facts = 0
    for idx, triples in pred_by_line.items():
        uniq = set(triples)
        facts += len(uniq)
        good = gold.get(idx, set())
        tp += len(uniq & good)
        fp += len(uniq - good)
    recall = tp / gold_facts if gold_facts else 0.0
    precision = tp / facts if facts else 0.0
    return recall, precision, facts, tp, fp


def _grammar_candidates(lines):
    by_line, candidates, line_of = {}, [], {}
    for idx, line in enumerate(lines):
        rows, _stats = loom_core.extract_text_facts(line)
        triples = []
        for row in rows or []:
            cand = {"entity": str(row.get("entity", "")).strip(),
                    "attribute": str(row.get("attribute", "")).strip(),
                    "value": str(row.get("value", "")).strip(),
                    "quote": line, "confidence": 1.0, "extractor": "grammar"}
            if not cand["entity"] or not cand["attribute"] or not cand["value"]:
                continue
            line_of[id(cand)] = idx
            candidates.append(cand)
            triples.append(_triple(cand["entity"], cand["attribute"], cand["value"]))
        by_line[idx] = triples
    return candidates, line_of, by_line


def _gliner2_available():
    try:
        return importlib.util.find_spec("gliner2") is not None
    except Exception:
        return False


def _local_candidates(lines):
    import loom_extract
    extractor = loom_extract.get_extractor("local")
    by_line, candidates, line_of = {}, [], {}
    # One batched extract over the whole corpus instead of one model
    # call per line (order of a minute either way at 694 lines, but the
    # batched path is the one production ingest uses). Each candidate's
    # quote is a sentence segment of its source line; map it back to
    # the line containing that quote (falling back to entity+value).
    text = "\n".join(lines)
    for cand in extractor.extract(text) or []:
        c = {"entity": str(cand.get("entity", "")).strip(),
             "attribute": str(cand.get("attribute", "")).strip(),
             "value": str(cand.get("value", "")).strip(),
             "quote": "",
             "confidence": cand.get("confidence", 1.0),
             "extractor": "local"}
        if not c["entity"] or not c["attribute"] or not c["value"]:
            continue
        quote = str(cand.get("quote") or "")
        idx = next((i for i, ln in enumerate(lines) if quote and quote in ln), None)
        if idx is None:
            idx = next((i for i, ln in enumerate(lines)
                        if c["entity"] in ln and c["value"] in ln), None)
        if idx is None:
            continue
        c["quote"] = lines[idx]
        line_of[id(c)] = idx
        candidates.append(c)
        by_line.setdefault(idx, []).append(
            _triple(c["entity"], c["attribute"], c["value"]))
    return candidates, line_of, by_line


def _metrics(recall, precision, facts):
    return {"recall": _round4(recall), "precision": _round4(precision),
            "facts": int(facts)}


def run_bench_docs(quick=False, extractor="grammar"):
    if extractor is None or (isinstance(extractor, str) and not extractor.strip()):
        extractor = "grammar"
    key = str(extractor).strip().lower()
    if key in ("gliner2", "gliner"):
        key = "local"
    if key not in ("grammar", "local"):
        raise ValueError("unknown extractor %r; known extractors: grammar, local"
                         % (extractor,))
    lines, gold = build_corpus(QUICK_PERSONS if quick else FULL_PERSONS)
    text = "\n".join(lines)
    gold_facts = sum(len(v) for v in gold.values())

    grammar_cands, grammar_line_of, grammar_by_line = _grammar_candidates(lines)
    g_recall, g_precision, g_facts, _gtp, _gfp = _score(
        grammar_by_line, gold, gold_facts)
    grammar_metrics = _metrics(g_recall, g_precision, g_facts)

    local_metrics = None
    local_cands, local_line_of = [], {}
    local_note = None
    if _gliner2_available():
        try:
            local_cands, local_line_of, local_by_line = _local_candidates(lines)
            l_recall, l_precision, l_facts, _ltp, _lfp = _score(
                local_by_line, gold, gold_facts)
            local_metrics = _metrics(l_recall, l_precision, l_facts)
        except Exception as exc:
            local_cands, local_line_of = [], {}
            local_note = ("local extractor unavailable at runtime: %s; "
                          "cascade ran grammar-only" % (exc,))
    else:
        local_note = ("local extractor skipped: gliner2 not installed "
                      "(pip install \"loom-memory[extract]\")")

    if key == "local":
        stages = [(local_cands, local_line_of), (grammar_cands, grammar_line_of)]
    else:
        stages = [(grammar_cands, grammar_line_of), (local_cands, local_line_of)]
    # Dedup by (entity, value, quote) keeping the highest-confidence
    # attribute: extractors disagreeing with themselves about the
    # relation for one pair ("Paris is the capital of France" ->
    # capital/founded/location/headquarters) should contribute their
    # best guess only, not every guess. Grammar candidates carry
    # confidence 1.0, so grammar-first stage order still wins ties.
    best_by_pair = {}
    covered_gold_lines = set()
    for cands, line_of in stages:
        for cand in cands:
            idx = line_of[id(cand)]
            if idx in gold:
                covered_gold_lines.add(idx)
            pair = (cand["entity"], cand["value"], cand["quote"])
            conf = cand.get("confidence", 1.0)
            try:
                conf_f = float(conf)
            except (TypeError, ValueError):
                conf_f = 1.0
            prev = best_by_pair.get(pair)
            if prev is None or conf_f > prev[0]:
                best_by_pair[pair] = (conf_f, cand, idx)
    cascade_cands, cascade_line_of = [], {}
    for _conf, cand, idx in best_by_pair.values():
        cascade_line_of[id(cand)] = idx
        cascade_cands.append(cand)

    gate = loom_gate.validate_candidates(
        text, cascade_cands, known_attrs=KNOWN_ATTRS, threshold=0.5)
    accepted = gate["accepted"]
    rejected_by_reason = dict(sorted(
        Counter(r["reason"] for r in gate["rejected"]).items()))
    accepted_by_line = {}
    for cand in accepted:
        idx = cascade_line_of[id(cand)]
        accepted_by_line.setdefault(idx, []).append(
            _triple(cand["entity"], cand["attribute"], cand["value"]))
    c_recall, c_precision, _c_facts, _ctp, c_fp = _score(
        accepted_by_line, gold, gold_facts)
    coverage = len(covered_gold_lines) / len(gold) if gold else 0.0

    cascade = {
        "coverage": _round4(coverage),
        "recall": _round4(c_recall),
        "precision": _round4(c_precision),
        "false_facts": int(c_fp),
        "accepted": int(len(accepted)),
        "rejected_by_reason": rejected_by_reason,
    }
    if local_note:
        cascade["local_note"] = local_note
    return {
        "lines": int(len(lines)),
        "gold_facts": int(gold_facts),
        "grammar": grammar_metrics,
        "local": local_metrics,
        "cascade": cascade,
    }


def main(argv=None):
    p = argparse.ArgumentParser(prog="bench_docs",
                                description="document-extraction cascade benchmark")
    p.add_argument("--quick", action="store_true",
                   help="smoke run on the first %d persons" % QUICK_PERSONS)
    p.add_argument("--extractor", default="grammar", choices=["grammar", "local"],
                   help="first cascade stage (default grammar)")
    p.add_argument("--pretty", action="store_true", help="indent JSON output")
    args = p.parse_args(argv)
    result = run_bench_docs(quick=args.quick, extractor=args.extractor)
    print(json.dumps(result, indent=2 if args.pretty else None, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
