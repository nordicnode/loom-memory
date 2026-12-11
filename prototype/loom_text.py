"""Prose ingest: read lines, count what was skipped, then build a store.

Split out of `loom_core` in round 15; moved without a behaviour change.
"""
import csv
import os
import tempfile

import extractors as extractor_registry

from loom_build import ingest_csv
from loom_prose import (_COREF_PRONOUNS, MAX_REPORTED_UNMATCHED, _SENTENCE_SPLIT,
                        _is_negated, _match_sentence, _split_sentences, document_lines)
from loom_schema import is_hedged, is_pronoun_subject, load_aliases
from loom_store import (_append_provenance, _invalidate_cache, _now_iso, load_store)


def extract_text_facts(text, resolve_pronouns=False, extractor=extractor_registry.DEFAULT):
    """Pattern-based prose extraction. Returns (rows, stats).

    stats reports the honest accounting (lines / matched / unmatched) plus
    `unmatched_lines`: the line number and text of every line that produced
    no fact, so a user can fix that line instead of guessing why it vanished.
    An `entity | attribute | value` line is taken as a literal triple.

    A question line, a negated sentence, a hedged claim and a pronoun subject
    never become a fact (rounds 6 and 10): each is skipped, counted in
    `questions` / `negations` / `hedged` / `pronouns` and listed in
    `unmatched_lines` with a `reason`, so nothing is silent.

    `resolve_pronouns` is off by default and changes nothing when it is off.
    When it is on, a sentence that starts with he / she / they / it takes the
    single subject of the sentence before it in the SAME paragraph; the fact is
    marked `coref` (naming the antecedent) and counted in `coref`. A paragraph
    break, or two possible subjects, means no guess: the line is skipped and
    counted in `pronouns` as before (round-11 review).
    """
    rows, matched = [], 0
    questions = negations = hedged = pronouns = coref = skipped_nonfacts = 0
    lines, skipped_blocks, skipped_kinds = document_lines(text)
    unmatched_lines = []
    prev_subject, prev_para = None, None
    for lineno, ln, ln_para in lines:
        if ln_para != prev_para:
            # never resolve a pronoun across a paragraph break
            prev_subject = None
            prev_para = ln_para
        if " | " in ln:
            prev_subject = None
            parts = [x.strip() for x in ln.split(" | ")]
            if len(parts) == 3 and all(parts):
                rows.append({"entity": parts[0], "attribute": parts[1], "value": parts[2]})
                matched += 1
                continue
            unmatched_lines.append({"line": lineno, "text": ln, "reason": "bad-triple"})
            continue
        # round 10: one hedge anywhere in the line and nothing is stored, so no
        # hedge word can leak into an entity name ("Some", "Perhaps Lyon").
        # A hedge wins over pronoun resolution too (round 11).
        if is_hedged(ln):
            hedged += 1
            skipped_nonfacts += 1
            prev_subject = None
            unmatched_lines.append({"line": lineno, "text": ln, "reason": "hedged"})
            continue
        hit = False
        only_skipped, skipped_kind = True, None
        for sentence in _split_sentences(ln):
            if not sentence.strip():
                continue
            if sentence.strip().endswith("?"):
                questions += 1
                skipped_kind = "question"
                prev_subject = None
                continue
            if _is_negated(sentence):
                negations += 1
                skipped_kind = "negated"
                prev_subject = None
                continue
            got = _match_sentence(sentence)
            if got and all(is_pronoun_subject(g[0]) for g in got):
                # "She worked for Microsoft" names no entity. With
                # --resolve-pronouns it attaches to the one subject of the
                # sentence before it in the paragraph; otherwise the caller
                # must resolve the pronoun, so the sentence is skipped.
                antecedent = None
                if resolve_pronouns and str(got[0][0]).strip().strip(".,!?").lower() in _COREF_PRONOUNS:
                    antecedent = prev_subject
                if antecedent:
                    for _ent, a, v in got:
                        rows.append({"entity": antecedent, "attribute": a, "value": v,
                                     "coref": antecedent})
                    coref += len(got)
                    hit = True
                    only_skipped = False
                    prev_subject = antecedent
                    continue
                pronouns += 1
                skipped_kind = "pronoun"
                prev_subject = None
                continue
            only_skipped = False
            if got:
                ents = []
                for ent, a, v in got:
                    rows.append({"entity": ent, "attribute": a, "value": v})
                    if ent not in ents:
                        ents.append(ent)
                hit = True
                # one subject is the antecedent for the next sentence; two or
                # more is a guess, so there is none
                prev_subject = ents[0] if len(ents) == 1 else None
            else:
                prev_subject = None
        if hit:
            matched += 1
            continue
        entry = {"line": lineno, "text": ln,
                 "reason": skipped_kind if (only_skipped and skipped_kind) else "no-pattern"}
        if only_skipped and skipped_kind:
            skipped_nonfacts += 1
        unmatched_lines.append(entry)
    shown = unmatched_lines[:MAX_REPORTED_UNMATCHED]
    stats = {"lines": len(lines), "matched": matched, "unmatched": len(lines) - matched,
             "facts": len(rows), "questions": questions, "negations": negations,
             "hedged": hedged, "pronouns": pronouns, "coref": coref,
             "skipped_nonfacts": skipped_nonfacts, "skipped_blocks": skipped_blocks,
             "skipped_kinds": skipped_kinds, "extractor": extractor_registry.get(extractor).name,
             "extractor_version": extractor_registry.label(extractor),
             "unmatched_lines": shown}
    if len(unmatched_lines) > len(shown):
        stats["unmatched_lines_truncated"] = True
    return rows, stats


