"""LOOM core operations (no printing): shared by the CLI and the MCP server.

Every function returns a plain dict (JSON-serialisable) or raises
ValueError/FileNotFoundError with a human-readable message. Abstention is
a normal result: {"answered": False, "how": "ambiguous"|"abstain", ...}.
"""
import csv, json, math, os, re
from collections import defaultdict

import numpy as np
from loom import Lattice
from linkutil import (Linker2, build_csr, find_entity,
                      load_persisted_linker, normalize, trigrams)


def load_store(store):
    mpath = os.path.join(store, "manifest.json")
    if not os.path.exists(mpath):
        raise FileNotFoundError(f"no store at {store} (expected {mpath}); run `loom ingest` first")
    with open(mpath, encoding="utf-8") as f:
        man = json.load(f)
    lat = Lattice.load(os.path.join(store, man.get("lattice_file", "lattice.npz")))
    return man, lat


def decode_value(man, attr, code):
    code = int(code)
    if code < 0:
        return None
    if attr == "dob":
        return str(code)
    vocab = man["vocab"].get(attr, [])
    return vocab[code] if 0 <= code < len(vocab) else str(code)


def do_lookup(man, lat, ent_idx, attr):
    ai = man["attrs"].index(attr)
    v = lat.get_one((ai << man["ent_bits"]) | int(ent_idx))
    return decode_value(man, attr, v)


def _persons_from_csv(csv_path):
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))
    if not rows:
        raise ValueError(f"{csv_path}: no data rows")
    fields = set(rows[0].keys())
    people = {}
    if "personLabel" in fields:
        for r in rows:
            pid = (r.get("person") or r["personLabel"]).rsplit("/", 1)[-1]
            e = people.setdefault(pid, {"name": r["personLabel"], "birthplace": set(), "employer": set(), "dob": set()})
            if r.get("birthPlaceLabel"): e["birthplace"].add(r["birthPlaceLabel"])
            if r.get("employerLabel"): e["employer"].add(r["employerLabel"])
            d = r.get("dob") or ""
            if d[:1].isdigit(): e["dob"].add(int(d[:4]))
        attrs = ["birthplace", "employer", "dob"]
    elif {"entity", "attribute", "value"} <= fields:
        for r in rows:
            e = people.setdefault(r["entity"], {"name": r["entity"]})
            e.setdefault(r["attribute"], set()).add(r["value"])
        attrs = sorted({r["attribute"] for r in rows})
    else:
        raise ValueError(f"{csv_path}: unrecognised format; expected wikidata_people columns "
                         f"(person,personLabel,...) or generic (entity,attribute,value); got {sorted(fields)}")
    return people, attrs


