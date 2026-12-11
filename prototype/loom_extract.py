"""LOOM extractor registry: grammar, local (GLiNER2) and declared-only LLM.

Every extractor returns candidate dicts of the form:
{"entity", "attribute", "value", "quote", "confidence", "extractor"}.
Candidates are meant to be validated by loom_gate before storage.
This module never imports gliner2 at top level: the local extractor
loads it lazily on first use and raises RuntimeError with an install
hint when it is missing.
"""
import importlib.util
import inspect
import re
import sys

LOCAL_INSTALL_HINT = 'pip install "loom-memory[extract]"'
LOCAL_MODEL_ID = "fastino/gliner2.5-small-v1"

RELATION_MAP = {
    "born_in": "birthplace",
    "works_for": "employer",
    "employed_by": "employer",
    "founded_in": "founded",
    "located_in": "location",
    "headquartered_in": "headquarters",
    "capital_of": "capital",
}
REL = RELATION_MAP

__all__ = [
    "extractors",
    "get_extractor",
    "extract_facts",
    "GrammarExtractor",
    "LocalExtractor",
    "LLMExtractor",
    "RELATION_MAP",
    "REL",
    "LOCAL_INSTALL_HINT",
    "LOCAL_MODEL_ID",
]

_MODEL_CACHE = {"cls": None, "model": None}

_ABBREV = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs",
           "etc", "e.g", "i.e"}

