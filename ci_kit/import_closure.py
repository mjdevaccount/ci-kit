"""Which third-party imports a set of entrypoints can REACH, function scope included. STDLIB ONLY.

MOVED FROM a consumer (v1.73.0), the reader behind `ci-stage-imports`. Moving a package out of an
image's default install turns an import that used to work into an ImportError in whichever
container runs that code. A module-scope import fails at boot, where any smoke test sees it; a
FUNCTION-SCOPE import (a lazy lane, a rarely run job, one HTTP route) fails only when it runs. So
this walks the AST, not the import system: every `import` / `from ... import` /
`importlib.import_module("<literal>")` anywhere in a module, from the entrypoints, through every
first-party module they reach.

NOT counted as a requirement, each named so a reader can disagree:
  - an import under `if TYPE_CHECKING:` (never executed);
  - an import inside a `try:` whose handler catches ImportError / ModuleNotFoundError and does not
    re-raise (the module already says the package is optional). Counted as `guarded`, never silent;
  - an `if __name__ == "__main__":` body of a module that is not itself a root.
A module imported by a COMPUTED name (`import_module(var)`) cannot be named, so the walk widens:
every module of the importing module's package is reached. A string constant that names a
first-party module (`"pkg.adapters.x:Cls"`, `"pkg.jobs.y"`) is an edge too: a registry imports it
later. Entry points declared in packaging metadata are invisible to an AST; a caller adds them as
roots (`entry_point_modules`).

`script_dirs`: a directory whose modules import each other by BARE name, because a script puts
its own directory on sys.path when it runs. Stdlib only on purpose: the `--installed` mode of
`ci-stage-imports` runs inside a built image's venv, which holds no dev tooling.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ci_kit import astread

__all__ = ["Closure", "Walker", "entry_point_modules", "module_of", "py_files"]

_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError"}


@dataclass
class Closure:
    modules: set[str] = field(default_factory=set)
    #: third-party dotted import -> [(first-party module, line)] that reaches it
    external: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    guarded: int = 0
    missing_roots: list[str] = field(default_factory=list)
    #: modules that import by a COMPUTED name (their whole package was walked in their place)
    dynamic: list[str] = field(default_factory=list)
    #: first-party module -> the module whose import first reached it (roots map to "")
    parent: dict[str, str] = field(default_factory=dict)

    def chain(self, mod: str) -> list[str]:
        """root -> ... -> mod, the import path a finding is reached by."""
        out = [mod]
        while self.parent.get(out[-1]):
            out.append(self.parent[out[-1]])
        return out[::-1]


def module_of(rel: str) -> str:
    """`pkg/a/b.py` -> `pkg.a.b`; `pkg/a/__init__.py` -> `pkg.a`."""
    parts = rel.removesuffix(".py").split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def py_files(root: Path, dirs: Iterable[str]) -> list[str]:
    """Every `.py` under `dirs` (root-relative, posix), from the FILESYSTEM. For a built image,
    which holds the copied source and no `.git`; in CI pass `git ls-files` instead (a walk sees
    untracked files)."""
    out: list[str] = []
    for d in dirs:
        base = root / d
        if base.is_dir():
            out += (p.relative_to(root).as_posix() for p in base.rglob("*.py"))
    return sorted(out)


def entry_point_modules(root: Path, pyproject: str = "pyproject.toml") -> list[str]:
    """Modules named by `[project.entry-points]`: loaded by name at runtime, invisible to an AST."""
    doc = tomllib.loads((root / pyproject).read_text(encoding="utf-8"))
    eps = doc.get("project", {}).get("entry-points", {})
    return sorted({v.split(":")[0].strip() for grp in eps.values() for v in grp.values()})


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    """An ImportError handler that does NOT re-raise: `except ImportError: raise X from e` keeps
    the import a hard requirement."""
    t = handler.type
    names = t.elts if isinstance(t, ast.Tuple) else [t] if t is not None else []
    reraises = any(isinstance(n, ast.Raise) for b in handler.body for n in ast.walk(b))
    return not reraises and any(isinstance(n, ast.Name) and n.id in _IMPORT_ERRORS for n in names)


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _is_main_guard(test: ast.expr) -> bool:
    return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
            and test.left.id == "__name__" and len(test.comparators) == 1
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value == "__main__")


class _Collector(ast.NodeVisitor):
    def __init__(self, module: str, is_pkg: bool, is_main: bool, modref: re.Pattern[str]) -> None:
        self.module, self.is_pkg, self.is_main, self.modref = module, is_pkg, is_main, modref
        self.found: list[tuple[str, int]] = []
        self.guarded = 0
        self.dynamic = False
        self._guard_depth = 0

    def _base(self, level: int) -> str:
        parts = self.module.split(".")
        if not self.is_pkg:
            parts = parts[:-1]
        return ".".join(parts[: len(parts) - (level - 1)] if level > 1 else parts)

    def _add(self, name: str, line: int) -> None:
        if self._guard_depth:
            self.guarded += 1
        else:
            self.found.append((name, line))

    def visit_If(self, node: ast.If) -> None:
        if _is_type_checking(node.test) or (_is_main_guard(node.test) and not self.is_main):
            for n in node.orelse:
                self.visit(n)
            return
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> None:
        guard = any(_catches_import_error(h) for h in node.handlers)
        self._guard_depth += guard
        for n in node.body:
            self.visit(n)
        self._guard_depth -= guard
        for n in [*node.handlers, *node.orelse, *node.finalbody]:
            self.visit(n)

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self._add(a.name, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        if node.level:
            base = self._base(node.level)
            mod = f"{base}.{mod}" if mod and base else (mod or base)
        if not mod:
            return
        self._add(mod, node.lineno)
        for a in node.names:  # `from pkg import sub` may name a submodule; the walker resolves it
            if a.name != "*":
                self._add(f"{mod}.{a.name}", node.lineno)

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        fname = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        if fname == "import_module" and node.args:
            a = node.args[0]
            if isinstance(a, ast.Constant) and isinstance(a.value, str) and not a.value.startswith("."):
                self._add(a.value, node.lineno)
            else:
                self.dynamic = True
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and self.modref.match(node.value):
            self._add(node.value.partition(":")[0], node.lineno)


class Walker:
    """The import walk over one checkout. `first_party`: top-level package names the walk follows;
    `script_dirs`: directories (also first-party) whose modules import siblings by bare name."""

    def __init__(self, root: Path, first_party: Sequence[str], script_dirs: Sequence[str] = (),
                 *, gate: str = "import-closure") -> None:
        if not first_party:
            raise ValueError("no first-party package: the walk would follow nothing")
        self.root = root
        self.first_party = tuple(first_party)
        self.script_dirs = tuple(script_dirs)
        self.gate = gate
        alt = "|".join(re.escape(p) for p in self.first_party)
        self.modref = re.compile(rf"^(?:{alt})(?:\.\w+)+(?::\w+)?$")

    def module_file(self, name: str) -> Path | None:
        base = self.root.joinpath(*name.split("."))
        for cand in (base.with_suffix(".py"), base / "__init__.py"):
            if cand.is_file():
                return cand
        return None

    def _first_party(self, name: str, importer: str) -> str | None:
        if name.split(".")[0] in self.first_party:
            return name if self.module_file(name) else None
        for d in self.script_dirs:
            if importer.startswith(f"{d}.") and self.module_file(f"{d}.{name}"):
                return f"{d}.{name}"
        return None

    def walk(self, roots: Sequence[str], files: Sequence[str] | None = None) -> Closure:
        """`files`: root-relative `.py` paths a computed import may load (CI: `git ls-files`);
        None reads the filesystem under each first-party package."""
        files = list(py_files(self.root, self.first_party) if files is None else files)
        out = Closure()
        todo: list[tuple[str, str]] = []
        for r in roots:
            if self.module_file(r) is None:
                out.missing_roots.append(r)
            else:
                todo.append((r, ""))
        while todo:
            mod, via = todo.pop(0)
            if mod in out.modules:
                continue
            out.modules.add(mod)
            out.parent[mod] = via
            parts = mod.split(".")
            todo.extend((".".join(parts[:i]), via) for i in range(1, len(parts)))  # parents' __init__
            path = self.module_file(mod)
            if path is None:
                continue
            # an unreadable / unparseable reached module exits 2 naming it: not looked at is not clean
            tree = astread.parse_file(path, gate=self.gate, origin=path.relative_to(self.root).as_posix())
            col = _Collector(mod, path.name == "__init__.py", is_main=mod in roots, modref=self.modref)
            col.visit(tree)
            out.guarded += col.guarded
            if col.dynamic:
                pkg = mod if path.name == "__init__.py" else mod.rpartition(".")[0]
                prefix = pkg.replace(".", "/") + "/"
                out.dynamic.append(mod)
                todo.extend((module_of(f), mod) for f in files if f.startswith(prefix))
            for name, line in col.found:
                fp = self._first_party(name, mod)
                if fp:
                    todo.append((fp, mod))
                elif name.split(".")[0] in self.first_party or _is_stdlib(name):
                    continue  # `from pkg.x import some_function`: an attribute, not a module
                else:
                    out.external.setdefault(name, []).append((mod, line))
        return out


def _is_stdlib(name: str) -> bool:
    return name.split(".")[0] in sys.stdlib_module_names or name.startswith("__future__")