def ingest_csv(csv_path, store, max_persons=None):
    people, attrs = _persons_from_csv(csv_path)
    persons = sorted(people.values(), key=lambda e: normalize(e["name"]))
    if max_persons:
        persons = persons[:max_persons]
    vocab = {}
    for a in attrs:
        if a == "dob":
            vocab[a] = sorted({int(v) for e in persons for v in e.get(a, [])})
        else:
            vocab[a] = sorted({v for e in persons for v in e.get(a, [])})
    vmap = {a: {v: i for i, v in enumerate(vocab[a])} for a in attrs}
    ent_bits = max(1, math.ceil(math.log2(max(2, len(persons)))))
    attr_bits = max(1, math.ceil(math.log2(max(2, len(attrs)))))
    depth = attr_bits + ent_bits
    keys, vals, ambiguous = [], [], 0
    for idx, e in enumerate(persons):
        for ai, a in enumerate(attrs):
            vs = sorted(e.get(a, []), key=lambda x: str(x))
            if not vs: continue
            if len(vs) > 1: ambiguous += 1
            keys.append((ai << ent_bits) | idx)
            vals.append(int(vs[0]) if a == "dob" else vmap[a][vs[0]])
    if not keys:
        raise ValueError("no facts extracted from input")
    keys = np.array(keys, dtype=np.uint64); vals = np.array(vals, dtype=np.int32)
    o = np.argsort(keys); keys, vals = keys[o], vals[o]
    lat = Lattice(depth).build(keys, vals)
    os.makedirs(store, exist_ok=True)
    lat.save(os.path.join(store, "lattice.npz"))
    norms = [normalize(e["name"]) for e in persons]
    with open(os.path.join(store, "persons.tsv"), "w", encoding="utf-8") as f:
        for e, nm in zip(persons, norms):
            f.write(f"{e['name']}\t{nm}\n")
    ex_idx, tok_idx, tri_idx = defaultdict(list), defaultdict(list), defaultdict(list)
    for i, nm in enumerate(norms):
        ex_idx[nm].append(i)
        for t in sorted(set(nm.split())): tok_idx[t].append(i)
        for t in sorted(trigrams(nm)): tri_idx[t].append(i)
    def csr_json(d):
        v, off, ids = build_csr(d)
        return {"vocab": v, "offsets": off, "ids": ids}
    with open(os.path.join(store, "linker.json"), "w", encoding="utf-8") as f:
        json.dump({"exact": csr_json(ex_idx), "token": csr_json(tok_idx), "tri": csr_json(tri_idx)}, f, ensure_ascii=False)
    man = {"format": 2, "depth": depth, "ent_bits": ent_bits, "attr_bits": attr_bits,
           "attrs": attrs, "n_persons": len(persons),
           "persons_file": "persons.tsv", "linker_file": "linker.json",
           "vocab": {a: ([str(v) for v in vocab[a]] if a == "dob" else vocab[a]) for a in attrs},
           "ambiguous_facts": ambiguous, "n_facts": int(len(keys)),
           "bytes_per_fact": round(lat.storage_bytes() / len(keys), 2),
           "nodes": lat.n_nodes, "lattice_file": "lattice.npz", "source_csv": os.path.abspath(csv_path)}
    with open(os.path.join(store, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False)
    return {"ok": True, "store": store, "persons": len(persons), "facts": int(len(keys)),
            "depth": depth, "bytes_per_fact": man["bytes_per_fact"], "ambiguous_facts": ambiguous}


TEXT_PATTERNS = [
    (r"(?P<e>.+?) was born in (?P<v>[^.]+?)\.", "birthplace"),
    (r"(?P<e>.+?) works at (?P<v>[^.]+?)\.", "employer"),
    (r"(?P<e>.+?) is employed by (?P<v>[^.]+?)\.", "employer"),
    (r"(?P<e>.+?)'s (?P<a>birthplace|employer|occupation|capital|population) is (?P<v>[^.]+?)\.", None),
    (r"(?P<e>.+?) is a (?P<v>[^.]+?)\.", "occupation"),
]


def extract_text_facts(text):
    rows, matched = [], 0
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        if " | " in ln:
            parts = [x.strip() for x in ln.split(" | ")]
            if len(parts) == 3:
                rows.append({"entity": parts[0], "attribute": parts[1], "value": parts[2]}); matched += 1; continue
        hit = False
        for pat, attr in TEXT_PATTERNS:
            m = re.match(pat, ln)
            if m:
                rows.append({"entity": m.group("e").strip(), "attribute": attr or m.group("a"), "value": m.group("v").strip()})
                hit = True; break
        matched += int(hit)
    return rows, {"lines": len(lines), "matched": matched, "unmatched": len(lines) - matched, "facts": len(rows)}


def ingest_text(text_path, store):
    text = open(text_path, encoding="utf-8-sig").read()
    rows, stats = extract_text_facts(text)
    if not rows:
        raise ValueError(f"{text_path}: no facts matched the built-in patterns (stats={stats}); "
                         "use CSV triples ingest for arbitrary facts")
    triples = os.path.join(store + "_extracted.csv")
    parent = os.path.dirname(os.path.abspath(triples))
    os.makedirs(parent, exist_ok=True)
    with open(triples, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["entity", "attribute", "value"]); w.writeheader(); w.writerows(rows)
    summary = ingest_csv(triples, store)
    return {"ok": True, "store": store, "extract": stats, "triples_csv": triples,
            "persons": summary["persons"], "facts": summary["facts"]}


def query_entity(store, entity, attr):
    man, lat = load_store(store)
    if attr not in man["attrs"]:
        raise ValueError(f"unknown attribute {attr!r}; available: {man['attrs']}")
    linker = load_persisted_linker(store, man)
    ent, how = linker.link(entity)
    if ent is None:
        return {"answered": False, "how": how, "entity": entity, "attribute": attr}
    v = do_lookup(man, lat, ent, attr)
    return {"answered": v is not None, "how": how, "entity": linker.names[ent],
            "attribute": attr, "value": v}


def query_text(store, question):
    man, lat = load_store(store)
    linker = load_persisted_linker(store, man)
    ent, ai, how = find_entity(question, linker, attrs=man["attrs"])
    if ent is None:
        return {"answered": False, "how": how, "question": question}
    if ai >= len(man["attrs"]):
        return {"answered": False, "how": "unknown-attribute", "question": question}
    attr = man["attrs"][ai]
    v = do_lookup(man, lat, ent, attr)
    return {"answered": v is not None, "how": how, "entity": linker.names[ent],
            "attribute": attr, "value": v, "question": question}


def update_fact(store, entity, attr, value):
    man, lat = load_store(store)
    if attr not in man["attrs"]:
        raise ValueError(f"unknown attribute {attr!r}; available: {man['attrs']}")
    linker = load_persisted_linker(store, man)
    ent, how = linker.link(entity)
    if ent is None:
        return {"updated": False, "how": how, "entity": entity, "attribute": attr}
    if attr == "dob":
        try: code = int(value)
        except ValueError: raise ValueError(f"dob value must be a year integer, got {value!r}")
    else:
        vocab = man["vocab"][attr]
        if value in vocab:
            code = vocab.index(value)
        else:
            code = len(vocab); vocab.append(value); man["vocab"][attr] = vocab
    ai = man["attrs"].index(attr)
    key = (ai << man["ent_bits"]) | int(ent)
    nodes_before = lat.n_nodes
    lat.root = lat.update(lat.root, key, int(code))
    lat.save(os.path.join(store, man.get("lattice_file", "lattice.npz")))
    man["nodes"] = lat.n_nodes
    with open(os.path.join(store, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False)
    v = do_lookup(man, lat, ent, attr)
    return {"updated": True, "how": how, "entity": linker.names[ent],
            "attribute": attr, "value": v, "nodes_added": lat.n_nodes - nodes_before}


def store_stats(store):
    man, lat = load_store(store)
    return {"store": store, "persons": man.get("n_persons", len(man.get("persons", []))),
            "format": man.get("format", 1), "facts": man["n_facts"],
            "attrs": man["attrs"], "depth": man["depth"], "nodes": lat.n_nodes,
            "bytes_per_fact": man["bytes_per_fact"], "ambiguous_facts": man["ambiguous_facts"],
            "source_csv": man.get("source_csv")}


def list_stores(root):
    if not os.path.isdir(root):
        raise FileNotFoundError(f"no such directory: {root}")
    out = []
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        mpath = os.path.join(path, "manifest.json")
        if os.path.isdir(path) and os.path.exists(mpath):
            try:
                man = json.load(open(mpath, encoding="utf-8"))
                out.append({"path": path, "persons": man.get("n_persons", len(man.get("persons", []))),
                            "facts": man.get("n_facts"), "format": man.get("format", 1),
                            "attrs": man.get("attrs", [])})
            except Exception:
                continue
    return {"root": root, "stores": out}
