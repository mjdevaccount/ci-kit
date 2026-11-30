"""What each image stage INSTALLS, read from uv.lock and the Dockerfile's `uv sync` flags (v1.67.0).

MOVED FROM a consumer (`scripts/_lock_closure.py`), where it fed two gates that must agree on what
a stage installs: a per-stage dependency-closure budget (`ci-dep-closure`, this kit) and an
import-reachability check (the consumer's). Both read it from the two files the image build itself
reads -- never a hand list. Library; needs `packaging` (the `lock` extra).

  - A stage's GROUPS are the flags of the last `uv sync` in that stage (or the stage it is FROM):
    `uv sync` is exact, so the last one decides the venv. `--no-dev`, `--group X`, `--no-group X`
    and `--all-groups` are understood; any other group/extra flag is a could-not-look.
  - The CLOSURE walks uv.lock from the project's `dependencies` plus those groups, following
    extras, keeping a dependency only if its marker holds on the TARGET (a CPython version on
    manylinux for one arch and glibc ceiling; `Target`).
  - A dist's SIZE is the wheel uv.lock records for the target (best tag first); with no matching
    wheel, its sdist (listed in `sdist`); a git/path source has no size in the lock and is listed
    in `unsized`, by name -- never counted as zero bytes.

Checked before writing: `uv tree` (no sizes, no per-stage flags), `uv export` (the closure, but no
sizes and unevaluated markers), pipdeptree (an installed env, not the lock), deptry (imports vs
declarations, no sizes). None sums a stage; uv.lock records every wheel's size, and `packaging`
evaluates the markers and wheel tags.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from packaging.markers import Marker
from packaging.tags import Tag, compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename


class CouldNotLook(Exception):
    """The input cannot be read the way the gate needs: exit 2, never a verdict."""


@dataclass(frozen=True)
class Target:
    """The interpreter and platform the image runs: CPython `python` ("3.14") on manylinux `arch`,
    glibc up to `glibc` (a python:X.Y-slim base on Debian trixie is glibc 2.41)."""
    python: str
    arch: str = "x86_64"
    glibc: tuple[int, int] = (2, 41)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"3\.\d+", self.python):
            raise CouldNotLook(f"--python {self.python!r}: expected MAJOR.MINOR, e.g. 3.14")
        if not re.fullmatch(r"[a-z0-9_]+", self.arch):
            raise CouldNotLook(f"--arch {self.arch!r}: expected a platform machine, e.g. x86_64")

    def env(self) -> dict[str, str]:
        full = f"{self.python}.0"
        return {"implementation_name": "cpython", "implementation_version": full, "os_name": "posix",
                "platform_machine": self.arch, "platform_python_implementation": "CPython",
                "platform_release": "", "platform_system": "Linux", "platform_version": "",
                "python_full_version": full, "python_version": self.python, "sys_platform": "linux",
                "extra": ""}

    def ranks(self) -> dict[Tag, int]:
        """Every wheel tag the target installs, best first (lower rank wins)."""
        major, minor = (int(x) for x in self.python.split("."))
        g_major, g_minor = self.glibc
        plats = ([f"manylinux_{g_major}_{m}_{self.arch}" for m in range(g_minor, 4, -1)]
                 + [f"manylinux2014_{self.arch}", f"manylinux2010_{self.arch}",
                    f"manylinux1_{self.arch}", f"linux_{self.arch}"])
        abi = f"cp{major}{minor}"
        tags = [*cpython_tags((major, minor), abis=[abi], platforms=plats),
                *compatible_tags((major, minor), interpreter=abi, platforms=plats)]
        return {t: i for i, t in enumerate(tags)}


@dataclass
class Stage:
    name: str
    groups: list[str]
    dists: dict[str, int] = field(default_factory=dict)   # canonical name -> bytes (0 if unsized)
    sdist: list[str] = field(default_factory=list)
    unsized: list[str] = field(default_factory=list)

    @property
    def wheel_bytes(self) -> int:
        return sum(self.dists.values())


def _joined_lines(text: str) -> list[str]:
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith(chr(92)):
            buf += line[:-1] + " "
            continue
        out.append(buf + line)
        buf = ""
    return out


def stage_groups(dockerfile: str, all_groups: list[str], default_groups: list[str]) -> dict[str, list[str]]:
    """{stage: the dependency groups its final venv holds}, from the `uv sync` flags."""
    parent: dict[str, str] = {}
    flags: dict[str, list[str]] = {}
    cur = ""
    for line in _joined_lines(dockerfile):
        m = re.match(r"(?i)FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", line)
        if m:
            cur = m.group(2) or m.group(1)
            parent[cur] = m.group(1)
            continue
        if cur and line.upper().startswith("RUN"):
            for m in re.finditer(r"\buv\s+sync((?:\s+-{0,2}[\w=.-]+)*)", line):
                flags[cur] = m.group(1).split()  # flags only: the regex stops at `&&`, `;`, a quote
    out: dict[str, list[str]] = {}
    for st in parent:
        s = st
        while s in parent and s not in flags:
            s = parent[s]
        if s not in flags:
            continue
        groups, toks = list(default_groups), []
        for t in flags[s]:  # `--group=X` and `--group X` are one flag
            toks += t.split("=", 1) if t.startswith("--") and "=" in t else [t]
        it = iter(toks)
        for t in it:
            if t == "--no-dev":
                groups = [g for g in groups if g != "dev"]
            elif t == "--all-groups":
                groups = list(all_groups)
            elif t in ("--group", "--no-group"):
                g = next(it, "")
                groups = [*groups, g] if t == "--group" else [x for x in groups if x != g]
            elif t in ("--only-group", "--only-dev", "--dev", "--extra", "--all-extras",
                       "--no-default-groups", "--inexact"):
                raise CouldNotLook(f"Dockerfile stage {s!r}: `uv sync {t}` is not understood here")
        out[st] = sorted(dict.fromkeys(groups))
    return out


def _size(pkg: dict, ranks: dict[Tag, int]) -> tuple[int, str]:
    best: tuple[int, int] | None = None
    for w in pkg.get("wheels", []):
        # unquoted: a local-version wheel is URL-encoded in the lock (torch-2.15.0%2Bcpu-...)
        _, _, _, tags = parse_wheel_filename(unquote(w["url"].rsplit("/", 1)[-1]))
        rank = min((ranks[t] for t in tags if t in ranks), default=None)
        if rank is not None and (best is None or rank < best[0]):
            best = (rank, int(w.get("size", 0)))
    if best:
        return best[1], "wheel"
    if "sdist" in pkg and pkg["sdist"].get("size"):
        return int(pkg["sdist"]["size"]), "sdist"
    return 0, "unsized"


def closure(lock: dict, root_name: str, groups: list[str], target: Target) -> Stage:
    """The dists the project plus `groups` install on `target`, walked through uv.lock."""
    env, ranks = target.env(), target.ranks()
    by_name: dict[str, list[dict]] = {}
    for p in lock.get("package", []):
        by_name.setdefault(canonicalize_name(p["name"]), []).append(p)
    roots = by_name.get(canonicalize_name(root_name))
    if not roots:
        raise CouldNotLook(f"uv.lock has no package {root_name!r}")
    proj = roots[0]
    st = Stage("", groups)
    deps = list(proj.get("dependencies", []))
    for g in groups:
        if g not in proj.get("dev-dependencies", {}):
            raise CouldNotLook(f"group {g!r} is synced by the Dockerfile but uv.lock does not hold it")
        deps += proj["dev-dependencies"][g]
    seen: set[tuple[str, str, str]] = set()
    todo = list(deps)
    while todo:
        d = todo.pop()
        if d.get("marker") and not Marker(d["marker"]).evaluate(dict(env)):
            continue
        name = canonicalize_name(d["name"])
        cands = [p for p in by_name.get(name, []) if "version" not in d or p["version"] == d["version"]]
        if len(cands) != 1:
            raise CouldNotLook(f"uv.lock: dependency {d} matches {len(cands)} package entries")
        pkg = cands[0]
        for extra in ["", *d.get("extra", [])]:
            key = (name, pkg["version"], extra)
            if key in seen:
                continue
            seen.add(key)
            if extra:
                todo.extend(pkg.get("optional-dependencies", {}).get(extra, []))
                continue
            size, kind = _size(pkg, ranks)
            st.dists[name] = size
            if kind == "sdist":
                st.sdist.append(name)
            elif kind == "unsized":
                st.unsized.append(name)
            todo.extend(pkg.get("dependencies", []))
    return st


@dataclass(frozen=True)
class BuildInputs:
    """The three files an image build reads, parsed."""
    lock: dict
    pyproject: dict
    dockerfile: str

    @classmethod
    def read(cls, root: Path, *, lock: str = "uv.lock", pyproject: str = "pyproject.toml",
             dockerfile: str = "Dockerfile") -> BuildInputs:
        try:
            return cls(tomllib.loads((root / lock).read_text(encoding="utf-8")),
                       tomllib.loads((root / pyproject).read_text(encoding="utf-8")),
                       (root / dockerfile).read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise CouldNotLook(f"cannot read the build inputs: {exc}") from exc

    @property
    def project(self) -> str:
        try:
            return self.pyproject["project"]["name"]
        except KeyError as exc:
            raise CouldNotLook("pyproject.toml has no [project] name") from exc

    @property
    def all_groups(self) -> list[str]:
        return list(self.pyproject.get("dependency-groups", {}))


def stages(inputs: BuildInputs, names: list[str], target: Target) -> dict[str, Stage]:
    """{name: Stage} for each named Dockerfile stage, or CouldNotLook."""
    if not names:
        raise CouldNotLook("no stage named: a closure over nothing has measured nothing")
    default = inputs.pyproject.get("tool", {}).get("uv", {}).get("default-groups", ["dev"])
    sg = stage_groups(inputs.dockerfile, inputs.all_groups, default)
    out = {}
    for s in names:
        if s not in sg:
            raise CouldNotLook(f"Dockerfile has no `uv sync` reaching stage {s!r}")
        out[s] = closure(inputs.lock, inputs.project, sg[s], target)
        out[s].name = s
    return out


def not_installed_by(stage: str, inputs: BuildInputs, target: Target) -> list[str]:
    """Dists SOME dependency group brings in that `stage` does not install: the closure of every
    group minus the stage's own (its groups + the project's dependencies). A dev venv holds all of
    them, so an import of one passes every unit test and fails only in that stage's image."""
    st = stages(inputs, [stage], target)[stage]
    every = closure(inputs.lock, inputs.project, inputs.all_groups, target)
    return sorted(set(every.dists) - set(st.dists))
