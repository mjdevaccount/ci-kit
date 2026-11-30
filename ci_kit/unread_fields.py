"""ci-unread-fields: a declared config field that NOTHING READS may not be added.

MOVED FROM a consumer (v1.69.0). There, a typed settings layer declared every knob in one place,
and fields outlived the code that read them: a provider retired, its five fields stayed, and the
config kept advertising a backend that no longer existed. Dead-code tools whitelist exactly these
("read by (de)serialization"), so nothing refused the next one. This gate does.

WHAT IS A FIELD: an annotated public class attribute (`name: T = ...`, not `_private`, not
`model_config`) on a class whose base is named by `--base` (`Domain`, `BaseSettings`, ... -- a
bare name or the last dotted part, so `pydantic_settings.BaseSettings` is `BaseSettings`), in a
tracked python file matching a `--define` (a file, or a `dir/` prefix).

WHAT IS A READ: an attribute access `<anything>.<field>`, or a `getattr(x, "field")` /
`hasattr(x, "field")` string, in a tracked python file under a `--dir` that is NOT a defining file.
The receiver is NOT resolved, on purpose: one settings instance travels as `s`, `settings`, `cfg`,
`self._s`, and a receiver rule would call a live field dead -- the error that deletes a real knob.
So a generic field name shadowed elsewhere reads as live: this gate UNDER-reports, it never
over-reports. A read inside a defining file does not count (a field read only by its own class is
still a knob nothing outside it moves).

A RATCHET, NOT A BAN: a `RatchetSet` over keys `<file>:<Class>.<field>`. A baselined unread field
stays until it is read or deleted; a NEW unread field fails. Exit 2 when the scan could not look:
no `--dir`, no `--define`, no `--base`; a `--dir` under its floor; a `--define` that matches no
tracked file; fewer than `--field-floor` fields found (zero fields makes every tree clean, which
is blindness, not a pass); a file that will not decode or parse.

  ci-unread-fields --dir DIR[:FLOOR] [--dir ...] --define PATH|DIR/ [...] --base NAME [...]
                   [--field-floor N] [--baseline ci/unread_fields_baseline.txt] [--write-baseline]
                   [--report] [--root DIR] [--selftest]

The clean line reads `<gate>: OK -- F field(s), S file(s) scanned, N unread (all baselined)`, so a
probe can extract the count with `[0-9]+ unread`. Exit 0 clean, 1 findings, 2 could not look.
"""
from __future__ import annotations

import ast
import pathlib
import sys
from collections.abc import Iterable, Mapping, Sequence

from ci_kit import astread, discover, site_lint
from ci_kit.ratchet import RatchetSet, kept_header

__all__ = ["fields", "main", "reads", "selftest", "unread"]

GATE = "unread-fields"
HEADER = (
    "# unread-fields baseline: config fields (`ci-unread-fields --define`) that no module under a\n"
    "# --dir reads by attribute or getattr/hasattr string. SHRINK-ONLY: a NEW unread field fails CI;\n"
    "# read it or delete it, then drop the line. Re-freeze: --write-baseline.\n"
)
_ATTR_FUNCS = frozenset({"getattr", "hasattr"})
_NOT_FIELDS = frozenset({"model_config"})


def _base_name(b: ast.expr) -> str:
    """`Domain` for `Domain`, `x.Domain`, and `Domain[T]`."""
    if isinstance(b, ast.Subscript):
        b = b.value
    return getattr(b, "id", None) or getattr(b, "attr", "")


def fields(tree: ast.Module, rel: str, bases: Iterable[str]) -> dict[str, int]:
    """{`rel:Class.field`: line} for every annotated public field on a class with a `bases` base."""
    want = frozenset(bases)
    out: dict[str, int] = {}
    for cls in ast.walk(tree):
        if isinstance(cls, ast.ClassDef) and any(_base_name(b) in want for b in cls.bases):
            for n in cls.body:
                if (isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
                        and not n.target.id.startswith("_") and n.target.id not in _NOT_FIELDS):
                    out[f"{rel}:{cls.name}.{n.target.id}"] = n.lineno
    return out


