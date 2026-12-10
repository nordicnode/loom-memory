"""Who can turn text into candidate facts.

Round 15 makes the extractor a named backend instead of a hard-coded function,
so a smarter parser can plug in without changing the store, the CLI or the MCP
tools. Three tiers are declared:

  grammar   the deterministic patterns in `loom_core` (installed, the default)
  local     a small model that runs on this machine (not installed)
  llm       a remote model that proposes facts in prose (not installed)

Only `grammar` ships this round. The other two are listed so a caller can see
what exists and what it has to install. A name that is not here is an error
that names the available extractors, never a silent fallback.
"""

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

LOCAL = Extractor(
    "local", "model", False,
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
