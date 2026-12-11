"""Binary name index, binary value vocabulary, and a numpy-free cold query.

A store with more than `LARGE_NAMES` entities keeps its entity names in a
binary CSR file (`names.idx`) and its value vocabulary in a second one
(`values.idx`), instead of a JSON name list and value list inside
`manifest.json`. The manifest keeps the human-readable part: format, counts,
attribute order, roots.

`loom query --entity X --attr Y` on such a store answers from `names.idx`,
`values.idx`, the compiled lattice and the provenance log without importing
numpy, which is what makes a cold query at 200k names cheap (round-14 review:
the numpy import alone cost 0.21 s of the 0.22 s).

Anything this module is not sure about returns None, and the caller uses the
full path: an older root, a name that is missing or shared, an attribute alias
the store does not know, a store without index files. So a fast answer never
differs from the slow one, it is only quicker.

Both files are written in a fixed order (names sorted by the normalised name,
then by entity id) and hold no timestamps, so the same store gives the same
bytes.
"""
import array
import json
import os
import struct
import sys

from linkutil import normalize

LARGE_NAMES = 20000          # above this a store keeps binary index files
NAME_FILE = "names.idx"
VALUE_FILE = "values.idx"
_NAME_MAGIC = b"LOOMNM01"
_VALUE_MAGIC = b"LOOMVL01"


# ---------- small binary helpers (deterministic, stdlib only) ----------

def _u32(values):
    a = array.array("I", values)
    if a.itemsize != 4:
        a = array.array("L", values)
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def _read_u32(blob, count=None):
    a = array.array("I")
    if a.itemsize != 4:
        a = array.array("L")
    a.frombytes(blob if count is None else blob[:count * a.itemsize])
    if sys.byteorder != "little":
        a.byteswap()
    return a


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ---------- names.idx ----------

def write_name_index(store, names):
    """Write the entity names as CSR: id-order originals + a sorted id order.

    Layout: magic | n | offsets (n+1 u32) | name blob | order (n u32).
    `order[i]` is the entity id of the i-th name in normalised order, so a
    lookup is a binary search that normalises the 18 names it probes. That
    keeps the file at about 4 bytes per name over the raw bytes, and the same
    store always writes the same file (round-14 review).
    """
    blobs = [str(n).encode("utf-8") for n in names]
    norm = [normalize(str(n)) for n in names]
    order = sorted(range(len(names)), key=lambda i: (norm[i], i))
    off, tot = array.array("I", [0]), 0
    for b in blobs:
        tot += len(b)
        off.append(tot)
    parts = [_NAME_MAGIC, _u32([len(names)]), _u32(off), b"".join(blobs), _u32(order)]
    _atomic_write(os.path.join(store, NAME_FILE), b"".join(parts))


def _read_name_index(store):
    with open(os.path.join(store, NAME_FILE), "rb") as f:
        data = f.read()
    if data[:8] != _NAME_MAGIC:
        raise ValueError(f"{NAME_FILE} is not a LOOM name index")
    n = struct.unpack_from("<I", data, 8)[0]
    pos = 12
    off = _read_u32(data[pos:pos + 4 * (n + 1)])
    pos += 4 * (n + 1)
    blob = data[pos:pos + off[-1]]
    pos += off[-1]
    order = _read_u32(data[pos:pos + 4 * n])
    return n, off, blob, order


def names(store):
    """Every entity name, in id order."""
    n, off, blob, _order = _read_name_index(store)
    return [blob[off[i]:off[i + 1]].decode("utf-8") for i in range(n)]


def lookup(store, mention):
    """-> (entity id, stored name) for an exact normalised match, else None.

    A name shared by two entities returns None: the caller hands the question
    to the full path, which answers "ambiguous" and never guesses.
    """
    key = normalize(mention)
    n, off, blob, order = _read_name_index(store)

    def at(i):
        eid = int(order[i])
        return blob[off[eid]:off[eid + 1]].decode("utf-8")

    lo, hi = 0, n
    while lo < hi:
        mid = (lo + hi) // 2
        if normalize(at(mid)) < key:
            lo = mid + 1
        else:
            hi = mid
    if lo >= n or normalize(at(lo)) != key:
        return None
    hits = [int(order[lo])]
    j = lo + 1
    while j < n and normalize(at(j)) == key:
        hits.append(int(order[j]))
        j += 1
    if len(hits) > 1:
        return None
    eid = hits[0]
    return eid, blob[off[eid]:off[eid + 1]].decode("utf-8")