_BORN_YEAR_RE = re.compile(r"\bborn\b[^.!?\n]{0,80}?\b(\d{4})\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"\d{4}")


def _gliner2_installed():
    if "gliner2" in sys.modules:
        return True
    try:
        return importlib.util.find_spec("gliner2") is not None
    except Exception:
        return False


def extractors():
    """Registry of known extractors.

    Returns [{"name", "installed", "default", "install_hint",
    "description"}] for grammar (installed, default), local (installed
    when gliner2 is importable) and llm (declared only, never installed).
    """
    return [
        {"name": "grammar", "installed": True, "default": True,
         "install_hint": "",
         "description": "Built-in regex extractor wrapping "
                        "loom_core.extract_text_facts (no extra dependencies)."},
        {"name": "local", "installed": _gliner2_installed(), "default": False,
         "install_hint": LOCAL_INSTALL_HINT,
         "description": "Local GLiNER2 relation extraction on CPU "
                        "(fastino/gliner2.5-small-v1)."},
        {"name": "llm", "installed": False, "default": False,
         "install_hint": "",
         "description": "LLM-based extractor (declared only; not implemented)."},
    ]


def _split_sentences(text):
    """Split text into (start, end, sentence) spans preserving offsets.

    sentence is always text[start:end], an exact substring of text.
    Boundaries are terminal punctuation followed by whitespace/end and
    newlines, with a small abbreviation guard (Dr., Mr., initials).
    """
    spans = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ".!?":
            j = i + 1
            while j < n and text[j] in ".!?":
                j += 1
            is_boundary = j >= n or text[j].isspace()
            if ch == "." and j == i + 1 and is_boundary:
                k = i
                while k > start and text[k - 1].isalpha():
                    k -= 1
                token = text[k:i].lower()
                if token in _ABBREV:
                    is_boundary = False
                elif len(token) == 1:
                    # Initial vs sentence-final single letter (see
                    # loom_prose._sentence_segments): "for Y. Marie"
                    # ends a sentence; "Martin M. Wattenberg" does not.
                    p = k - 1
                    while p >= start and not text[p].isalpha():
                        p -= 1
                    prev_end = p + 1
                    while p >= start and text[p].isalpha():
                        p -= 1
                    prev = text[p + 1:prev_end]
                    if not prev or prev[:1].isupper():
                        is_boundary = False
            if is_boundary:
                spans.append((start, j))
                start = j
                i = j
                continue
            i = j
            continue
        if ch == "\n":
            spans.append((start, i))
            start = i + 1
            i += 1
            continue
        i += 1
    if start < n:
        spans.append((start, n))
    out = []
    for s, e in spans:
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s < e:
            out.append((s, e, text[s:e]))
    return out


def _find_quote(text, entity, value):
    sentences = [sent for _, _, sent in _split_sentences(text)]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for cand in sentences + lines:
        if entity in cand and value in cand:
            return cand
    for cand in sentences + lines:
        if entity in cand:
            return cand
    for cand in sentences + lines:
        if value in cand:
            return cand
    if sentences:
        return sentences[0]
    if lines:
        return lines[0]
    return text.strip()


def _clean_entity(raw):
    raw = "" if raw is None else str(raw).strip()
    try:
        from loom_prose import _clean_entity as _ce
        return _ce(raw)
    except Exception:
        return raw.strip(",").strip()


def _clean_value(raw):
    raw = "" if raw is None else str(raw).strip()
    try:
        from loom_prose import _clean_value as _cv
        return _cv(raw)
    except Exception:
        return raw.strip(",").strip()


def _as_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _endpoint(value):
    if isinstance(value, dict):
        text = None
        for key in ("text", "entity", "value", "name"):
            if value.get(key) is not None:
                text = value.get(key)
                break
        conf = _as_float(value.get("confidence", value.get("score")))
        return (None if text is None else str(text)), conf
    if value is None:
        return None, None
    return str(value), None


def _parse_relation(item):
    """Normalize one GLiNER2 relation item to (head, tail, confidence)."""
    head_text = tail_text = None
    conf = None
    if isinstance(item, dict):
        head_src = None
        tail_src = None
        for key in ("head", "source", "subject", "entity", "head_text"):
            if item.get(key) is not None:
                head_src = item.get(key)
                break
        for key in ("tail", "target", "object", "value", "tail_text"):
            if item.get(key) is not None:
                tail_src = item.get(key)
                break
        head_text, head_conf = _endpoint(head_src)
        tail_text, tail_conf = _endpoint(tail_src)
        direct = _as_float(item.get("confidence", item.get("score")))
        confs = [c for c in (head_conf, tail_conf, direct) if c is not None]
        conf = min(confs) if confs else None
    elif isinstance(item, (list, tuple)) and len(item) >= 2:
        head_text = str(item[0])
        tail_text = str(item[1])
        for extra in item[2:]:
            if isinstance(extra, dict):
                extra_conf = _as_float(extra.get("confidence",
                                                 extra.get("score")))
                if extra_conf is not None:
                    conf = extra_conf if conf is None else min(conf, extra_conf)
            else:
                extra_conf = _as_float(extra)
                if extra_conf is not None:
                    conf = extra_conf if conf is None else min(conf, extra_conf)
    else:
        return None
    if head_text is None or tail_text is None:
        return None
    head_text = str(head_text).strip()
    tail_text = str(tail_text).strip()
    if not head_text or not tail_text:
        return None
    return head_text, tail_text, conf


def _relations_dict(result):
    if not isinstance(result, dict):
        return {}
    rels = None
    for key in ("relation_extraction", "relations"):
        if isinstance(result.get(key), dict):
            rels = result.get(key)
            break
    if rels is None:
        rels = result
    return {str(k).strip().lower(): v for k, v in rels.items()
            if isinstance(v, (list, tuple))}


def _normalize_batch(results, n):
    if results is None:
        return [{} for _ in range(n)]
    if isinstance(results, dict):
        items = [results]
    elif isinstance(results, (list, tuple)):
        items = list(results)
    else:
        items = [results]
    if len(items) < n:
        items = items + [{} for _ in range(n - len(items))]
    return items[:n] if n else items


def _dob_candidates(sentence, sent_candidates):
    """Extra dob candidates: born ... YYYY near a relation head."""
    heads = []
    seen_heads = set()
    for cand in sent_candidates:
        entity = cand.get("entity")
        if entity and entity not in seen_heads:
            seen_heads.add(entity)
            heads.append((entity, cand.get("confidence")))
    if not heads:
        return []
    matches = list(_BORN_YEAR_RE.finditer(sentence))
    if not matches:
        return []
    out = []
    for entity, conf in heads:
        pos = sentence.find(entity)
        if pos < 0:
            continue
        head_start, head_end = pos, pos + len(entity)
        for m in matches:
            m_start, m_end = m.start(), m.end()
            if m_start < head_end and head_start < m_end:
                gap = 0
            elif m_end <= head_start:
                gap = head_start - m_end
            else:
                gap = m_start - head_end
            if gap <= 100:
                out.append({"entity": entity, "attribute": "dob",
                            "value": m.group(1), "quote": sentence,
                            "confidence": 1.0 if conf is None else conf,
                            "extractor": "local"})
                break
    return out


class GrammarExtractor:
    """Wraps loom_core.extract_text_facts with quote/confidence added."""

    name = "grammar"

    def __init__(self, threshold=0.5):
        self.threshold = float(threshold)

    def extract(self, text, threshold=None):
        if text is None:
            return []
        text = str(text)
        effective = self.threshold if threshold is None else float(threshold)
        import loom_core
        # extract_text_facts is line-oriented (patterns anchor per line);
        # run it per sentence so multi-fact paragraphs still match.
        rows = []
        for _s, _e, _sent in _split_sentences(text):
            s_rows, _s_stats = loom_core.extract_text_facts(_sent)
            rows.extend(s_rows or [])
        if not rows:
            rows, _stats = loom_core.extract_text_facts(text)
        out = []
        for row in rows or []:
            entity = str(row.get("entity", "")).strip()
            attribute = str(row.get("attribute", "")).strip()
            value = str(row.get("value", "")).strip()
            if not entity or not attribute or not value:
                continue
            cand = {"entity": entity, "attribute": attribute, "value": value,
                    "quote": _find_quote(text, entity, value),
                    "confidence": 1.0, "extractor": "grammar"}
            if cand["confidence"] >= effective:
                out.append(cand)
        return out


class LocalExtractor:
    """GLiNER2-backed local extractor (lazy, CPU, cached model)."""

    name = "local"

    def __init__(self, threshold=0.5, model_id=LOCAL_MODEL_ID):
        self.threshold = float(threshold)
        self.model_id = model_id
        self._model = None

    def _get_model(self):
        if self._model is not None:
            return self._model
        try:
            from gliner2 import AutoExtractor
        except Exception as exc:
            raise RuntimeError(
                "local extractor requires gliner2; install with: "
                + LOCAL_INSTALL_HINT) from exc
        cached = _MODEL_CACHE.get("model")
        if cached is not None and _MODEL_CACHE.get("cls") is AutoExtractor:
            self._model = cached
            return cached
        try:
            model = AutoExtractor.from_pretrained(self.model_id,
                                                  map_location="cpu")
        except TypeError as exc:
            if "map_location" not in str(exc):
                raise
            model = AutoExtractor.from_pretrained(self.model_id)
        _MODEL_CACHE["cls"] = AutoExtractor
        _MODEL_CACHE["model"] = model
        self._model = model
        return model

    def _batch(self, model, sentences, threshold):
        rel_types = list(RELATION_MAP.keys())
        batch = getattr(model, "batch_extract_relations", None)
        if callable(batch):
            kwargs = {}
            try:
                params = inspect.signature(batch).parameters
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD
                                 for p in params.values())
                if "threshold" in params or has_var_kw:
                    kwargs["threshold"] = threshold
                if "include_confidence" in params or has_var_kw:
                    kwargs["include_confidence"] = True
                if "batch_size" in params:
                    kwargs["batch_size"] = 8
            except (TypeError, ValueError):
                kwargs = {}
            try:
                results = batch(sentences, rel_types, **kwargs)
            except TypeError:
                if not kwargs:
                    raise
                results = batch(sentences, rel_types)
            return _normalize_batch(results, len(sentences))
        single = getattr(model, "extract_relations", None)
        if callable(single):
            out = []
            for sent in sentences:
                try:
                    out.append(single(sent, rel_types, threshold=threshold,
                                      include_confidence=True))
                except TypeError:
                    out.append(single(sent, rel_types))
            return out
        raise RuntimeError(
            "local extractor model does not support "
            "batch_extract_relations; reinstall with: " + LOCAL_INSTALL_HINT)

    def extract(self, text, threshold=None):
        if text is None:
            return []
        text = str(text)
        if not text.strip():
            return []
        effective = self.threshold if threshold is None else float(threshold)
        spans = _split_sentences(text)
        sentences = [sent for _, _, sent in spans]
        if not sentences:
            return []
        model = self._get_model()
        results = self._batch(model, sentences, effective)
        candidates = []
        seen = set()
        for idx, sentence in enumerate(sentences):
            result = results[idx] if idx < len(results) else {}
            relations = _relations_dict(result)
            sent_candidates = []
            for rel_name, attribute in RELATION_MAP.items():
                for item in relations.get(rel_name) or []:
                    parsed = _parse_relation(item)
                    if parsed is None:
                        continue
                    head, tail, conf = parsed
                    entity = _clean_entity(head)
                    value = _clean_value(tail)
                    if not entity or not value or not attribute:
                        continue
                    attr = attribute
                    if attr == "birthplace" and _YEAR_RE.fullmatch(value):
                        attr = "dob"
                    confidence = 1.0 if conf is None else float(conf)
                    if confidence < effective:
                        continue
                    sent_candidates.append(
                        {"entity": entity, "attribute": attr, "value": value,
                         "quote": sentence, "confidence": confidence,
                         "extractor": "local"})
            sent_candidates.extend(_dob_candidates(sentence, sent_candidates))
            # GLiNER often emits located_in beside born_in for the same
            # (entity, value) pair; keep birthplace, drop the location dup.
            _bp = {(c["entity"], c["value"]) for c in sent_candidates
                   if c["attribute"] == "birthplace"}
            if _bp:
                sent_candidates = [c for c in sent_candidates
                                   if not (c["attribute"] == "location"
                                           and (c["entity"], c["value"]) in _bp)]
            for cand in sent_candidates:
                key = (cand["entity"], cand["attribute"], cand["value"],
                       cand["quote"])
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(cand)
        return candidates


