"""Who can turn text into candidate facts.

Round 15 makes the extractor a named backend instead of a hard-coded function,
so a smarter parser can plug in without changing the store, the CLI or the MCP
tools. Three tiers are declared:

  grammar   the deterministic patterns in `loom_core` (installed, the default)
  local     a small model that runs on this machine (not installed)
  llm       a remote model that proposes facts in prose (not installed)

`grammar` always ships; `local` ships behind the `[extract]` extra and is
installed iff `gliner2` is importable; `llm` is listed so a caller can see
what exists and what it has to install. A name that is not here is an error
that names the available extractors, never a silent fallback.

The `local` backend (GLiNER2, optional `[extract]` extra) was added in the
round-16 integration: `LocalExtractor` below proposes candidates that the
gate in `gate.py` then proves against the source text. It is installed iff
`gliner2` is importable; the core never imports it at module level.
"""
import importlib.util
import inspect
import re
import sys

DEFAULT = "grammar"
VERSION = "15"          # provenance label: "grammar/15"


class Extractor(object):
    """One named backend: what it is, and how to get it."""

    def __init__(self, name, tier, installed, description, install=None):
        self.name = name
        self.tier = tier
        self.installed = bool(installed)
        self.description = description
        self.install = install

    def as_dict(self):
        out = {"name": self.name, "tier": self.tier, "installed": self.installed,
               "default": self.name == DEFAULT, "description": self.description}
        if not self.installed and self.install:
            out["install"] = self.install
        return out


GRAMMAR = Extractor(
    "grammar", "grammar", True,
    "Deterministic sentence patterns (born in / works at / is in / founded in). "
    "Every fact it proposes is checked against the source before it is stored.")

def _gliner2_installed():
    if "gliner2" in sys.modules:
        return True
    try:
        return importlib.util.find_spec("gliner2") is not None
    except Exception:
        return False


LOCAL = Extractor(
    "local", "model", _gliner2_installed(),
    "A small local model that proposes facts as JSON and runs on this machine.",
    "pip install loom-memory[extract]")

LLM = Extractor(
    "llm", "llm", False,
    "A remote language model that proposes facts as JSON; the gate still proves "
    "each one against the source.",
    "pip install loom-memory[llm]")

REGISTRY = [GRAMMAR, LOCAL, LLM]
_BY_NAME = {e.name: e for e in REGISTRY}


def all_names():
    """Every declared extractor name, in tier order."""
    return [e.name for e in REGISTRY]


def get(name):
    """-> the extractor called `name`; ValueError naming the alternatives.

    An unknown name is a usage error, not a fallback: the caller asked for a
    parser that does not exist, and answering with another one would hide that.
    """
    key = str(name or "").strip().lower()
    if key in _BY_NAME:
        return _BY_NAME[key]
    raise ValueError(f"unknown extractor {name!r}; available: {', '.join(all_names())} "
                     f"(only {DEFAULT} is installed)")


def require(name):
    """-> the extractor `name` when it is installed; ValueError otherwise.

    The message for a declared but missing backend says how to install it, so a
    caller can fix that without reading the source (round-15 review).
    """
    ext = get(name)
    if not ext.installed:
        raise ValueError(f"extractor {ext.name!r} is not installed; install it with: "
                         f"{ext.install}")
    return ext


def label(name):
    """The provenance label of an extractor version, e.g. `grammar/15`."""
    return f"{get(name).name}/{VERSION}"


def describe():
    """The `loom extractors` answer: what exists, what is installed, the default."""
    return {"default": DEFAULT, "version": VERSION,
            "extractors": [e.as_dict() for e in REGISTRY]}


# --- local GLiNER2 backend (round-16 integration) ---------------------------
# Proposes candidates only; `gate.check` decides what is stored. The
# normalisation below accepts the response shapes GLiNER2 versions have
# emitted (dict relations with head/tail dicts or strings, tuple pairs,
# direct or nested confidence scores).

LOCAL_MODEL_ID = "fastino/gliner2.5-small-v1"
LOCAL_INSTALL_HINT = 'pip install "loom-memory[extract]"'

RELATION_MAP = {
    "born_in": "birthplace",
    "works_for": "employer",
    "employed_by": "employer",
    "founded_in": "founded",
    "located_in": "location",
    "headquartered_in": "headquarters",
    "capital_of": "capital",
}

_MODEL_CACHE = {"cls": None, "model": None}
_BORN_YEAR_RE = re.compile(r"\bborn\b[^.!?\n]{0,80}?\b(\d{4})\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"\d{4}")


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
        head_src = tail_src = None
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
                extra_conf = _as_float(extra.get("confidence", extra.get("score")))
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
    """Extra dob candidates: a born-year near a relation head."""
    heads, seen_heads = [], set()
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
            if m.start() < head_end and head_start < m.end():
                gap = 0
            elif m.end() <= head_start:
                gap = head_start - m.end()
            else:
                gap = m.start() - head_end
            if gap <= 100:
                out.append({"entity": entity, "attribute": "dob",
                            "value": m.group(1), "quote": sentence,
                            "confidence": 1.0 if conf is None else conf,
                            "extractor": "local"})
                break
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
            model = AutoExtractor.from_pretrained(self.model_id, map_location="cpu")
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
            "local extractor model does not support batch_extract_relations; "
            "reinstall with: " + LOCAL_INSTALL_HINT)

    def extract(self, text, threshold=None):
        if text is None:
            return []
        text = str(text)
        if not text.strip():
            return []
        effective = self.threshold if threshold is None else float(threshold)
        from loom_prose import _clean_entity, _clean_value, _split_sentences
        sentences = _split_sentences(text)
        if not sentences:
            return []
        model = self._get_model()
        results = self._batch(model, sentences, effective)
        candidates, seen = [], set()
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
            # The model often emits located_in beside born_in for the same
            # pair; keep birthplace, drop the location duplicate.
            bp = {(c["entity"], c["value"]) for c in sent_candidates
                  if c["attribute"] == "birthplace"}
            if bp:
                sent_candidates = [c for c in sent_candidates
                                   if not (c["attribute"] == "location"
                                           and (c["entity"], c["value"]) in bp)]
            for cand in sent_candidates:
                key = (cand["entity"], cand["attribute"], cand["value"], cand["quote"])
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(cand)
        return candidates
