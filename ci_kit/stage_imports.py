"""ci-stage-imports: every import a stage's containers can REACH resolves in that stage's install.

MOVED FROM a consumer (v1.73.0). A dependency diet moved packages out of an image's default
install (into a dependency group only one image stage syncs). The failure that can cause is
SILENT at boot: a function-scope import of a moved package, in code another stage runs, raises
ImportError only when that lane, job or route fires. This gate walks every import (function scope
included; `ci_kit.import_closure`) from the entrypoints each stage executes and refuses one the
stage does not provide.

TWO MODES, ONE WALK.
  lock (default; CI, every PR; the `lock` extra): a reached import's providing dist (read from
      the RUNNING venv's metadata, which in CI holds every group) must be in the stage's closure
      computed from uv.lock + the Dockerfile's `uv sync` flags (`ci_kit.lock_closure`, the reader
      `ci-dep-closure` shares). Catches a PR that adds a lazy import of a group-only package with
      no image build. Files come from `git ls-files`.
  --installed --stage S (a RUN in each final image stage): `importlib.util.find_spec` in the built
      venv itself. STDLIB ONLY, so it runs from a bare `--no-dev` venv with the kit on PYTHONPATH.
      Files come from the filesystem (an image has no `.git`).

Inputs (an `@args` file is the normal spelling; `#` lines are comments):
  --first-party PKG       a top-level package the walk follows (repeatable, at least one)
  --script-dir DIR        a first-party dir whose modules import siblings by bare name
  --entry STAGE=MODULE    a module a stage's container runs (repeatable; defines the stages)
  --entry-points          every stage also roots at `[project.entry-points]` modules
  --dynamic GLOB          files a registry imports by a name no AST can follow (every stage)
  --acknowledged FILE     reachable imports a stage lacks ON PURPOSE, one per line:
                            `STAGE|* MODULE PACKAGE  # reason` -- the reason is required.
                          SHRINK-ONLY in lock mode: an entry that matches no finding fails.
  --python / --arch / --glibc / --dockerfile / --lock / --pyproject   lock mode's image target

Exit 0 clean, 1 findings, 2 could not look (no --first-party / --entry, a missing entrypoint
module, an unreadable input, an acknowledgement with no reason, an unknown --stage).
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from ci_kit.import_closure import Walker, entry_point_modules, module_of, py_files

__all__ = ["Ack", "Config", "findings", "main", "selftest", "stale"]

GATE = "stage-imports"
NL = chr(10)
Provided = Callable[[str], "str | None"]
AckKey = tuple[str, str, str]


class _ArgsParser(argparse.ArgumentParser):
    def convert_arg_line_to_args(self, arg_line: str) -> list[str]:
        s = arg_line.strip()
        return [] if not s or s.startswith("#") else [s]


def _die(msg: str) -> SystemExit:
    print(f"{GATE}: could not look -- {msg}", file=sys.stderr)
    return SystemExit(2)


class Ack:
    """`(stage | '*', module, package) -> reason`, read from the acknowledged file."""

    def __init__(self, rows: dict[AckKey, str]) -> None:
        self.rows = rows

    @classmethod
    def parse(cls, text: str, origin: str) -> Ack:
        rows: dict[AckKey, str] = {}
        for n, raw in enumerate(text.splitlines(), 1):
            body, _, why = raw.partition("#")
            if not body.strip():
                continue
            parts = body.split()
            if len(parts) != 3 or len(why.strip()) < 8:
                raise _die(f"{origin}:{n}: expected `STAGE|* MODULE PACKAGE  # reason` with a reason "
                           f"of 8+ characters -- an acknowledgement nobody can disagree with is a hole")
            rows[(parts[0], parts[1], parts[2])] = why.strip()
        return cls(rows)

    @classmethod
    def read(cls, path: Path | None) -> Ack:
        if path is None:
            return cls({})
        try:
            return cls.parse(path.read_text(encoding="utf-8"), str(path))
        except OSError as exc:
            raise _die(f"cannot read --acknowledged {path}: {exc}") from exc

    def match(self, stage: str, mod: str, pkg: str) -> AckKey | None:
        for k in ((stage, mod, pkg), ("*", mod, pkg)):
            if k in self.rows:
                return k
        return None


class Config:
    def __init__(self, root: Path, first_party: Sequence[str], entries: Sequence[str], *,
                 script_dirs: Sequence[str] = (), entry_points: bool = False,
                 dynamic: Sequence[str] = (), ack: Ack | None = None) -> None:
        if not first_party:
            raise _die("no --first-party package: the walk would follow nothing")
        if not entries:
            raise _die("no --entry STAGE=MODULE: a gate over no stage has verified nothing")
        self.root = root
        self.walker = Walker(root, first_party, script_dirs, gate=GATE)
        self.entries: dict[str, list[str]] = {}
        for e in entries:
            stage, sep, mod = e.partition("=")
            if not (sep and stage.strip() and mod.strip()):
                raise _die(f"--entry {e!r}: expected STAGE=MODULE")
            self.entries.setdefault(stage.strip(), []).append(mod.strip())
        self.entry_points = entry_points
        self.dynamic = list(dynamic)
        self.ack = ack or Ack({})

    def roots(self, stage: str, files: Sequence[str]) -> list[str]:
        dyn = [module_of(f) for g in self.dynamic for f in files
               if fnmatch.fnmatch(f, g) and not f.endswith("__init__.py")]
        eps = entry_point_modules(self.root) if self.entry_points else []
        return [*self.entries[stage], *eps, *dyn]


def _key(name: str, is_namespace: Callable[[str], bool]) -> str:
    """The name that decides who provides an import: the top level, or two parts in a namespace."""
    parts = name.split(".")
    return ".".join(parts[:2]) if len(parts) > 1 and is_namespace(parts[0]) else parts[0]


def findings(cfg: Config, stage: str, provided: Provided, is_namespace: Callable[[str], bool],
             files: Sequence[str]) -> tuple[list[str], set[AckKey]]:
    """(findings, acknowledgements used). `provided(key)`: None when the stage provides it."""
    clo = cfg.walker.walk(cfg.roots(stage, files), files)
    if clo.missing_roots:
        raise _die(f"entrypoint module(s) {clo.missing_roots} not found under {cfg.root}")
    out: list[str] = []
    used: set[AckKey] = set()
    bykey: dict[str, list[tuple[str, int]]] = {}
    for name, sites in clo.external.items():
        bykey.setdefault(_key(name, is_namespace), []).extend(sites)
    for key in sorted(bykey):
        why = provided(key)
        if why is None:
            continue
        for mod, line in sorted(set(bykey[key])):
            hit = cfg.ack.match(stage, mod, key.split(".")[0])
            if hit:
                used.add(hit)
                continue
            out.append(f"[{stage}] {mod}:{line} imports {key!r}: {why}{NL}      reached by "
                       + " -> ".join(clo.chain(mod)))
    return out, used


def stale(cfg: Config, stages: Sequence[str], used: set[AckKey]) -> list[str]:
    """Acknowledgements for the judged stages (and `*` ones, when every stage was judged) that
    matched nothing: the list is shrink-only. A row whose module this tree lacks is not judged."""
    every = set(stages) == set(cfg.entries)
    return [f"STALE acknowledgement {k}: no longer a finding -- delete it" for k in cfg.ack.rows
            if (k[0] in stages or (k[0] == "*" and every)) and k not in used
            and cfg.walker.module_file(k[1]) is not None]


# ---- --installed: the built venv itself (stdlib only) -------------------------------------------

def _ns_installed(top: str) -> bool:
    spec = importlib.util.find_spec(top)
    return spec is not None and spec.origin in (None, "namespace") and bool(spec.submodule_search_locations)


def _provided_installed(key: str) -> str | None:
    try:
        return None if importlib.util.find_spec(key) is not None else "find_spec is None in this venv"
    except (ImportError, ValueError) as exc:
        return f"find_spec raised {exc!r}"


def installed_findings(cfg: Config, stage: str) -> list[str]:
    """Inside the image. No stale check: a venv that HOLDS an acknowledged package is not the image."""
    files = py_files(cfg.root, cfg.walker.first_party)
    return findings(cfg, stage, _provided_installed, _ns_installed, files)[0]


# ---- lock mode: providing dist (running venv metadata) in the stage's uv.lock closure -----------

def _providers() -> dict[str, set[str]]:
    """{top-level or ns.second: canonical dist names}, from every installed dist's file list."""
    from importlib.metadata import distributions

    from packaging.utils import canonicalize_name
    out: dict[str, set[str]] = {}
    for d in distributions():
        name = canonicalize_name(d.metadata["Name"] or "")
        for f in d.files or ():
            parts = f.parts
            if not parts or parts[0].endswith((".dist-info", ".data")) or parts[0] == "..":
                continue
            mods = [p.removesuffix(".py") for p in parts[:2] if not p.endswith((".pyi", ".pth"))]
            if mods and (len(parts) > 1 or parts[0].endswith((".py", ".pyd", ".so"))):
                top = mods[0].split(".")[0]
                out.setdefault(top, set()).add(name)
                if len(parts) > 2 or (len(parts) == 2 and parts[1].endswith(".py")):
                    out.setdefault(f"{top}.{mods[1].split('.')[0]}", set()).add(name)
    return out