class LLMExtractor:
    """Declared-only LLM extractor placeholder (registry stub)."""

    name = "llm"

    def __init__(self, threshold=0.5):
        self.threshold = float(threshold)

    def extract(self, text, threshold=None):
        raise RuntimeError(
            "llm extractor is declared only and is not installed or "
            "implemented; use the 'grammar' or 'local' extractor")


def get_extractor(name="grammar", threshold=0.5):
    """Return the extractor object for name ('grammar', 'local', 'llm')."""
    if name is None or (isinstance(name, str) and not name.strip()):
        name = "grammar"
    if not isinstance(name, str):
        if hasattr(name, "extract"):
            return name
        raise ValueError("unknown extractor %r; known extractors: "
                         "grammar, local, llm" % (name,))
    key = name.strip().lower()
    if key == "grammar":
        return GrammarExtractor(threshold=threshold)
    if key in ("local", "gliner2", "gliner"):
        return LocalExtractor(threshold=threshold)
    if key == "llm":
        return LLMExtractor(threshold=threshold)
    raise ValueError("unknown extractor %r; known extractors: "
                     "grammar, local, llm" % (name,))


def extract_facts(text, extractor="grammar", threshold=0.5):
    """Extract candidates from text with the named extractor (default grammar)."""
    if hasattr(extractor, "extract") and not isinstance(extractor, str):
        obj = extractor
    else:
        obj = get_extractor(extractor, threshold=threshold)
    return obj.extract(text)