def reads(tree: ast.AST) -> set[str]:
    """Every attribute name accessed, plus every `getattr(x, "name")` / `hasattr` string."""
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute):
            out.add(n.attr)
        elif (isinstance(n, ast.Call) and getattr(n.func, "id", None) in _ATTR_FUNCS
              and len(n.args) >= 2 and isinstance(n.args[1], ast.Constant)
              and isinstance(n.args[1].value, str)):
            out.add(n.args[1].value)
    return out


def _defined(rel: str, defines: Sequence[str]) -> bool:
    return any(rel == d or (d.endswith("/") and rel.startswith(d)) for d in defines)


def _norm_define(d: str) -> str:
    n = site_lint.norm_dir(d)
    return n + "/" if d.replace(chr(92), "/").endswith("/") else n


def unread(defining: Mapping[str, str], readers: Mapping[str, str],
           bases: Iterable[str]) -> tuple[dict[str, int], set[str]]:
    """(every field found, keys of those no reader reads). Pure: sources in, verdict out."""
    found: dict[str, int] = {}
    for rel, src in sorted(defining.items()):
        found.update(fields(astread.parse(src, rel, gate=GATE), rel, bases))
    seen: set[str] = set()
    for rel, src in sorted(readers.items()):
        seen |= reads(astread.parse(src, rel, gate=GATE))
    return found, {k for k in found if k.rsplit(".", 1)[1] not in seen}


# ---- selftest -----------------------------------------------------------------------------------

_DEFS = ("from cfg import Domain\nclass Conf(Domain):\n    model_config = 1\n"
         "    live: int = 1\n    by_getattr: int = 2\n    by_hasattr: int = 3\n    dead: int = 4\n"
         "    _private: int = 5\n    self_read: int = 6\n    def f(self):\n        return self.self_read\n"
         "class Plain:\n    not_config: int = 7\n"
         "class Generic(lib.Domain[int]):\n    dotted: int = 8\n")
_READER = ('def f(c):\n    return c.live, c.dotted, getattr(c, "by_getattr", None), '
           'hasattr(c, "by_hasattr")\n')


def selftest() -> list[str]:
    """Both directions on sources built here: attribute, getattr and hasattr reads count; a read
    inside the defining file, a private name, `model_config` and a class without a named base do
    not; a dotted or subscripted base is still the base."""
    fails: list[str] = []
    found, dead = unread({"app/conf.py": _DEFS}, {"app/use.py": _READER}, ["Domain"])
    want = {f"app/conf.py:{k}" for k in ("Conf.live", "Conf.by_getattr", "Conf.by_hasattr",
                                         "Conf.dead", "Conf.self_read", "Generic.dotted")}
    if set(found) != want:
        fails.append(f"fields found {sorted(found)}, expected {sorted(want)}")
    if dead != {"app/conf.py:Conf.dead", "app/conf.py:Conf.self_read"}:
        fails.append(f"unread {sorted(dead)}; expected Conf.dead and Conf.self_read (a self-read "
                     f"inside the defining file is not a read)")
    if unread({"app/conf.py": _DEFS}, {}, ["NotABase"])[0]:
        fails.append("a class whose base was not named by --base yielded fields")
    ds = [_norm_define("app/conf.py"), _norm_define("app/flags/")]
    if not (_defined("app/conf.py", ds) and _defined("app/flags/x.py", ds)):
        fails.append("a --define file or dir prefix did not match")
    if _defined("app/flagsx.py", ds) or _defined("app/conf.py.bak", ds):
        fails.append("the --define matcher took a path that only shares a prefix")
    return fails


# ---- CLI ----------------------------------------------------------------------------------------

def _need(values: Sequence[str], flag: str) -> None:
    if not values:
        print(f"{GATE}: no {flag} given -- nothing to read (exit 2)", file=sys.stderr)
        raise SystemExit(2)


