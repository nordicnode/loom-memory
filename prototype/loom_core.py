"""LOOM core operations (no printing): shared by the CLI and the MCP server.

This module is now a facade (round 16 split). The implementation lives in:

- ``loom_store``  -- locking, store cache, manifest/provenance IO, decoding
- ``loom_build``  -- CSV parsing and store compilation
- ``loom_prose``  -- built-in grammar extraction patterns/cleaners
- ``loom_query``  -- typed and natural-language queries
- ``loom_write``  -- persistent updates/deletes, schema growth, merge
- ``loom_ingest`` -- prose ingest and gate-validated candidate ingest
- ``loom_admin``  -- stats, explain, store listing

Every name other modules import from ``loom_core`` is re-exported here,
so no caller changed. Every function returns a plain dict
(JSON-serialisable) or raises ValueError/FileNotFoundError with a
human-readable message. Abstention is a normal result:
{"answered": False, "how": "ambiguous"|"abstain", ...}.
"""
from loom import Lattice
from linkutil import (Linker2, build_csr, find_entity,
                      load_persisted_linker, normalize, trigrams)
from loom_prose import (NEGATION_PHRASES, TEXT_PATTERNS,
                        _clean_entity, _clean_value, extract_text_facts)
from loom_store import (
    DOB_OFFSET, _CACHE_LOCK, _LOCKS, _LOCKS_GUARD, _LOCK_FDS, _LOCK_HELD,
    _PROV_STORED_OPS, _STORE_CACHE, _STORE_FILES, _append_provenance,
    _append_root, _cached_entry, _canonical_attr, _invalidate_cache,
    _latest_provenance, _latest_root_id, _live_codes, _load_ambiguous,
    _load_provenance, _now_iso, _people_from_live, _prov_record,
    _provenance_by_fact, _resolve_root, _store_lock, _store_names,
    _store_sig, _store_total_bytes, _thread_lock, _write_linker_files,
    _write_manifest, decode_value, do_lookup, load_store)
from loom_build import (
    _build_store, _headerless_triple_rows, _parse_year, _persons_from_csv,
    ingest_csv, ingest_people)
from loom_query import (_contextual_resolve, query_entity, query_text)
from loom_write import (
    _mutate, _read_fact_rows, _rebuild_store, add_attribute, add_entity,
    delete_fact, merge_csv, update_fact)
from loom_ingest import (
    _gate_candidates, ingest_text, ingest_text_content, ingest_triples)
from loom_admin import (explain_fact, list_stores, store_stats)

__all__ = [
    "DOB_OFFSET", "Lattice", "Linker2", "NEGATION_PHRASES", "TEXT_PATTERNS",
    "_clean_entity", "_clean_value", "add_attribute", "add_entity",
    "build_csr", "decode_value", "delete_fact", "do_lookup", "explain_fact",
    "extract_text_facts", "find_entity", "ingest_csv", "ingest_people",
    "ingest_text", "ingest_text_content", "ingest_triples", "list_stores",
    "load_persisted_linker", "load_store", "merge_csv", "normalize",
    "query_entity", "query_text", "store_stats", "trigrams", "update_fact",
    "_append_provenance", "_append_root", "_build_store", "_cached_entry",
    "_canonical_attr", "_contextual_resolve", "_gate_candidates",
    "_headerless_triple_rows", "_invalidate_cache", "_latest_provenance",
    "_latest_root_id", "_live_codes", "_load_ambiguous", "_load_provenance",
    "_mutate", "_now_iso", "_parse_year", "_people_from_live",
    "_persons_from_csv", "_prov_record", "_provenance_by_fact",
    "_read_fact_rows", "_rebuild_store", "_resolve_root", "_store_lock",
    "_store_names", "_store_sig", "_store_total_bytes", "_write_linker_files",
    "_write_manifest",
]