# ---------- values.idx ----------

def write_values(store, vocab, attrs):
    """Write the per-attribute value vocabularies as CSR, in attribute order."""
    parts = [_VALUE_MAGIC, _u32([len(attrs)])]
    for a in attrs:
        vals = [str(v).encode("utf-8") for v in vocab.get(a, [])]
        off, tot = array.array("I", [0]), 0
        for b in vals:
            tot += len(b)
            off.append(tot)
        parts += [_u32([len(vals)]), _u32(off), b"".join(vals)]
    _atomic_write(os.path.join(store, VALUE_FILE), b"".join(parts))


def _read_values_header(store):
    with open(os.path.join(store, VALUE_FILE), "rb") as f:
        data = f.read()
    if data[:8] != _VALUE_MAGIC:
        raise ValueError(f"{VALUE_FILE} is not a LOOM value index")
    n_attrs = struct.unpack_from("<I", data, 8)[0]
    return data, n_attrs


def read_values(store, attrs):
    """-> dict attribute -> list of values, for a store with values.idx."""
    data, n_attrs = _read_values_header(store)
    pos, out = 12, {}
    for i in range(n_attrs):
        count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        off = _read_u32(data[pos:pos + 4 * (count + 1)])
        pos += 4 * (count + 1)
        blob = data[pos:pos + off[-1]]
        pos += off[-1]
        name = attrs[i] if i < len(attrs) else str(i)
        out[name] = [blob[off[k]:off[k + 1]].decode("utf-8") for k in range(count)]
    return out


def values_for(store, attrs, attr):
    """Every value of one attribute, read from its own section only."""
    data, n_attrs = _read_values_header(store)
    pos = 12
    for i in range(n_attrs):
        count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        off = _read_u32(data[pos:pos + 4 * (count + 1)])
        pos += 4 * (count + 1)
        blob = data[pos:pos + off[-1]]
        pos += off[-1]
        if i < len(attrs) and attrs[i] == attr:
            return [blob[off[k]:off[k + 1]].decode("utf-8") for k in range(count)]
    return []


class LazyVocab(object):
    """The value vocabulary of an index store, read one attribute at a time.

    A writable store reads it back as a dict of lists; that keeps the slip from
    `manifest.json` going, without decoding 200k strings to answer one question.
    """

    def __init__(self, store, attrs):
        self._store = store
        self._attrs = list(attrs)
        self._cache = {}

    def __getitem__(self, attr):
        if attr not in self._cache:
            self._cache[attr] = values_for(self._store, self._attrs, attr)
        return self._cache[attr]

    def __setitem__(self, attr, values):
        self._cache[attr] = list(values)

    def __contains__(self, attr):
        return attr in self._attrs

    def __iter__(self):
        return iter(self._attrs)

    def __len__(self):
        return len(self._attrs)

    def get(self, attr, default=None):
        if attr not in self._attrs:
            return default
        return self[attr]

    def keys(self):
        return list(self._attrs)

    def items(self):
        return [(a, self[a]) for a in self._attrs]

    def values(self):
        return [self[a] for a in self._attrs]

    def as_dict(self):
        return {a: self[a] for a in self._attrs}


class NamesView(object):
    """Read-only sequence over names.idx: only the names asked for are decoded."""

    def __init__(self, store):
        self._store = store
        self._parsed = None

    def _load(self):
        if self._parsed is None:
            n, off, blob, _order = _read_name_index(self._store)
            self._parsed = (n, off, blob)
        return self._parsed

    def __len__(self):
        return self._load()[0]

    def __getitem__(self, i):
        n, o_off, o_blob = self._load()
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(n))]
        i = int(i)
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError(i)
        return o_blob[o_off[i]:o_off[i + 1]].decode("utf-8")

    def __iter__(self):
        for i in range(len(self)):
            yield self[i]

    def __add__(self, other):
        return list(self) + list(other)

    def __repr__(self):
        return f"NamesView({len(self)} names)"