def _tracked(root: Path, dirs: Sequence[str]) -> list[str]:
    r = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", *dirs],
                       capture_output=True, check=False, timeout=120)
    if r.returncode != 0:
        raise _die(f"git ls-files failed under {root}: a gate that cannot list its files must not pass")
    return sorted(p for p in r.stdout.decode("utf-8", "replace").split("\0") if p.endswith(".py"))


def lock_findings(cfg: Config, a: argparse.Namespace, names: Sequence[str]) -> list[str]:
    from ci_kit import lock_closure as lc
    try:
        major, minor = (int(x) for x in a.glibc.split("."))
        target = lc.Target(a.python, a.arch, (major, minor))
        inputs = lc.BuildInputs.read(cfg.root, lock=a.lock, pyproject=a.pyproject, dockerfile=a.dockerfile)
        stages = lc.stages(inputs, list(names), target)
    except (lc.CouldNotLook, ValueError) as exc:
        raise _die(str(exc)) from exc
    provs = _providers()
    files = _tracked(cfg.root, list(cfg.walker.first_party))
    out: list[str] = []
    used: set[AckKey] = set()
    for s in names:
        dists, groups = set(stages[s].dists), stages[s].groups

        def provided(key: str, s: str = s, dists: set[str] = dists, groups: list[str] = groups) -> str | None:
            who = provs.get(key)  # a namespace's second part is the provider, never "anyone in ns/*"
            if not who:
                return "provided by NO installed dist (not even this venv's)"
            if who & dists:
                return None
            return (f"provided by {sorted(who)}, which stage {s!r} does not install "
                    f"(it syncs groups {groups}; Dockerfile `uv sync` flags)")
        got, u = findings(cfg, s, provided, lambda t: len(provs.get(t, ())) > 1, files)
        out += got
        used |= u
    return out + stale(cfg, names, used)