def _ingest_text_local(text, store, ext, min_confidence):
    """Local (GLiNER2) ingest: the model only proposes; every candidate
    is proven by gate.check against the source text before storage.
    Conflicts never overwrite (loom_gate._gate_write records them)."""
    import gate as gate_mod
    from extractors import LocalExtractor
    from loom_gate import _gate_build, _gate_write, grammar_attributes
    candidates = LocalExtractor(threshold=min_confidence).extract(text)
    exists = os.path.exists(os.path.join(store, "manifest.json"))
    aliases = load_aliases(store) if exists else {}
    known = set(grammar_attributes())
    if exists:
        man0, _ = load_store(store)
        known |= {str(a).lower() for a in man0["attrs"]}
    source = gate_mod.Source(text)
    accepted, rejected = [], []
    for i, cand in enumerate(candidates):
        reason, detail = gate_mod.check(cand, source, known, aliases, min_confidence)
        if reason:
            rejected.append({"index": i, "reason": reason, "detail": detail})
            continue
        key = str(cand.get("attribute") or "").strip().lower()
        accepted.append({"entity": str(cand.get("entity")).strip(),
                         "attribute": str(aliases.get(key, key)),
                         "value": str(cand.get("value")).strip(),
                         "quote": cand.get("quote")})
    wanted = {}
    for c in accepted:
        wanted.setdefault((c["entity"], c["attribute"]), []).append(c["value"])
    label = extractor_registry.label(ext.name)
    if not wanted:
        stored = 0
    elif exists:
        stored = _gate_write(store, wanted, label)
    else:
        fd, tmp = tempfile.mkstemp(suffix=".txt", prefix="loom_local_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            stored = _gate_build(store, wanted, label, tmp)
        finally:
            try: os.unlink(tmp)
            except OSError: pass
    lines = [ln for ln in str(text).splitlines() if ln.strip()]
    matched_quotes = {c["quote"] for c in accepted if c.get("quote")}
    matched = sum(1 for ln in lines if any(q and q in ln for q in matched_quotes))
    stats = {"lines": len(lines), "matched": matched,
             "unmatched": len(lines) - matched, "facts": stored,
             "extractor": ext.name, "extractor_version": label}
    persons = None
    try:
        persons = load_store(store)[0].get("n_persons")
    except Exception:
        persons = None
    return {"ok": True, "store": store, "extract": stats, "triples_csv": None,
            "persons": persons, "facts": stored, "accepted": len(accepted),
            "rejected": rejected, "extractor": ext.name,
            "extractor_version": label}


def ingest_text_content(text, store, resolve_pronouns=False,
                        extractor=extractor_registry.DEFAULT, merge=False,
                        min_confidence=0.6):
    # merge=True (web UI "add facts"): merge into an existing store
    # instead of replacing it with a fresh build.
    ext = extractor_registry.require(extractor)
    if ext.name == "local":
        return _ingest_text_local(text, store, ext, min_confidence)
    rows, stats = extract_text_facts(text, resolve_pronouns=resolve_pronouns,
                                     extractor=ext.name)
    if not rows:
        if stats["lines"] and stats["skipped_nonfacts"] == stats["lines"]:
            # every line is a question, a negative claim, a hedge or a pronoun
            # subject: the extractor read the input and found nothing to store.
            return {"ok": True, "store": store, "extract": stats, "triples_csv": None,
                    "persons": 0, "facts": 0, "extractor": ext.name,
                    "extractor_version": extractor_registry.label(ext.name),
                    "note": "no facts stored: every line is a question, a negative claim, "
                            "a hedged claim or a pronoun subject"}
        raise ValueError("no facts matched the built-in patterns "
                         f"(lines={stats['lines']}, unmatched={stats['unmatched']}); "
                         "use CSV triples ingest for arbitrary facts")
    # round 11: a coref row carries its antecedent; the CSV keeps the plain
    # triple, and the provenance gets one `coref` event per resolved fact, so
    # a query can say where the fact came from.
    coref_facts = [(r["entity"], r["attribute"], r["coref"]) for r in rows if r.get("coref")]
    plain = [{"entity": r["entity"], "attribute": r["attribute"], "value": r["value"]}
             for r in rows]
    if merge and os.path.exists(os.path.join(store, "manifest.json")):
        from loom_write import merge_csv
        fd, tmp = tempfile.mkstemp(suffix=".csv", prefix="loom_text_")
        try:
            with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["entity", "attribute", "value"])
                w.writeheader(); w.writerows(plain)
            summary = merge_csv(store, tmp)
        finally:
            try: os.unlink(tmp)
            except OSError: pass
        root_index = summary.get("root_index", 0) if isinstance(summary, dict) else 0
        for ent, a, antecedent in coref_facts:
            _append_provenance(store, {"ts": _now_iso(), "op": "coref", "entity": ent,
                                       "attribute": a, "antecedent": antecedent,
                                       "coref": antecedent, "source": None,
                                       "root_index": root_index})
        if coref_facts:
            _invalidate_cache(store)
        man_now, _ = load_store(store)
        return {"ok": True, "store": store, "extract": stats, "triples_csv": None,
                "persons": man_now.get("n_persons"), "facts": summary.get("facts", len(plain)),
                "merged": True, "overwritten": summary.get("overwritten", 0),
                "extractor": ext.name,
                "extractor_version": extractor_registry.label(ext.name)}
    triples = os.path.join(store + "_extracted.csv")
    parent = os.path.dirname(os.path.abspath(triples))
    os.makedirs(parent, exist_ok=True)
    with open(triples, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["entity", "attribute", "value"]); w.writeheader(); w.writerows(plain)
    summary = ingest_csv(triples, store, extractor=ext.name)
    for ent, a, antecedent in coref_facts:
        _append_provenance(store, {"ts": _now_iso(), "op": "coref", "entity": ent,
                                   "attribute": a, "antecedent": antecedent,
                                   "coref": antecedent, "source": os.path.basename(triples),
                                   "root_index": 0})
    if coref_facts:
        _invalidate_cache(store)
    return {"ok": True, "store": store, "extract": stats, "triples_csv": triples,
            "persons": summary["persons"], "facts": summary["facts"],
            "extractor": ext.name,
            "extractor_version": extractor_registry.label(ext.name)}


def ingest_text(text_path, store, resolve_pronouns=False,
                extractor=extractor_registry.DEFAULT, merge=False,
                min_confidence=0.6):
    return ingest_text_content(open(text_path, encoding="utf-8-sig").read(), store,
                               resolve_pronouns=resolve_pronouns, extractor=extractor,
                               merge=merge, min_confidence=min_confidence)
