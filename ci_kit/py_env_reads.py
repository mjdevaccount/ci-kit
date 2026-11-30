"""ci-py-env-reads: raw `os.environ` / `os.getenv` reads in python may not GROW outside the config surface.

MOVED FROM a consumer (v1.65.0). There, a typed settings layer existed -- one declared place per
environment variable, validated at boot -- and a third, undeclared surface kept growing beside it:
a bare `os.environ.get(...)` wherever a module wanted a knob. A raw read is a value nobody
validates, a default duplicated per call site (one variable was read raw in nine places), and an
`int()` that crashes at import on a typo instead of naming the variable. Typing the existing reads
did not stop the next one arriving, because nothing refused it. This gate does.

WHAT COUNTS AS A READ (AST, never grep), stated as the code behaves:
  * `os.environ.get(K)` / `.pop(K)` / `.setdefault(K)`, `os.getenv(K)`
  * `os.environ[K]` in LOAD position only -- `os.environ[K] = v` is a WRITE
  * `K in os.environ` / `K not in os.environ`
  * the same through `from os import environ, getenv` (bare `environ` / `getenv` names)
`env_reads()` also returns the key when it is a string literal, else None (a computed key is still
a read; a caller's own rule, e.g. "no variable with an owned prefix is read raw", can use the key).
NOT counted: `dict(os.environ)`, `{**os.environ}`, `env=os.environ` -- handing the whole environment
to a subprocess is plumbing, not a configuration decision taken from one variable.

The config surface itself is `--exempt`: a file path, or a directory prefix ending in `/` (every
file under it). Reads THERE are the reads everywhere else should become.

A RATCHET, NOT A BAN: a per-file `RatchetCount`. A file's count may not grow, a file not in the
baseline may not read the environment at all; shrinking is the cue to re-freeze. Each `--dir` is
held to its own floor of files read (`DIR:FLOOR`), so a directory the scan read nothing from is
exit 2, not a clean pass hidden in the total. Neighbour, not cover: `ci-env-reads` scans SHELL
pipelines that hand-parse a .env file; this one scans python.

  ci-py-env-reads --dir DIR[:FLOOR] [--dir ...] [--exempt PATH|DIR/ ...]
                  [--baseline ci/py_env_reads_baseline.txt] [--write-baseline] [--root DIR] [--selftest]

Exit 0 clean, 1 findings, 2 could not look (no --dir; a dir under its floor; a file that will not
decode or parse).
"""
from __future__ import annotations

import ast
import sys
from collections.abc import Sequence

from ci_kit import astread, discover, site_lint
from ci_kit.ratchet import RatchetCount, kept_header

__all__ = ["env_reads", "findings_in", "main", "selftest"]

GATE = "py-env-reads"
HEADER = (
    "# py-env-reads baseline: per-file count of raw os.environ / os.getenv reads outside the\n"
    "# declared config surface (`ci-py-env-reads --exempt`). SHRINK-ONLY: a NEW file or a GROWN\n"
    "# count fails CI. Re-freeze: --write-baseline (a RAISED number needs a reason in the PR).\n"
)

_ENVIRON_METHODS = frozenset({"get", "pop", "setdefault"})


def _is_environ(n: ast.AST) -> bool:
    return (isinstance(n, ast.Attribute) and n.attr == "environ") or (
        isinstance(n, ast.Name) and n.id == "environ")


def _is_getenv(f: ast.AST) -> bool:
    return (isinstance(f, ast.Attribute) and f.attr == "getenv") or (
        isinstance(f, ast.Name) and f.id == "getenv")


def _lit(n: ast.AST) -> str | None:
    return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None


