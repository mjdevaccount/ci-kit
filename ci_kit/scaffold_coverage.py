"""ci-scaffold-coverage: how many of a repo's gate scripts still hand-roll their CLI -- shrink-only.

MOVED FROM a consumer (v1.76.0). The kit ships the gate scaffold (`site_lint.run` for a ratchet,
`site_lint.check` for pass/fail: `--selftest`, `--write`, exit 0 clean / 1 findings / 2 could not
look) and the parse reader that exits 2 instead of skipping (`astread`). A kit nothing at home
invokes is a guard nothing invokes; this counts who invokes it. Measured in the source repo: two of
46 gates called `run` when it was armed, 43 of 43 by the time it moved, and the ceiling is 0.

WHAT COUNTS AS ON THE SCAFFOLD: the module imports `site_lint` from `ci_kit` (or `run` / `check`
from `ci_kit.site_lint`) AND calls one of them inside the module-level `def main`, its
`if __name__ == "__main__":` block, or a module-level function those reach by name (transitively).
Read from the AST: a docstring or comment mention is not one, nor an import with no call, nor a
call from a helper the CLI never reaches. DELEGATION counts one hop: a wrapper whose CLI calls a
kit module's `main` is on the scaffold when that INSTALLED module is itself a direct caller. A kit
module that will not resolve is exit 2 (could not look), never "hand-rolled".

THE BASELINE lists every gate still hand-rolled (its file stem), each directly under a `# why:`
line saying why it has not moved (a bare key is a finding). It is SHRINK-ONLY and HAND-EDITED:
there is no write flag, because a rewrite would drop the reasons. A key the scan no longer reports
is a finding too, so the file always says the true count.

  ci-scaffold-coverage --gates 'scripts/lint_*.py' [--baseline ci/scaffold_coverage_baseline.txt]
                       [--exclude STEM ...] [--root DIR] [--selftest]

`--gates` is an fnmatch pattern over tracked paths; its directory is the scan dir. `--exclude STEM`
leaves a gate out of the count while another change owns it (say why in the args file). The OK
line is the telemetry: on / scanned / delegated / hand-rolled / excluded.
"""
from __future__ import annotations

import ast
import fnmatch
import importlib.util
import pathlib
import posixpath
import re
import sys
from collections.abc import Sequence

from ci_kit import astread, discover, site_lint
from ci_kit.ratchet import RatchetSet

GATE = "ci-scaffold-coverage"
_WHY_RE = re.compile(r"^#\s*why:[ \t]*\w")
#: The kit's two CLIs: `run` (a ratchet) and `check` (pass/fail, no baseline).
_CLIS = frozenset({"run", "check"})


def on_scaffold(tree: ast.Module) -> bool:
    """True when the module's CLI runs on the kit's `site_lint.run` / `check` (see `scaffold_kind`)."""
    return scaffold_kind(tree) is not None


