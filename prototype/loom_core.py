"""LOOM core operations (no printing): shared by the CLI and the MCP server.

Every function returns a plain dict (JSON-serialisable) or raises
ValueError/FileNotFoundError with a human-readable message. Abstention is
a normal result: {"answered": False, "how": "ambiguous"|"abstain", ...}.
"""
import csv, fcntl, json, math, os, re, shutil
from datetime import datetime, timezone
from collections import defaultdict
from contextlib import contextmanager

import numpy as np
import extractors as extractor_registry
import fastidx
from loom import Lattice
from linkutil import (Linker2, build_csr, find_entity,
                      load_persisted_linker, normalize, trigrams)
# the schema helpers are re-exported here for the CLI, the MCP server and the UI
from loom_schema import (entity_facts as _entity_facts, entity_summary,
                         explain_fact, facts_by_attribute as _facts_by_attribute,
                         is_hedged, is_pronoun_subject,
                         list_aliases, load_aliases, query_text_batch,
                         register_alias, reverse_from_question, reverse_lookup,
                         suggestions as _attr_suggestions)


_LOCK_HELD = {}


@contextmanager
def _store_lock(store):
    """Exclusive advisory lock serialising writers (update/delete/ingest saves).
    Reentrant within one process (rebuild paths nest locks)."""
    key = os.path.realpath(store)
    if key in _LOCK_HELD:
        _LOCK_HELD[key] += 1
        try:
            yield
        finally:
            _LOCK_HELD[key] -= 1
        return
    os.makedirs(store, exist_ok=True)
    fd = open(os.path.join(store, ".lock"), "a+")
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX)
        _LOCK_HELD[key] = 1
        yield
    finally:
        _LOCK_HELD.pop(key, None)
        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        fd.close()


def _write_linker_files(store, names):
    """Write binary persons.npz + CSR linker.npz for a name list (store format v3)."""
    norms = [normalize(n) for n in names]
    blobs, poff = [], [0]
    for nm in names:
        b = nm.encode("utf-8"); blobs.append(b); poff.append(poff[-1] + len(b))
    np.savez(os.path.join(store, "persons.npz"),
             offsets=np.array(poff, dtype=np.int64),
             bytes=np.frombuffer(b"".join(blobs), dtype=np.uint8))
    ex_idx, tok_idx, tri_idx = defaultdict(list), defaultdict(list), defaultdict(list)
    for i, nm in enumerate(norms):
        ex_idx[nm].append(i)
        for t in sorted(set(nm.split())): tok_idx[t].append(i)
        for t in sorted(trigrams(nm)): tri_idx[t].append(i)
    def csr_json(d):
        v, off, ids = build_csr(d)
        return {"vocab": v, "offsets": off, "ids": ids}
    arrays = {}
    for prefix, d in (("exact", ex_idx), ("token", tok_idx), ("tri", tri_idx)):
        vocab, offsets, ids = build_csr(d)
        vblob, voff = [], [0]
        for v in vocab:
            b = v.encode("utf-8"); vblob.append(b); voff.append(voff[-1] + len(b))
        arrays[f"{prefix}_vocab_off"] = np.array(voff, dtype=np.int64)
        arrays[f"{prefix}_vocab_bytes"] = np.frombuffer(b"".join(vblob), dtype=np.uint8)
        arrays[f"{prefix}_offsets"] = np.array(offsets, dtype=np.int64)
        arrays[f"{prefix}_ids"] = np.array(ids, dtype=np.int32)
    np.savez(os.path.join(store, "linker.npz"), **arrays)
    return norms


_STORE_CACHE = {}
_STORE_FILES = ("manifest.json", "lattice.npz", "persons.tsv", "persons.npz",
                "linker.json", "linker.npz", "ambiguous.npy", "provenance.jsonl",
                "aliases.json", fastidx.NAME_FILE, fastidx.VALUE_FILE)