def _defining_files(root: pathlib.Path, defines: Sequence[str]) -> list[str]:
    """Tracked .py files matching each --define; a define that matches none exits 2."""
    out: set[str] = set()
    for d in defines:
        parent = d.rstrip("/") if d.endswith("/") else (d.rpartition("/")[0] or ".")
        rels = [p.relative_to(root).as_posix() for p in discover.tracked_or_empty((parent,), root=root)]
        got = [r for r in rels if _defined(r, (d,))]
        if not got:
            print(f"{GATE}: --define {d!r} matches no tracked python file -- the config surface it "
                  f"names is gone or misspelled, so every field would read as absent (exit 2)",
                  file=sys.stderr)
            raise SystemExit(2)
        out.update(got)
    return sorted(out)


def main(argv: Sequence[str] | None = None) -> int:
    ap = site_lint.gate_parser("ci-unread-fields", __doc__, baseline="ci/unread_fields_baseline.txt")
    ap.add_argument("--define", action="append", default=[], metavar="PATH|DIR/")
    ap.add_argument("--base", action="append", default=[], metavar="NAME")
    ap.add_argument("--field-floor", type=int, default=1, metavar="N")
    ap.add_argument("--report", action="store_true", help="list every unread field and exit 0")
    a, root, floors = site_lint.parse_gate(ap, argv, gate=GATE, selftest=selftest)
    _need(a.define, "--define")
    _need(a.base, "--base")
    defines = [_norm_define(d) for d in a.define]
    baseline = site_lint.under(root, a.baseline)
    state: dict[str, object] = {"found": {}, "scanned": 0}

    def scan() -> set[str]:
        defs = _defining_files(root, defines)
        readers = discover.tracked_floored(floors, gate=GATE, root=root,
                                           keep=lambda r: not _defined(r, defines))
        text = lambda r: site_lint.read_source(root / r, r, gate=GATE)  # noqa: E731
        found, dead = unread({r: text(r) for r in defs}, {r: text(r) for r in readers}, a.base)
        discover.require_scanned(len(found), gate=f"{GATE}[fields]", dirs=defines,
                                 floor=max(a.field_floor, 1))
        state["found"], state["scanned"] = found, len(readers) + len(defs)
        return dead

    def where(k: str) -> str:
        return f"{k.split(':', 1)[0]}:{state['found'][k]}"  # type: ignore[index]

    if a.report:
        dead = scan()
        print(f"{GATE}: {len(dead)} of {len(state['found'])} field(s) unread "  # type: ignore[arg-type]
              f"({state['scanned']} files scanned):")
        for k in sorted(dead):
            print(f"  {where(k)}  {k.split(':', 1)[1]}")
        return 0

    def ok(dead: set[str], gone: list[str]) -> str:
        tail = (f"; {len(gone)} baseline line(s) now read or gone -- tighten with --write-baseline"
                if gone else "")
        return (f"{GATE}: OK -- {len(state['found'])} field(s), {state['scanned']} file(s) "  # type: ignore[arg-type]
                f"scanned, {len(dead)} unread (all baselined){tail}")

    return site_lint.run(
        ["--write"] if a.write else [], gate=GATE, scan=scan, scanned=lambda: int(state["scanned"]),  # type: ignore[call-overload]
        scan_dirs=list(floors), ratchet=RatchetSet(baseline, kept_header(baseline, HEADER)),
        selftest=selftest, gained="unread config field(s)", floor=min(floors.values()),
        header=lambda n: f"{GATE}: {n} config field(s) nobody reads that the baseline does not list",
        describe=lambda k: (f"NEW: {k.split(':', 1)[1]} ({where(k)}) -- no module under "
                            f"{list(floors)} reads it by attribute or getattr/hasattr"),
        advice=("Read the field where it is meant to take effect, or do not declare it.",),
        ok=ok, written=lambda d: f"{GATE}: baseline written -- {len(d)} unread field(s) of "
                                  f"{len(state['found'])}")  # type: ignore[arg-type]


if __name__ == "__main__":
    sys.exit(main())