def _bindings(tree: ast.Module) -> tuple[set[str], set[str], dict[str, str], dict[str, str]]:
    """(names bound to site_lint, names bound to run/check, alias -> kit module, alias -> kit main)."""
    modules: set[str] = set()
    runs: set[str] = set()
    kit_mods: dict[str, str] = {}
    kit_mains: dict[str, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.level == 0:
            if n.module == "ci_kit":
                modules |= {a.asname or a.name for a in n.names if a.name == "site_lint"}
            elif n.module == "ci_kit.site_lint":
                runs |= {a.asname or a.name for a in n.names if a.name in _CLIS}
            if n.module and (n.module == "ci_kit" or n.module.startswith("ci_kit.")):
                for a in n.names:
                    if a.name == "main":
                        kit_mains[a.asname or a.name] = n.module
                    elif a.name != "site_lint":
                        kit_mods[a.asname or a.name] = f"{n.module}.{a.name}"
        elif isinstance(n, ast.Import):
            modules |= {a.asname or a.name for a in n.names if a.name == "ci_kit.site_lint"}
    return modules, runs, kit_mods, kit_mains


def scaffold_kind(tree: ast.Module, *, follow: bool = True) -> str | None:
    """"direct" when the CLI calls `site_lint.run` / `check` itself; "delegated" when it calls a kit
    module's `main` whose OWN installed source is direct; None otherwise. LookupError when a kit
    module it delegates to cannot be found (the caller exits 2)."""
    modules, runs, kit_mods, kit_mains = _bindings(tree)
    delegated: list[str] = []
    for root in _entry_points(tree):
        for n in ast.walk(root):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            if isinstance(f, ast.Attribute) and f.attr in _CLIS and ast.unparse(f.value) in modules:
                return "direct"
            if isinstance(f, ast.Name) and f.id in runs:
                return "direct"
            if isinstance(f, ast.Attribute) and f.attr == "main" and isinstance(f.value, ast.Name) \
                    and f.value.id in kit_mods:
                delegated.append(kit_mods[f.value.id])
            elif isinstance(f, ast.Name) and f.id in kit_mains:
                delegated.append(kit_mains[f.id])
    if follow and any(_kit_cli_is_direct(m) for m in delegated):
        return "delegated"
    return None


def _kit_cli_is_direct(dotted: str) -> bool:
    """Is the installed kit module's own CLI on site_lint? One hop: it must call run/check itself."""
    spec = importlib.util.find_spec(dotted)
    if spec is None or not spec.origin or not spec.origin.endswith(".py"):
        raise LookupError(f"{dotted}: not an installed ci-kit module -- cannot tell whether its "
                          "CLI is on the scaffold")
    tree = astread.parse_file(pathlib.Path(spec.origin), gate=GATE, origin=dotted)
    return scaffold_kind(tree, follow=False) == "direct"


def _entry_points(tree: ast.Module) -> list[ast.AST]:
    """`def main`, the `__main__` block, and the module-level functions they call by name,
    transitively (`main` -> `_run` -> `run` counts). A `run` reached only from a selftest or an
    uncalled helper is a scaffold the CLI never reaches: argparse would still decide the exit."""
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    roots: list[ast.AST] = [funcs["main"]] if "main" in funcs else []
    roots += [n for n in tree.body if isinstance(n, ast.If)
              and "__name__" in ast.unparse(n.test) and "__main__" in ast.unparse(n.test)]
    seen = {id(r) for r in roots}
    i = 0
    while i < len(roots):
        for n in ast.walk(roots[i]):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                fn = funcs.get(n.func.id)
                if fn is not None and id(fn) not in seen:
                    seen.add(id(fn))
                    roots.append(fn)
        i += 1
    return roots


def unreasoned(baseline: pathlib.Path) -> list[str]:
    """Baseline keys with no `# why: <words>` line directly above them."""
    if not baseline.exists():
        return []
    out: list[str] = []
    prev = ""
    for raw in baseline.read_text(encoding="utf-8").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if not ln.startswith("#") and not _WHY_RE.match(prev):
            out.append(ln)
        prev = ln
    return out


NL = chr(10)
_MAIN = NL + "def main():" + NL + "    return "
_DUNDER = NL + "if __name__ == '__main__':" + NL + "    "
_CASES = {
    "from ci_kit import site_lint as _s" + _MAIN + "_s.run([], gate='g')": True,
    "from ci_kit import site_lint" + _DUNDER + "site_lint.run([])": True,
    "from ci_kit.site_lint import run" + _MAIN + "run([])": True,
    "import ci_kit.site_lint" + _DUNDER + "ci_kit.site_lint.run([])": True,
    "from ci_kit import site_lint as _s" + _MAIN + "_s.check([], gate='g')": True,
    "from ci_kit.site_lint import check" + _DUNDER + "check([])": True,
    "from ci_kit import site_lint" + _MAIN + "site_lint.count_sites()": False,
    "from ci_kit import site_lint" + NL + "site_lint.run([])": False,
    "from ci_kit import site_lint" + NL + "def _unused():" + NL + "    site_lint.run([])": False,
    "from ci_kit import site_lint" + NL + "def _go():" + NL + "    site_lint.run([])" + _MAIN + "_go()": True,
    "from ci_kit import site_lint" + NL + "x = 1": False,
    "'''calls site_lint.run'''" + NL + "# site_lint.run(argv)": False,
    "from other_kit import site_lint" + NL + "site_lint.run([])": False,
    "import argparse" + NL + "argparse.ArgumentParser().parse_args()": False,
    "from ci_kit import http_clients as _k" + _MAIN + "_k.main([])": True,
    "from ci_kit.http_clients import main" + _DUNDER + "main([])": True,
    "from ci_kit import http_clients as _k" + _MAIN + "_k.findings_in('', '')": False,
    "from ci_kit import discover as _d" + _MAIN + "_d.main()": False,
}


def selftest() -> list[str]:
    """Both directions on sources built here: each binding shape counts, a mention does not, and a
    delegation to a kit module that is not installed raises (exit 2, never hand-rolled)."""
    fails = [f"{'missed' if want else 'false positive on'}: {src.splitlines()[0]!r}"
             for src, want in _CASES.items() if on_scaffold(ast.parse(src)) != want]
    try:
        on_scaffold(ast.parse("from ci_kit.sql import no_such_gate as _k" + _MAIN + "_k.main([])"))
        fails.append("delegation to a missing kit module did not raise (exit 2)")
    except LookupError:
        pass
    return fails


def main(argv: Sequence[str] | None = None) -> int:
    ap = site_lint.args_parser("ci-scaffold-coverage", __doc__)
    ap.add_argument("--gates", default=None, metavar="GLOB")
    ap.add_argument("--baseline", type=pathlib.Path, default=pathlib.Path("ci/scaffold_coverage_baseline.txt"))
    ap.add_argument("--exclude", action="append", default=[], metavar="STEM")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        return site_lint.selftest_exit(GATE, selftest)
    if not a.gates:
        print(f"{GATE}: could not look: --gates GLOB is required (e.g. 'scripts/lint_*.py')")
        return 2
    root = site_lint.gate_root(a.root)
    baseline = site_lint.under(root, a.baseline)
    scan_dir = posixpath.dirname(a.gates) or "."
    excluded = frozenset(a.exclude)
    ratchet = RatchetSet(baseline)
    tally = {"scanned": 0, "on": 0, "via": 0}

    def scan() -> set[str]:
        hand: set[str] = set()
        for rel in discover.tracked([scan_dir], root=root):
            stem = posixpath.splitext(posixpath.basename(rel))[0]
            if not fnmatch.fnmatchcase(rel, a.gates) or stem in excluded:
                continue
            tally["scanned"] += 1
            try:
                kind = scaffold_kind(astread.parse_file(root / rel, gate=GATE, origin=rel))
            except LookupError as e:
                print(f"{GATE}: could not look: {rel}: {e}")
                raise SystemExit(2) from e
            if kind:
                tally["on"] += 1
                tally["via"] += kind == "delegated"
            else:
                hand.add(stem)
        return hand

    def hard(current: set[str]) -> list[str]:
        lines = [f"{k}: baselined with no `# why: <reason>` line above it" for k in unreasoned(baseline)]
        lines += [f"{k}: no longer hand-rolled -- delete it (and its why line) from {baseline.name}: "
                  "the count only falls" for k in sorted(ratchet.load() - current)]
        return lines

    def ok(current: set[str], _slack: list[str]) -> str:
        return (f"{GATE}: OK - {tally['on']} of {tally['scanned']} gate(s) on ci_kit.site_lint.run/check "
                f"({tally['via']} through a kit CLI), {len(current)} hand-rolled (each baselined with a "
                f"reason), {len(excluded)} excluded")

    return site_lint.run(
        [], gate=GATE, scan=scan, scanned=lambda: tally["scanned"], scan_dirs=[scan_dir],
        ratchet=ratchet, selftest=selftest, floor=1, write_flags=(), gained="hand-rolled gate(s)",
        hard=hard, slack_ok="hard() names each gone key with how to delete it",
        ok=ok, header=lambda n: f"{GATE}: {n} new gate(s) hand-roll their CLI:",
        advice=("Build it on `ci_kit.site_lint.run` (a ratchet) or `site_lint.check` (pass/fail), and",
                "read source through `ci_kit.astread`. A gate that genuinely can use neither goes in",
                f"{baseline.name} under a `# why:` line."))


if __name__ == "__main__":
    sys.exit(main())
