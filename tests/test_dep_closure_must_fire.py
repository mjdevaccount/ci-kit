"""ci-dep-closure must fire: a frozen tree -> 0; a dist entering or leaving a stage, wheel bytes past
the band, an unmeasured source added -> 1; no baseline, a stage no `uv sync` reaches, a `uv sync`
flag it does not understand, an unreadable lock, missing required flags -> 2."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("packaging")

from _pylint_repo import again, run  # noqa: E402
from conftest import write  # noqa: E402

MOD = "dep_closure"
ARGS = ("--stage", "runtime", "--stage", "full", "--python", "3.14", "--baseline", "closure.json")
PYPROJECT = """\
[project]
name = "app"
version = "0"
[dependency-groups]
dev = ["pytest"]
heavy = ["big"]
"""
DOCKERFILE = """\
FROM python:3.14-slim AS base
FROM base AS deps
RUN uv sync --no-dev --frozen
FROM deps AS runtime
FROM deps AS full
RUN --mount=type=cache,target=/root/.cache \\
    uv sync --no-dev --group heavy --frozen && rm -rf /tmp/x
"""


def _pkg(name: str, size: int, *, deps: str = "") -> str:
    return (f'[[package]]\nname = "{name}"\nversion = "1"\n{deps}'
            f'wheels = [{{ url = "https://h/{name}-1-py3-none-any.whl", size = {size} }}]\n\n')


def _lock(*, extra_dep: bool = False, big: int = 40_000_000, git_dep: bool = False) -> str:
    deps = ['{ name = "small" }'] + (['{ name = "canary" }'] if extra_dep else []) \
        + (['{ name = "fromgit" }'] if git_dep else [])
    root = (f'[[package]]\nname = "app"\nversion = "0"\nsource = {{ editable = "." }}\n'
            f'dependencies = [{", ".join(deps)}]\n'
            '[package.dev-dependencies]\ndev = [{ name = "pytest" }]\nheavy = [{ name = "big" }]\n\n')
    body = (_pkg("small", 1_000_000) + _pkg("big", big) + _pkg("pytest", 3_000_000)
            + _pkg("canary", 50_000_000)
            + ('[[package]]\nname = "fromgit"\nversion = "1"\nsource = { git = "https://h/fromgit" }\n\n'
               if git_dep else ""))
    return "version = 1\n\n" + root + body


def _files(**extra: str) -> dict[str, str]:
    return {"pyproject.toml": PYPROJECT, "uv.lock": _lock(), "Dockerfile": DOCKERFILE, **extra}


def _frozen(new_repo, **extra: str):
    repo, r = run(new_repo, MOD, _files(**extra), *ARGS, "--write-baseline")
    assert r.returncode == 0, r.stdout + r.stderr
    return repo


def test_a_frozen_tree_equals_its_baseline(new_repo) -> None:
    repo = _frozen(new_repo)
    base = json.loads((repo / "closure.json").read_text(encoding="utf-8"))
    assert base["runtime"]["dists"] == ["small"] and base["full"]["dists"] == ["big", "small"]
    r = again(MOD, repo, *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "| full | heavy |" in r.stdout, r.stdout


@pytest.mark.parametrize(("lock", "want"), [
    (_lock(extra_dep=True), "ENTERED the stage: ['canary']"),
    (_lock(big=60_000_000), "over budget"),
    (_lock(big=20_000_000), "shrank -- tighten"),
    (_lock(git_dep=True), "UNMEASURED"),
])
def test_a_changed_closure_fires(new_repo, lock: str, want: str) -> None:
    repo = _frozen(new_repo)
    write(repo / "uv.lock", lock)
    r = again(MOD, repo, *ARGS)
    assert r.returncode == 1, r.stdout + r.stderr
    assert want in r.stdout + r.stderr, r.stdout + r.stderr


def test_a_dist_leaving_fires(new_repo) -> None:
    repo = _frozen(new_repo, **{"uv.lock": _lock(extra_dep=True)})
    write(repo / "uv.lock", _lock())
    r = again(MOD, repo, *ARGS)
    assert r.returncode == 1 and "LEFT the stage: ['canary']" in r.stdout + r.stderr, r.stdout + r.stderr


def test_growth_inside_the_band_passes(new_repo) -> None:
    repo = _frozen(new_repo)
    write(repo / "uv.lock", _lock(big=41_000_000))
    assert again(MOD, repo, *ARGS).returncode == 0


@pytest.mark.parametrize("case", ["no_baseline", "no_stage", "bad_flag", "bad_lock", "no_python"])
def test_could_not_look_is_2(new_repo, case: str) -> None:
    repo = _frozen(new_repo)
    args = list(ARGS)
    if case == "no_baseline":
        (repo / "closure.json").unlink()
    elif case == "no_stage":
        args += ["--stage", "absent"]
    elif case == "bad_flag":
        write(repo / "Dockerfile", DOCKERFILE.replace("--group heavy", "--all-extras"))
    elif case == "bad_lock":
        write(repo / "uv.lock", "not = [toml")
    else:
        args = [a for a in args if a not in ("--python", "3.14")]
    r = again(MOD, repo, *args)
    assert r.returncode == 2, (case, r.stdout + r.stderr)
    assert "could not look" in r.stderr, r.stderr


def test_selftest_passes() -> None:
    from ci_kit import dep_closure
    assert dep_closure.selftest() == []