# ---- selftest -----------------------------------------------------------------------------------

_FIXTURE = {
    "app/__init__.py": "",
    "app/main.py": "import yaml" + NL + "from app import lazy" + NL + "import app.dyn" + NL
                   + "X = 'app.registry_target:Cls'" + NL,
    "app/registry_target.py": "def f():" + NL + "    import regpkg" + NL,
    "app/dyn/__init__.py": "import importlib" + NL + "for m in ('a',):" + NL
                           + "    importlib.import_module(m)" + NL,
    "app/dyn/a.py": "def f():" + NL + "    import dynpkg" + NL,
    "app/lazy.py": NL.join([
        "from typing import TYPE_CHECKING", "if TYPE_CHECKING:", "    import typed_only",
        "def f():", "    import groupy.sub", "    try:", "        import optional_pkg",
        "    except ImportError:", "        pass", "    try:", "        import hardreq",
        "    except ImportError as e:", "        raise RuntimeError('install it') from e",
        "if __name__ == '__main__':", "    import main_only", ""]),
    "app/unreached.py": "def g():" + NL + "    import never_reached" + NL,
    "bin/__init__.py": "",
    "bin/tool.py": "import helper" + NL,
    "bin/helper.py": "def h():" + NL + "    import scriptpkg" + NL,
    "pyproject.toml": "[project]" + NL + "name = 'x'" + NL,
}
_EVERY = {"yaml", "groupy", "dynpkg", "hardreq", "regpkg", "scriptpkg"}


