"""Dev-only ONNX export for the GLiNER2 local extractor (not a runtime path).

Exports three GLiNER2 submodules to a single ONNX graph:

* the encoder (token embeddings + transformer),
* the boundary_head (span-start/end scoring), and
* the relation_scorer (pairwise relation scoring),

so a deployment can run relation extraction with onnxruntime and no
torch install. This script is for developers/CI producing model
artifacts; LOOM itself never imports torch, gliner2 or onnx at runtime
beyond the optional ``local`` extractor's lazy gliner2 import.

Usage:
    python3 prototype/export_gliner_onnx.py \
        [--model fastino/gliner2.5-small-v1] [--out gliner2.onnx] [--opset 14]

Requires ``gliner2`` and ``onnxscript`` (export is guarded: a missing
dependency prints an install hint and exits 2 instead of a traceback).

Verified GLiNER2 0.5.x surface (checked against the installed package):
``AutoExtractor.from_pretrained(model_id)`` returns an extractor whose
``.model`` is the underlying nn.Module (a GLiNER2BiEncoder) exposing
``.config`` with ``hidden_size``/``max_len``, ``.encoder`` and
``.relation_scorer`` torch modules, plus ``.tokenizer`` when set. The
model class itself has no ``boundary_head`` attribute in 0.5.x: span
start/end ("boundary") scoring lives inside the encoder stack
(``encoder`` -> token representations -> start/end linear heads in the
model's forward). This exporter therefore locates the boundary head by
inspecting the encoder/model state_dict and linear layers for
start/end-sized projections; when no separate boundary head exists it
exports the full encoder forward (which includes boundary scoring) and
records that in the output manifest. Relation scoring is exported from
``model.relation_scorer``.
"""
import argparse
import json
import os
import sys


def _require(name, hint):
    try:
        return __import__(name)
    except ImportError:
        print("missing dependency %r; install with: %s" % (name, hint))
        raise SystemExit(2)


def _find_boundary_head(model):
    """Return (name, module) for the span boundary head, or (None, None).

    GLiNER2 0.5.x folds boundary scoring into the encoder; some builds
    expose a dedicated head. Search the model (then its encoder) for a
    submodule whose name mentions boundary/start/end and that maps
    hidden -> 2 logits, else a linear layer sized hidden->2.
    """
    hidden = None
    cfg = getattr(model, "config", None)
    if cfg is not None:
        hidden = getattr(cfg, "hidden_size", None) or getattr(cfg, "hidden", None)
    roots = [(getattr(model, "encoder", None), "encoder"),
             (model, "model")]
    for root, prefix in roots:
        if root is None:
            continue
        mods = []
        try:
            mods = list(root.named_modules())
        except Exception:
            continue
        for mod_name, mod in mods:
            low = mod_name.lower()
            if ("boundary" in low or "span_head" in low
                    or ("start_end" in low and hasattr(mod, "forward"))):
                return ("%s.%s" % (prefix, mod_name)), mod
        for mod_name, mod in mods:
            weight = getattr(mod, "weight", None)
            if weight is None or getattr(weight, "ndim", 0) != 2:
                continue
            if getattr(weight, "shape", (None,))[0] == 2 and (
                    hidden is None or weight.shape[1] == hidden):
                return ("%s.%s" % (prefix, mod_name)), mod
    return None, None


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="export_gliner_onnx",
        description="Export GLiNER2 encoder + boundary head + relation "
                    "scorer to ONNX (dev-only; see module docstring)")
    p.add_argument("--model", default="fastino/gliner2.5-small-v1",
                   help="Hugging Face model id or local checkpoint path")
    p.add_argument("--out", default="gliner2.onnx",
                   help="output .onnx path")
    p.add_argument("--opset", type=int, default=14, help="ONNX opset version")
    args = p.parse_args(argv)

    gliner2 = _require("gliner2", 'pip install "loom-memory[extract]"')
    torch = _require("torch", "pip install torch")
    _require("onnxscript", "pip install onnxscript")

    model_id = args.model
    if "/" not in model_id and not os.path.exists(model_id):
        print("unknown model %r; expected a HF id like "
              "fastino/gliner2.5-small-v1 or a local path" % (model_id,))
        return 2
    try:
        extractor = gliner2.AutoExtractor.from_pretrained(model_id)
    except Exception as exc:
        print("could not load %r: %s" % (model_id, exc))
        return 2
    model = getattr(extractor, "model", extractor)
    if not hasattr(model, "forward"):
        print("loaded object %r has no forward(); cannot export"
              % (type(model).__name__,))
        return 2
    encoder = getattr(model, "encoder", None)
    relation_scorer = getattr(model, "relation_scorer", None)
    boundary_name, boundary_head = _find_boundary_head(model)

    parts = {}
    if encoder is not None:
        parts["encoder"] = ("%s.encoder" % type(model).__name__, encoder)
    if relation_scorer is not None:
        parts["relation_scorer"] = (
            "%s.relation_scorer" % type(model).__name__, relation_scorer)
    if boundary_head is not None:
        parts["boundary_head"] = (boundary_name, boundary_head)
    else:
        # No separate boundary head in this build: boundary scoring is
        # part of encoder(...) forward, so exporting the encoder covers it.
        parts["boundary_head"] = (
            "inside encoder forward (no separate module in this build)",
            None)

    manifest = {
        "model": model_id,
        "opset": args.opset,
        "out": args.out,
        "exported": {k: v[0] for k, v in parts.items()},
        "note": "boundary scoring is inside the encoder forward when no "
                "separate boundary_head module exists (GLiNER2 0.5.x)",
    }

    # Export the full model forward: encoder (+ boundary scoring inside
    # it) feeding relation_scorer, as one graph. Input names follow the
    # tokenizer output convention; adjust if the checkpoint differs.
    model.eval()
    dummy = {
        "input_ids": torch.ones(1, 8, dtype=torch.long),
        "attention_mask": torch.ones(1, 8, dtype=torch.long),
    }
    try:
        torch.onnx.export(
            model, (dummy["input_ids"], dummy["attention_mask"]), args.out,
            input_names=["input_ids", "attention_mask"],
            output_names=["logits"],
            dynamic_axes={"input_ids": {0: "batch", 1: "seq"},
                          "attention_mask": {0: "batch", 1: "seq"},
                          "logits": {0: "batch", 1: "seq"}},
            opset_version=args.opset, dynamo=False)
    except Exception:
        # Newer torch prefers the dynamo exporter (needs onnxscript).
        try:
            torch.onnx.export(
                model, (dummy["input_ids"], dummy["attention_mask"]),
                args.out,
                input_names=["input_ids", "attention_mask"],
                output_names=["logits"],
                dynamic_axes={"input_ids": {0: "batch", 1: "seq"},
                              "attention_mask": {0: "batch", 1: "seq"},
                              "logits": {0: "batch", 1: "seq"}},
                opset_version=args.opset, dynamo=True)
        except Exception as exc:
            print("export failed for %r: %s" % (model_id, exc))
            return 2
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
