"""LOOM core: the facade over the store, its builders, the prose grammar and the
operations on top of them (no printing; shared by the CLI and the MCP server).

Every function returns a plain dict (JSON-serialisable) or raises
ValueError/FileNotFoundError with a human-readable message. Abstention is
a normal result: {"answered": False, "how": "ambiguous"|"abstain", ...}.

Round 15 split the single core file into focused modules (store, build, prose,
text, write, query, gate, admin) and kept this level as the one import the rest
of the repo uses, so every name below is re-exported unchanged. The split moved
code; it changed no behaviour (the whole suite runs through this facade).
"""
# the schema helpers are re-exported here for the CLI, the MCP server and the UI
from loom_schema import (entity_facts as _entity_facts, entity_summary,
                         explain_fact, facts_by_attribute as _facts_by_attribute,
                         is_hedged, is_pronoun_subject,
                         list_aliases, load_aliases, query_text_batch,
                         register_alias, reverse_from_question, reverse_lookup,
                         suggestions as _attr_suggestions)

# Compat re-exports used by eval scripts and older callers (round-16
# integration): the persisted linker loader and the batched live-value
# helpers from loom_store.
from linkutil import load_persisted_linker  # noqa: F401

from loom_store import (  # noqa: F401
    _LOCK_HELD, _store_lock, _write_linker_files, _STORE_CACHE, _STORE_FILES,
    _store_sig, _store_total_bytes, DOB_OFFSET, _parse_year, _now_iso,
    _append_provenance, _append_provenance_many, _load_provenance,
    _latest_provenance, _cached_entry, _invalidate_cache, _write_manifest,
    load_store, _canonical_attr, _load_ambiguous, _resolve_root, decode_value,
    do_lookup, _live_codes, _people_from_live, _store_names, _latest_root_id,
    _append_root, _rebuild_store, add_entity, add_attribute,
)

from loom_build import (  # noqa: F401
    _looks_like_header, _generic_rows, _persons_from_csv, ingest_csv,
    ingest_people, _build_store,
)

from loom_prose import (  # noqa: F401
    _DATE_VALUE, TEXT_PATTERNS, _HONORIFICS, _clean_entity, _PLACE_YEAR,
    _place_and_year, _norm_number, _clean_value, _NEGATION_RE, _is_negated,
    _SENTENCE_SPLIT, MAX_REPORTED_UNMATCHED, _COREF_PRONOUNS, _entity_candidates,
    _and_clauses, _match_sentence, _MD_HEADING, _MD_BULLET, _MD_URL, _MD_CODE,
    document_lines,
)

from loom_text import (  # noqa: F401
    extract_text_facts, ingest_text_content, ingest_text,
)

from loom_write import (  # noqa: F401
    _mutate, update_fact, delete_fact, _read_fact_rows, merge_csv,
)

from loom_query import (  # noqa: F401
    NEGATION_PHRASES, query_entity, _contextual_resolve, query_text,
)

from loom_gate import (  # noqa: F401
    _GRAMMAR_ATTR_EXTRA, _GRAMMAR_ATTR_MARKERS, grammar_attributes,
    _facts_by_extractor, ingest_triples, _gate_build, _gate_write,
)

from loom_admin import (  # noqa: F401
    store_stats, list_stores, compact_store,
)
