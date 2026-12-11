#!/usr/bin/env python3
"""LOOM command-line interface (agent-first: JSON in/out, no prompts).

Examples:
  ./loom demo
  ./loom ingest --csv data/wikidata_people.csv --store /tmp/opencode/store
  ./loom ingest-text --text data/sample_facts.txt --store /tmp/opencode/docstore
  ./loom query --store /tmp/opencode/store --entity "Ada Lovelace" --attr employer
  ./loom query --store /tmp/opencode/store --entity "Ada Lovelace"        # every fact about her
  ./loom query --store /tmp/opencode/store --attr employer --value Google  # who works at Google
  ./loom query-text --store /tmp/opencode/store --question "When was Ada Lovelace born?"
  ./loom query-text --store /tmp/opencode/store --questions questions.txt
  ./loom alias --store /tmp/opencode/store --attribute employer --alias works_at
  ./loom aliases --store /tmp/opencode/store
  ./loom explain --store /tmp/opencode/store --entity "Ada Lovelace" --attr employer
  ./loom update --store /tmp/opencode/store --entity "Ada Lovelace" --attr employer --value "Analytical Engines Ltd"
  ./loom update-batch --store /tmp/opencode/store --csv changes.csv      # many updates, one process
  ./loom compact --store /tmp/opencode/store --keep-roots 1             # drop old versions
  ./loom compact --store /tmp/opencode/store --dry-run                  # measure, change nothing
  ./loom extractors         # which parsers exist and which are installed
  ./loom ingest-triples --text src.txt --candidates facts.json --store /tmp/opencode/s2
  ./loom bench-docs --json            # recall/precision on benchmark/docs_corpus.jsonl
  ./loom stats --store /tmp/opencode/store
  ./loom stores --root /tmp/opencode
  ./loom mcp            # run the MCP server on stdio
  ./loom bench --quick
  ./loom test
All commands print a single JSON object (or array for demo) to stdout.
Input/usage errors print {"error": "..."} and exit 2. Abstentions are
successful answers: {"answered": false, "how": "ambiguous"|"abstain"}.
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastidx
from linkutil import find_entity, load_persisted_linker


class _LazyModule:
    """Import a module on first use.

    loom_core (and loom_schema behind it) imports numpy, which costs about
    0.2 s of every process start. A cold exact query is answered from the
    binary index files instead, so the import must not happen before that
    attempt (round-14 review: 0.22 s cold query at 200k names).
    """

    def __init__(self, name):
        self._name = name
        self._module = None

    def __getattr__(self, attr):
        if self._module is None:
            import importlib
            self._module = importlib.import_module(self._name)
        return getattr(self._module, attr)


loom_core = _LazyModule("loom_core")
loom_schema = _LazyModule("loom_schema")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


_FAST_FLAGS = ("--store", "--entity", "--attr", "--root")


def _fast_query(argv):
    """Answer a plain `query` before argparse and numpy are imported.

    -> (result, pretty) or None. Only the exact shape a cold exact query needs
    is accepted: anything else (a reverse lookup, an entity summary, a flag
    this does not know, a missing value) falls through to the normal command,
    so the parser still owns usage errors (round-14 review).
    """
    i, pretty = 0, False
    while i < len(argv) and argv[i] == "--pretty":
        pretty, i = True, i + 1
    if i >= len(argv) or argv[i] != "query":
        return None
    opts, rest, j = {}, argv[i + 1:], 0
    while j < len(rest):
        tok = rest[j]
        if tok == "--pretty":
            pretty, j = True, j + 1
            continue
        name, eq, val = tok.partition("=")
        if name in _FAST_FLAGS:
            if eq:
                opts[name[2:]], j = val, j + 1
            elif j + 1 < len(rest):
                opts[name[2:]], j = rest[j + 1], j + 2
            else:
                return None
            continue
        return None
    if not (opts.get("store") and opts.get("entity") and opts.get("attr")):
        return None
    try:
        root = int(opts["root"]) if "root" in opts else None
    except ValueError:
        return None
    res = fastidx.try_query(opts["store"], opts["entity"], opts["attr"], root_index=root)
    return None if res is None else (res, pretty)


def emit(obj, pretty=False, code=0):
    print(json.dumps(obj, indent=2 if pretty else None, ensure_ascii=False))
    return code


def cmd_ingest(args):
    result = loom_core.ingest_csv(args.csv, args.store, args.max_persons,
                                  extractor=args.extractor)
    if getattr(args, "quiet", False):
        return 0
    return emit(result, args.pretty)


def cmd_ingest_text(args):
    return emit(loom_core.ingest_text(args.text, args.store,
                                      resolve_pronouns=args.resolve_pronouns,
                                      extractor=args.extractor,
                                      min_confidence=getattr(args, "min_confidence", 0.6)), args.pretty)


def cmd_ingest_triples(args):
    return emit(loom_core.ingest_triples(args.text, args.candidates, args.store,
                                         create_attribute=args.create_attribute,
                                         extractor=args.extractor,
                                         min_confidence=args.min_confidence), args.pretty)


def cmd_extractors(args):
    import extractors
    return emit(extractors.describe(), args.pretty)


def cmd_query(args):
    if args.entity is not None and args.value is not None:
        raise ValueError("use either --entity or --value, not both")
    if args.value is not None:
        if not args.attr:
            raise ValueError("--value needs --attr: it answers 'which entities have this value'")
        return emit(loom_core.reverse_lookup(args.store, args.attr, args.value, root_index=args.root),
                    args.pretty)
    if args.entity is None:
        raise ValueError("either --entity or --value is required")
    if not args.attr:
        # "tell me everything about X" is the first command an agent reaches for
        return emit(loom_core.entity_summary(args.store, args.entity, root_index=args.root), args.pretty)
    fast = fastidx.try_query(args.store, args.entity, args.attr, root_index=args.root)
    if fast is not None:
        return emit(fast, args.pretty)
    return emit(loom_core.query_entity(args.store, args.entity, args.attr, root_index=args.root), args.pretty)


def _read_questions(path):
    if not os.path.exists(path):
        raise FileNotFoundError(f"no such questions file: {path}")
    with open(path, encoding="utf-8-sig") as f:
        qs = [ln.strip() for ln in f if ln.strip()]
    if not qs:
        raise ValueError(f"{path}: no questions (one question per line)")
    return qs


def cmd_query_text(args):
    if args.questions and args.question:
        raise ValueError("use either --question or --questions, not both")
    if args.questions:
        # one process, one store load: 100 questions stay far under a second
        return emit(loom_core.query_text_batch(args.store, _read_questions(args.questions)),
                    args.pretty)
    if not args.question:
        raise ValueError("either --question or --questions is required")
    return emit(loom_core.query_text(args.store, args.question, root_index=args.root), args.pretty)


def cmd_alias(args):
    return emit(loom_core.register_alias(args.store, args.attribute, args.alias), args.pretty)


def cmd_aliases(args):
    return emit(loom_core.list_aliases(args.store), args.pretty)


def cmd_explain(args):
    return emit(loom_core.explain_fact(args.store, args.entity, args.attr, root_index=args.root),
                args.pretty)


def cmd_delete(args):
    return emit(loom_core.delete_fact(args.store, args.entity, args.attr), args.pretty)


def cmd_update(args):
    return emit(loom_core.update_fact(args.store, args.entity, args.attr, args.value,
                                      create_entity=args.create_entity,
                                      create_attribute=args.create_attribute,
                                      source=args.source, confidence=args.confidence), args.pretty)


def cmd_update_batch(args):
    return emit(loom_schema.update_batch(args.store, args.csv, source=args.source,
                                         create_entity=args.create_entity or args.create,
                                         create_attribute=args.create_attribute or args.create),
                args.pretty)


def cmd_merge(args):
    return emit(loom_core.merge_csv(args.store, args.csv, source=args.source), args.pretty)


def cmd_add_entity(args):
    return emit(loom_core.add_entity(args.store, args.name), args.pretty)


def cmd_add_attribute(args):
    return emit(loom_core.add_attribute(args.store, args.attribute), args.pretty)


def cmd_stats(args):
    return emit(loom_core.store_stats(args.store), args.pretty)


def cmd_compact(args):
    return emit(loom_core.compact_store(args.store, keep_roots=args.keep_roots,
                                        dry_run=args.dry_run), args.pretty)


def cmd_bench_docs(args):
    import bench_docs
    return emit(bench_docs.run(args.corpus, extractor=args.extractor), args.pretty)


def cmd_stores(args):
    return emit(loom_core.list_stores(args.root), args.pretty)


_DEMO_SAMPLE = [
    ("Q1", "Ada Lovelace", "London", "Analytical Engines Ltd", "1815-12-10T00:00:00Z"),
    ("Q2", "Charles Babbage", "London", "University of London", "1791-12-26T00:00:00Z"),
    ("Q3", "Marie Curie", "Warsaw", "Sorbonne University", "1867-11-07T00:00:00Z"),
    ("Q4", "Alan Turing", "London", "Bletchley Park", "1912-06-23T00:00:00Z"),
    ("Q5", "Grace Hopper", "New York City", "US Navy", "1906-12-09T00:00:00Z"),
    ("Q6", "Katherine Johnson", "White Sulphur Springs", "NASA", "1918-08-26T00:00:00Z"),
    ("Q7", "Donald Knuth", "Milwaukee", "Stanford University", "1938-01-10T00:00:00Z"),
    ("Q8", "Margaret Hamilton", "Paoli", "NASA", "1936-08-17T00:00:00Z"),
]


def cmd_demo(args):
    import csv as _csv, tempfile as _tf
    csv_path = args.csv or os.path.join(ROOT, "data", "wikidata_people.csv")
    source_label = csv_path
    tmp_cleanup = None
    if not os.path.exists(csv_path):
        # pip-installed package: bundled dataset is not included; fall back
        # to a small built-in sample so `loom demo` always works.
        fd, tmp_cleanup = _tf.mkstemp(suffix=".csv", prefix="loom_demo_")
        with os.fdopen(fd, "w", newline="") as f:
            w = _csv.writer(f)
            w.writerow(["person", "personLabel", "birthPlaceLabel", "employerLabel", "dob"])
            for row in _DEMO_SAMPLE:
                w.writerow(row)
        csv_path = tmp_cleanup
        source_label = "bundled-sample"
    try:
        loom_core.ingest_csv(csv_path, args.store, args.max_persons)
    finally:
        if tmp_cleanup:
            try: os.unlink(tmp_cleanup)
            except OSError: pass
    man, lat = loom_core.load_store(args.store)
    linker = load_persisted_linker(args.store, man)
    demo_qs = []
    for name in linker.names[:200]:
        ent, how = linker.link(name)
        if ent is not None and loom_core.do_lookup(man, lat, ent, "employer"):
            demo_qs.append(f"Who does {name} work for?")
            demo_qs.append(f"When was {name} born?")
            demo_qs.append(f"Where was {name} born?")
            break
    out = []
    for q in demo_qs:
        ent, ai, how = find_entity(q, linker, attrs=man["attrs"])
        if ent is None:
            out.append({"question": q, "answered": False, "how": how})
        else:
            attr = man["attrs"][ai]
            out.append({"question": q, "answered": True, "how": how,
                        "entity": linker.names[ent], "attribute": attr,
                        "value": loom_core.do_lookup(man, lat, ent, attr)})
    return emit({"store": args.store, "source": source_label, "demo_answers": out}, args.pretty)


def _repo_script(name):
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    if not os.path.exists(p):
        raise ValueError(f"{name} is not included in the pip package; clone the repo to run it: "
                         "git clone https://github.com/nordicnode/loom-memory.git")
    return p


def cmd_bench(args):
    import subprocess
    bench = _repo_script("bench.py")
    cmd = [sys.executable, bench]
    if args.quick:
        cmd += ["--entities", "3000", "--queries", "400", "--out", os.path.join(ROOT, "results", "bench_quick.json")]
    return subprocess.run(cmd).returncode


def cmd_test(args):
    import subprocess
    t = _repo_script("test_loom.py")
    return subprocess.run([sys.executable, t]).returncode


def cmd_ui(args):
    import ui_server
    return ui_server.run(args.host, args.port, args.store)


def cmd_mcp(args):
    import mcp_server
    return mcp_server.run()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    hit = _fast_query(argv)
    if hit is not None:
        return emit(hit[0], hit[1])
    import argparse

    class JsonParser(argparse.ArgumentParser):
        def error(self, message):
            print(json.dumps({"error": message}))
            raise SystemExit(2)

    p = JsonParser(prog="loom", description="LOOM: compiled lattice memory for LLM facts (JSON in/out)")
    p.add_argument("--pretty", action="store_true", help="indent JSON output")
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("ingest", help="compile a CSV into a LOOM store")
    pi.add_argument("--csv", required=True); pi.add_argument("--store", required=True)
    pi.add_argument("--max-persons", type=int, default=None)
    pi.add_argument("--extractor", default="grammar",
                    help="extractor that proposed the facts (default grammar)")
    pi.set_defaults(fn=cmd_ingest)

    pit = sub.add_parser("ingest-text", help="extract facts from simple prose/triple lines, then ingest")
    pit.add_argument("--text", required=True); pit.add_argument("--store", required=True)
    pit.add_argument("--resolve-pronouns", action="store_true",
                     help="attach he/she/they/it to the one subject of the sentence before it "
                          "in the same paragraph (off by default)")
    pit.add_argument("--extractor", default="grammar",
                     help="which extractor reads the text (default grammar; see `loom extractors`)")
    pit.add_argument("--min-confidence", type=float, default=0.6,
                     help="local extractor: reject a candidate below this confidence (default 0.6)")
    pit.set_defaults(fn=cmd_ingest_text)

    pie = sub.add_parser("extractors", help="list the extractors and say which are installed")
    pie.set_defaults(fn=cmd_extractors)

    ptp = sub.add_parser("ingest-triples",
                         help="store proposed facts only when the source text proves them")
    ptp.add_argument("--text", required=True, help="the source text the quotes come from")
    ptp.add_argument("--candidates", required=True,
                     help="JSON array of {entity, attribute, value, quote, confidence?}")
    ptp.add_argument("--store", required=True)
    ptp.add_argument("--create-attribute", action="store_true",
                     help="add an attribute the store does not know instead of rejecting it")
    ptp.add_argument("--extractor", default="grammar",
                     help="extractor that proposed the candidates (default grammar)")
    ptp.add_argument("--min-confidence", type=float, default=0.6,
                     help="reject a candidate below this confidence (default 0.6)")
    ptp.set_defaults(fn=cmd_ingest_triples)

    pq = sub.add_parser("query", help="lookup by entity+attribute, by entity alone, or by value (reverse)")
    pq.add_argument("--store", required=True)
    pq.add_argument("--entity", default=None,
                    help="entity name; with no --attr, returns every fact stored for it")
    pq.add_argument("--attr", default=None, help="attribute name (a registered alias is accepted)")
    pq.add_argument("--value", default=None,
                    help="reverse lookup: every entity holding this value (needs --attr)")
    pq.add_argument("--root", type=int, default=None, help="temporal root index (see stats/roots)")
    pq.set_defaults(fn=cmd_query)

    pt = sub.add_parser("query-text", help="natural-question lookup (linker + lattice)")
    pt.add_argument("--store", required=True)
    pt.add_argument("--question", default=None, help="one natural question")
    pt.add_argument("--questions", default=None,
                    help="file with one question per line; answers in the same order")
    pt.add_argument("--root", type=int, default=None, help="temporal root index")
    pt.set_defaults(fn=cmd_query_text)

    pal = sub.add_parser("alias", help="register synonyms for one attribute (one relation, one name)")
    pal.add_argument("--store", required=True); pal.add_argument("--attribute", required=True)
    pal.add_argument("--alias", action="append", required=True,
                     help="alias for the attribute; repeat for more")
    pal.set_defaults(fn=cmd_alias)

    pals = sub.add_parser("aliases", help="list the attribute aliases of a store")
    pals.add_argument("--store", required=True)
    pals.set_defaults(fn=cmd_aliases)

    pex = sub.add_parser("explain", help="history of one fact (ingest/update/delete, oldest first)")
    pex.add_argument("--store", required=True); pex.add_argument("--entity", required=True)
    pex.add_argument("--attr", required=True)
    pex.add_argument("--root", type=int, default=None, help="read the current value at this root")
    pex.set_defaults(fn=cmd_explain)

    pu = sub.add_parser("update", help="persistent single-fact update (path-copying)")
    pu.add_argument("--store", required=True); pu.add_argument("--entity", required=True)
    pu.add_argument("--attr", required=True); pu.add_argument("--value", required=True)
    pu.add_argument("--source", default=None, help="provenance source label")
    pu.add_argument("--confidence", type=float, default=None, help="provenance confidence 0..1")
    pu.add_argument("--create-entity", action="store_true", help="add the entity first if unknown")
    pu.add_argument("--create-attribute", action="store_true", help="add the attribute first if unknown")
    pu.set_defaults(fn=cmd_update)

    pub = sub.add_parser("update-batch",
                         help="apply many entity,attribute,value updates in one process")
    pub.add_argument("--store", required=True); pub.add_argument("--csv", required=True)
    pub.add_argument("--source", default=None, help="provenance source label recorded per fact")
    pub.add_argument("--create", action="store_true",
                     help="add unknown entities and attributes instead of skipping their rows")
    pub.add_argument("--create-entity", action="store_true",
                     help="add an unknown entity instead of skipping its row")
    pub.add_argument("--create-attribute", action="store_true",
                     help="add an unknown attribute instead of skipping its row")
    pub.set_defaults(fn=cmd_update_batch)

    pm = sub.add_parser("merge", help="bulk-merge a CSV of facts into an existing store")
    pm.add_argument("--store", required=True); pm.add_argument("--csv", required=True)
    pm.add_argument("--source", default=None, help="provenance source label recorded per fact")
    pm.set_defaults(fn=cmd_merge)

    pae = sub.add_parser("add-entity", help="append a new entity (rebuild only at bit capacity)")
    pae.add_argument("--store", required=True); pae.add_argument("--name", required=True)
    pae.set_defaults(fn=cmd_add_entity)

    paa = sub.add_parser("add-attribute", help="append a new attribute (rebuild only at bit capacity)")
    paa.add_argument("--store", required=True); paa.add_argument("--attribute", required=True)
    paa.set_defaults(fn=cmd_add_attribute)

    pdel = sub.add_parser("delete", help="delete a fact (tombstone; old roots keep it)")
    pdel.add_argument("--store", required=True); pdel.add_argument("--entity", required=True); pdel.add_argument("--attr", required=True)
    pdel.set_defaults(fn=cmd_delete)

    ps = sub.add_parser("stats", help="describe a store")
    ps.add_argument("--store", required=True)
    ps.set_defaults(fn=cmd_stats)

    pco = sub.add_parser("compact", help="keep only the newest versions of a store (drop old roots)")
    pco.add_argument("--store", required=True)
    pco.add_argument("--keep-roots", type=int, default=1,
                     help="how many versions to keep, newest last (default 1)")
    pco.add_argument("--dry-run", action="store_true",
                     help="report the sizes and the roots, change nothing")
    pco.set_defaults(fn=cmd_compact)

    pbd = sub.add_parser("bench-docs", help="document-corpus benchmark: recall, precision, false facts")
    pbd.add_argument("--json", action="store_true", help="print the numbers as JSON (default)")
    pbd.add_argument("--corpus", default=None,
                     help="corpus file (default benchmark/docs_corpus.jsonl)")
    pbd.add_argument("--extractor", default="grammar",
                     help="extractor to measure (default grammar)")
    pbd.set_defaults(fn=cmd_bench_docs)

    pst = sub.add_parser("stores", help="list LOOM stores under a root directory")
    pst.add_argument("--root", required=True)
    pst.set_defaults(fn=cmd_stores)

    pd_ = sub.add_parser("demo", help="one-command end-to-end demo on the bundled Wikidata sample")
    pd_.add_argument("--store", default="/tmp/opencode/loom_demo_store")
    pd_.add_argument("--csv", default=None)
    pd_.add_argument("--max-persons", type=int, default=None)
    pd_.set_defaults(fn=cmd_demo)

    pb = sub.add_parser("bench", help="run the Python benchmark (--quick for smoke test)")
    pb.add_argument("--quick", action="store_true")
    pb.set_defaults(fn=cmd_bench)

    ptest = sub.add_parser("test", help="run the correctness test suite")
    ptest.set_defaults(fn=cmd_test)

    pui = sub.add_parser("ui", help="run the web UI (ask questions, add documents)")
    pui.add_argument("--host", default="127.0.0.1"); pui.add_argument("--port", type=int, default=8765)
    pui.add_argument("--store", default="")
    pui.set_defaults(fn=cmd_ui)

    pmcp = sub.add_parser("mcp", help="run the MCP server on stdio (for LLM clients)")
    pmcp.set_defaults(fn=cmd_mcp)

    for sp in sub.choices.values():
        # default=SUPPRESS, so a global --pretty before the command is not
        # reset to False by the subparser (round-4 review: ./loom --pretty
        # stats used to print compact JSON and say nothing)
        sp.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS,
                        help="indent JSON output (also accepted before the command)")
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError, KeyError) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