def selftest() -> list[str]:
    """A fixture tree: each reach rule fires when its package is absent, the not-a-requirement
    rules do not count, an acknowledgement covers and goes stale, a missing root is exit 2."""
    fails: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for rel, text in _FIXTURE.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        files = py_files(root, ("app", "bin"))

        def run(have: set[str], ack: Ack | None = None, entries: Sequence[str] = ("svc=app.main", "cli=bin.tool")):
            cfg = Config(root, ["app", "bin"], entries, script_dirs=["bin"], ack=ack)
            out, used = [], set()
            for s in cfg.entries:
                got, u = findings(cfg, s, lambda k: None if k.split(".")[0] in have else "absent",
                                  lambda t: False, files)
                out, used = out + got, used | u
            return out + stale(cfg, list(cfg.entries), used)
        for missing, why in (("groupy", "a function-scope import"), ("hardreq", "an ImportError handler that re-raises"),
                             ("dynpkg", "a module loaded by a COMPUTED import_module name"),
                             ("regpkg", "a module named as data ('pkg.mod:Cls')"),
                             ("scriptpkg", "a script's bare-name import of a sibling")):
            got = run(_EVERY - {missing})
            if not (len(got) == 1 and missing in got[0] and " -> " in got[0]):
                fails.append(f"ACCEPTS TOO MUCH: {why} was not the one finding: {got}")
        if run(_EVERY):
            fails.append("ACCEPTS TOO LITTLE: TYPE_CHECKING / guarded / __main__ / unreached imports counted")
        ack = Ack({("svc", "app.lazy", "groupy"): "selftest reason"})
        if run(_EVERY - {"groupy"}, ack):
            fails.append("an acknowledged finding still failed")
        if not any("STALE" in f for f in run(_EVERY, ack)):
            fails.append("a stale acknowledgement was not reported (the list must shrink)")
        if run(_EVERY - {"groupy"}, Ack({("*", "app.lazy", "groupy"): "selftest reason"})):
            fails.append("a `*` acknowledgement did not cover its stage")
        try:
            import contextlib
            import io
            with contextlib.redirect_stderr(io.StringIO()):
                run(set(), entries=("svc=app.gone",))
            fails.append("a missing entrypoint module returned a verdict instead of exit 2")
        except SystemExit as e:
            if e.code != 2:
                fails.append(f"a missing entrypoint exited {e.code}, not 2")
    if _provided_installed("surely_not_a_real_pkg_stage_imports") is None:
        fails.append("--installed: find_spec resolved a package that does not exist")
    if _provided_installed("json") is not None:
        fails.append("--installed: find_spec missed the stdlib json")
    return fails


# ---- CLI ----------------------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    ap = _ArgsParser(prog="ci-stage-imports", fromfile_prefix_chars="@",
                     description=(__doc__ or "").split(NL, 1)[0])
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--first-party", action="append", default=[])
    ap.add_argument("--script-dir", action="append", default=[])
    ap.add_argument("--entry", action="append", default=[], metavar="STAGE=MODULE")
    ap.add_argument("--entry-points", action="store_true")
    ap.add_argument("--dynamic", action="append", default=[], metavar="GLOB")
    ap.add_argument("--acknowledged", type=Path, default=None)
    ap.add_argument("--stage", default=None)
    ap.add_argument("--installed", action="store_true")
    ap.add_argument("--python", default="")
    ap.add_argument("--arch", default="x86_64")
    ap.add_argument("--glibc", default="2.41")
    ap.add_argument("--dockerfile", default="Dockerfile")
    ap.add_argument("--lock", default="uv.lock")
    ap.add_argument("--pyproject", default="pyproject.toml")
    ap.add_argument("--selftest", action="store_true")
    return ap


def _root(arg: Path | None) -> Path:
    if arg or os.environ.get("CI_KIT_ROOT"):
        return Path(arg or os.environ["CI_KIT_ROOT"]).resolve()
    try:  # a built image has no `.git` and often no git binary: both mean the cwd, as documented
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
    except OSError:
        return Path.cwd().resolve()
    return Path(r.stdout.strip()).resolve() if r.returncode == 0 else Path.cwd().resolve()


def main(argv: Sequence[str] | None = None) -> int:
    a = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        fails = selftest()
        for f in fails:
            print(f"  SELFTEST FAIL: {f}")
        print(f"{GATE}: selftest {'FAILED' if fails else 'OK'}")
        return 2 if fails else 0
    try:
        root = _root(a.root)
        cfg = Config(root, a.first_party, a.entry, script_dirs=a.script_dir, entry_points=a.entry_points,
                     dynamic=a.dynamic, ack=Ack.read(a.acknowledged and (root / a.acknowledged)))
        if a.stage is not None and a.stage not in cfg.entries:
            raise _die(f"unknown --stage {a.stage!r} (the --entry lines define {sorted(cfg.entries)})")
        names = [a.stage] if a.stage else list(cfg.entries)
        if a.installed:
            if a.stage is None:
                raise _die("--installed needs --stage: an image holds one stage's venv")
            got = installed_findings(cfg, a.stage)
            mode = f"--installed [{a.stage}]"
        else:
            if not a.python:
                raise _die("lock mode needs --python (the image's MAJOR.MINOR)")
            got = lock_findings(cfg, a, names)
            mode = f"stages {names}"
    except SystemExit as e:
        return int(e.code or 0) if isinstance(e.code, int) else 2
    except (OSError, ValueError) as exc:     # an unreadable input (a module's parse exits 2 in the walk)
        print(f"{GATE}: could not look -- {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    for f in got:
        print("  " + f)
    print(f"{GATE} {mode}: " + (f"{len(got)} finding(s)" if got else
          "OK (every import reachable from their entrypoints is provided)"))
    return 1 if got else 0


if __name__ == "__main__":
    sys.exit(main())