def value_at(store, attrs, attr, code):
    """One value string, without reading the other attributes."""
    data, n_attrs = _read_values_header(store)
    pos = 12
    for i in range(n_attrs):
        count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        off = _read_u32(data[pos:pos + 4 * (count + 1)])
        pos += 4 * (count + 1)
        blob = data[pos:pos + off[-1]]
        pos += off[-1]
        if i < len(attrs) and attrs[i] == attr:
            if 0 <= code < count:
                return blob[off[code]:off[code + 1]].decode("utf-8")
            return None
    return None


# ---------- numpy-free reading of the compiled lattice ----------

def _npy(raw):
    """-> the raw data bytes of one .npy file, without numpy.

    The header holds the dtype and the shape, which the walk does not need:
    the dtype is known per member and the byte length is the file length.
    """
    if raw[:6] != b"\x93NUMPY":
        raise ValueError("not a .npy file")
    if raw[6] == 1:
        hlen = struct.unpack_from("<H", raw, 8)[0]
        start = 10
    else:
        hlen = struct.unpack_from("<I", raw, 8)[0]
        start = 12
    return raw[start + hlen:]


def _ints(raw, code):
    a = array.array(code)
    a.frombytes(raw)
    if sys.byteorder != "little":
        a.byteswap()
    return a


def _zip_member(data, name):
    """Read one member of an uncompressed zip (.npz) by scanning local headers.

    Kept here instead of `zipfile` because importing zipfile costs 0.06 s of
    every cold query, which is most of the target (round-14 review).
    """
    n = len(data)
    start_at = max(0, n - 66000)
    eocd = data.rfind(b"PK\x05\x06", start_at)
    while eocd >= 0:
        # a real end-of-central-directory record ends exactly at the file end
        if eocd + 22 <= n:
            clen = struct.unpack_from("<H", data, eocd + 20)[0]
            cd_off = struct.unpack_from("<I", data, eocd + 16)[0]
            if eocd + 22 + clen == n and cd_off < n:
                break
        eocd = data.rfind(b"PK\x05\x06", start_at, eocd)
    if eocd < 0:
        raise KeyError(name)
    entries = struct.unpack_from("<H", data, eocd + 10)[0]
    pos = struct.unpack_from("<I", data, eocd + 16)[0]
    for _ in range(entries):
        if data[pos:pos + 4] != b"PK\x01\x02":
            break
        method = struct.unpack_from("<H", data, pos + 10)[0]
        csize = struct.unpack_from("<I", data, pos + 20)[0]
        fnlen, extralen, comlen = struct.unpack_from("<HHH", data, pos + 28)
        off = struct.unpack_from("<I", data, pos + 42)[0]
        fname = data[pos + 46:pos + 46 + fnlen].decode("latin1")
        if fname == name:
            lfnlen, lextra = struct.unpack_from("<HH", data, off + 26)
            start = off + 30 + lfnlen + lextra
            body = data[start:start + csize]
            if method == 0:
                return body
            import zlib
            return zlib.decompress(body, -15)
        pos += 46 + fnlen + extralen + comlen
    raise KeyError(name)


def _lattice(store, man):
    path = os.path.join(store, man.get("lattice_file", "lattice.npz"))
    with open(path, "rb") as f:
        data = f.read()
    left = _ints(_npy(_zip_member(data, "left.npy")), "i")
    right = _ints(_npy(_zip_member(data, "right.npy")), "i")
    val = _ints(_npy(_zip_member(data, "val.npy")), "i")
    leaf = _npy(_zip_member(data, "leaf.npy"))
    root = _npy(_zip_member(data, "root.npy"))
    depth = _npy(_zip_member(data, "depth.npy"))
    return left, right, val, leaf, int.from_bytes(root[:8], "little", signed=True), \
        int.from_bytes(depth[:8], "little", signed=True)