def env_reads(tree: ast.AST) -> list[tuple[int, str | None]]:
    """(line, key-or-None) for every raw environment read in `tree`, in source order."""
    out: list[tuple[int, str | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            f = node.func
            environ_call = (isinstance(f, ast.Attribute) and f.attr in _ENVIRON_METHODS
                            and _is_environ(f.value))
            if environ_call or _is_getenv(f):
                out.append((node.lineno, _lit(node.args[0])))
        elif (isinstance(node, ast.Subscript) and _is_environ(node.value)
                and isinstance(node.ctx, ast.Load)):
            out.append((node.lineno, _lit(node.slice)))
        elif (isinstance(node, ast.Compare) and len(node.ops) == 1
                and isinstance(node.ops[0], ast.In | ast.NotIn)
                and _is_environ(node.comparators[0])):
            out.append((node.lineno, _lit(node.left)))
    return sorted(out)


def findings_in(text: str, rel: str = "<src>") -> list[int]:
    """Line of every raw read in one python source (a parse failure exits 2 naming `rel`)."""
    return [ln for ln, _ in env_reads(astread.parse(text, rel, gate=GATE))]


def _exempt(rel: str, exempt: Sequence[str]) -> bool:
    return any(rel == e or (e.endswith("/") and rel.startswith(e)) for e in exempt)


def _norm_exempt(e: str) -> str:
    d = site_lint.norm_dir(e)
    return d + "/" if e.replace(chr(92), "/").endswith("/") else d


# ---- selftest -----------------------------------------------------------------------------------

_SHAPES = (
    "import os\nfrom os import environ, getenv\n"
    'a = os.environ.get("A", "0")\nb = os.getenv("B")\nc = os.environ["C"]\n'
    'd = environ.get("D")\ne = getenv("E")\nf = "F" in os.environ\ng = os.environ.pop("G", None)\n'
    "h = os.environ.get(name)\n"                      # computed key: a read, key None
)
_NOT_READS = 'import os\nos.environ["W"] = "v"\nenv = dict(os.environ)\nenv2 = {**os.environ}\n'


def selftest() -> list[str]:
    """Both directions on sources built here: eight read shapes (one with a computed key) count,
    writes and whole-environment copies do not, and the exempt matcher takes a file and a dir."""
    fails: list[str] = []
    if (n := len(findings_in(_SHAPES))) != 8:
        fails.append(f"the eight read shapes counted {n}, not 8")
    keys = [k for _, k in env_reads(ast.parse(_SHAPES))]
    if None not in keys or sorted(k for k in keys if k) != list("ABCDEFG"):
        fails.append(f"keys were {keys}; expected A..G plus one computed (None)")
    if findings_in(_NOT_READS):
        fails.append("an environ WRITE or a whole-environment copy was counted as a read")
    ex = [_norm_exempt("app/settings.py"), _norm_exempt("app/flags/")]
    if not (_exempt("app/settings.py", ex) and _exempt("app/flags/x.py", ex)):
        fails.append("an exempt file or an exempt dir prefix was not exempt")
    if _exempt("app/flagsx.py", ex) or _exempt("app/settings.py.bak", ex):
        fails.append("the exempt matcher took a path that only shares a prefix")
    return fails


def main(argv: Sequence[str] | None = None) -> int:
    ap = site_lint.gate_parser("ci-py-env-reads", __doc__, baseline="ci/py_env_reads_baseline.txt")
    ap.add_argument("--exempt", action="append", default=[], metavar="PATH|DIR/")
    a, root, floors = site_lint.parse_gate(ap, argv, gate=GATE, selftest=selftest)
    if not floors:
        print(f"{GATE}: no --dir given -- nothing to read (exit 2)", file=sys.stderr)
        return 2
    baseline = site_lint.under(root, a.baseline)
    exempt = [_norm_exempt(e) for e in a.exempt]
    scanned = [0]

    def scan() -> dict[str, int]:
        files = discover.tracked_floored(floors, gate=GATE, root=root, keep=lambda r: not _exempt(r, exempt))
        scanned[0] = len(files)
        counts = {}
        for rel in files:
            n = len(findings_in(site_lint.read_source(root / rel, rel, gate=GATE), rel))
            if n:
                counts[rel] = n
        return counts

    return site_lint.run(
        ["--write"] if a.write else [], gate=GATE, scan=scan, scanned=lambda: scanned[0],
        scan_dirs=list(floors), ratchet=RatchetCount(baseline, kept_header(baseline, HEADER)),
        selftest=selftest, gained="raw env read(s)", floor=min(floors.values()), advice=(
            "Declare the variable in the config surface (an --exempt path) and read it from there:",
            "one validated definition, one default, a boot failure that names it."))


if __name__ == "__main__":
    sys.exit(main())