def _walk(left, right, val, leaf, root, depth, key):
    node = root
    for level in range(depth):
        if leaf[node]:
            break
        bit = (key >> (depth - 1 - level)) & 1
        node = right[node] if bit else left[node]
    return val[node]


def _ambiguous_keys(store):
    path = os.path.join(store, "ambiguous.npy")
    if not os.path.exists(path):
        return ()
    with open(path, "rb") as f:
        raw = f.read()
    return _ints(_npy(raw), "Q")


# ---------- the manifest and the provenance a fast query needs ----------

def read_manifest(store):
    path = os.path.join(store, "manifest.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _canonical(store, attrs, attr):
    if attr in attrs:
        return attr
    low = {a.lower(): a for a in attrs}
    key = attr.lower()
    path = os.path.join(store, "aliases.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            m = data.get("aliases") if isinstance(data, dict) else None
            if isinstance(m, dict):
                key = m.get(key, key)
        except Exception:
            pass
    return low.get(key)


def _latest_provenance(store, entity, attr):
    path = os.path.join(store, "provenance.jsonl")
    events = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except Exception:
                    continue
    chosen = None
    for ev in events:
        if ev.get("op") not in ("update", "delete", "merge", "coref", "conflict"):
            continue
        if ev.get("entity") != entity or ev.get("attribute") != attr:
            continue
        chosen = ev
    if chosen is not None:
        out = {"ts": chosen.get("ts"), "op": chosen["op"], "source": chosen.get("source"),
               "confidence": chosen.get("confidence"), "root_index": chosen.get("root_index")}
        if "coref" in chosen:
            out["coref"] = chosen.get("coref")
            out["antecedent"] = chosen.get("antecedent")
        if chosen.get("extractor"):
            out["extractor"] = chosen["extractor"]
        if chosen.get("values"):
            out["values"] = list(chosen["values"])
        return out
    for ev in reversed(events):
        if ev.get("op") == "ingest":
            out = {"ts": ev.get("ts"), "op": "ingest", "source": ev.get("source"),
                   "confidence": ev.get("confidence"), "root_index": 0}
            if ev.get("extractor"):
                out["extractor"] = ev["extractor"]
            return out
    return None


# ---------- the fast path ----------

def _magic_ok(path, magic, min_extra=0):
    try:
        if os.path.getsize(path) < 12 + min_extra:
            return False
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    return head[:8] == magic


def has_index(store):
    """Both binary index files exist and start with the right magic bytes.

    A store whose files are damaged or were written by another format reads
    as "no index": the full path answers, and a large store rebuilds the files
    on open, so a damaged index can never turn into a wrong answer.
    """
    return (_magic_ok(os.path.join(store, NAME_FILE), _NAME_MAGIC, 4)
            and _magic_ok(os.path.join(store, VALUE_FILE), _VALUE_MAGIC, 4))


def try_query(store, entity, attr, root_index=None):
    """Answer one exact (entity, attribute) question without numpy.

    Returns the same object `query_entity` returns, or None when this module
    is not sure and the caller must use the full path.
    """
    try:
        man = read_manifest(store)
        if not man or not has_index(store):
            return None
        roots = man.get("roots") or []
        if root_index is not None:
            if not roots or int(root_index) != len(roots) - 1:
                return None
        attrs = list(man["attrs"])
        a = _canonical(store, attrs, attr)
        if a is None:
            return None
        got = lookup(store, entity)
        if got is None:
            return None
        eid, name = got
        key = (attrs.index(a) << int(man["ent_bits"])) | int(eid)
        code = int(_walk(*_lattice(store, man), key))
        if code < 0:
            return None
        if a == "dob":
            value = str(code - int(man.get("dob_offset", 0)))
        else:
            value = value_at(store, attrs, a, code)
            if value is None:
                return None
        if key in set(_ambiguous_keys(store)):
            return None
        out = {"answered": True, "how": "exact", "entity": name, "attribute": a, "value": value}
        prov = _latest_provenance(store, name, a)
        if prov:
            out["provenance"] = prov
        return out
    except Exception:
        # any surprise (old format, missing file, damaged index) means the
        # full path answers, so a fast-path bug can never change an answer
        return None
