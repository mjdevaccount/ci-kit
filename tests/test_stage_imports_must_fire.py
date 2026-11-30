"""ci-stage-imports must fire. Lock mode: a lazy import of a group-only dist, reached from a stage
that does not sync the group -> 1 (named with its chain); the stage that syncs it -> 0; an
acknowledgement covers it, and goes STALE -> 1 when the finding is gone; a reason-less
acknowledgement, a missing entrypoint, no --first-party / --entry, an unknown --stage -> 2.
--installed: find_spec in the running venv -> 0 for a present package, 1 for an absent one.

Lock mode reads providers from the RUNNING venv, so the fixture names two dists the kit's own test
venv holds: `packaging` (the default dependency) and `sqlglot` (a group only `full` syncs)."""
from __future__ import annotations

import subprocess

import pytest

pytest.importorskip("packaging")
pytest.importorskip("sqlglot")

from _pylint_repo import again, run  # noqa: E402
from conftest import write  # noqa: E402

MOD = "stage_imports"
PYPROJECT = """\
[project]
name = "app"
version = "0"
[dependency-groups]
dev = ["pytest"]
parse = ["sqlglot"]
"""
DOCKERFILE = """\
FROM python:3.14-slim AS base
FROM base AS deps
RUN uv sync --no-dev --frozen
FROM deps AS runtime
FROM deps AS full
RUN uv sync --no-dev --group parse --frozen
"""


def _pkg(name: str) -> str:
    return (f'[[package]]\nname = "{name}"\nversion = "1"\n'
            f'wheels = [{{ url = "https://h/{name}-1-py3-none-any.whl", size = 1000 }}]\n\n')


LOCK = ("version = 1\n\n"
        '[[package]]\nname = "app"\nversion = "0"\nsource = { editable = "." }\n'
        'dependencies = [{ name = "packaging" }]\n'
        '[package.dev-dependencies]\ndev = [{ name = "pytest" }]\nparse = [{ name = "sqlglot" }]\n\n'
        + _pkg("packaging") + _pkg("sqlglot") + _pkg("pytest"))
WORKER = "import packaging\n\n\ndef parse():\n    import sqlglot\n    return sqlglot\n"
ARGS = ("--first-party", "app", "--entry", "runtime=app.worker", "--entry", "full=app.api",
        "--python", "3.14")


def _files(**extra: str) -> dict[str, str]:
    return {"pyproject.toml": PYPROJECT, "uv.lock": LOCK, "Dockerfile": DOCKERFILE,
            "app/__init__.py": "", "app/worker.py": "import packaging\n", "app/api.py": WORKER, **extra}


def test_a_tree_whose_stages_provide_every_reached_import_is_clean(new_repo) -> None:
    _, r = run(new_repo, MOD, _files(), *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_lazy_import_of_a_group_only_dist_fires_for_the_stage_without_the_group(new_repo) -> None:
    _, r = run(new_repo, MOD, _files(**{"app/worker.py": WORKER}), *ARGS)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "[runtime] app.worker:5 imports 'sqlglot'" in r.stdout and "[full]" not in r.stdout, r.stdout
    assert "does not install" in r.stdout and "app.worker" in r.stdout, r.stdout


def test_it_follows_the_import_chain_into_a_module_the_entrypoint_reaches(new_repo) -> None:
    files = _files(**{"app/worker.py": "from app import lazy\n", "app/lazy.py": WORKER})
    _, r = run(new_repo, MOD, files, *ARGS)
    assert r.returncode == 1 and "reached by app.worker -> app.lazy" in r.stdout, r.stdout + r.stderr


def test_an_acknowledgement_covers_the_finding_then_goes_stale(new_repo) -> None:
    files = _files(**{"app/worker.py": WORKER,
                      "ack.txt": "runtime app.worker sqlglot  # the parse lane never runs in the worker image\n"})
    repo, r = run(new_repo, MOD, files, *ARGS, "--acknowledged", "ack.txt")
    assert r.returncode == 0, r.stdout + r.stderr
    write(repo / "app/worker.py", "import packaging\n")
    r = again(MOD, repo, *ARGS, "--acknowledged", "ack.txt")
    assert r.returncode == 1 and "STALE acknowledgement" in r.stdout, r.stdout + r.stderr


def test_a_reasonless_acknowledgement_and_bad_inputs_are_blind(new_repo) -> None:
    repo, r = run(new_repo, MOD, _files(**{"ack.txt": "runtime app.worker sqlglot\n"}),
                  *ARGS, "--acknowledged", "ack.txt")
    assert r.returncode == 2 and "reason" in r.stderr, r.stdout + r.stderr
    assert again(MOD, repo, "--entry", "runtime=app.worker", "--python", "3.14").returncode == 2  # no --first-party
    assert again(MOD, repo, "--first-party", "app", "--python", "3.14").returncode == 2          # no --entry
    assert again(MOD, repo, *ARGS, "--stage", "nope").returncode == 2
    gone = again(MOD, repo, "--first-party", "app", "--entry", "runtime=app.gone", "--python", "3.14")
    assert gone.returncode == 2 and "app.gone" in gone.stderr, gone.stdout + gone.stderr
    assert again(MOD, repo, "--first-party", "app", "--entry", "runtime=app.worker").returncode == 2  # no --python


def test_an_unparseable_reached_module_is_blind(new_repo) -> None:
    repo, _ = run(new_repo, MOD, _files(), *ARGS)
    write(repo / "app/worker.py", "def f(:\n")
    subprocess.run(["git", "-C", str(repo), "add", "app/worker.py"], check=True, capture_output=True)
    assert again(MOD, repo, *ARGS).returncode == 2


def test_installed_mode_reads_the_running_venv(new_repo) -> None:
    absent = "def f():\n    import surely_absent_dist_for_stage_imports\n"
    repo, r = run(new_repo, MOD, _files(), *ARGS, "--installed", "--stage", "full")
    assert r.returncode == 0, r.stdout + r.stderr            # packaging + sqlglot are in this venv
    write(repo / "app/api.py", absent)
    r = again(MOD, repo, *ARGS, "--installed", "--stage", "full")
    assert r.returncode == 1 and "surely_absent_dist_for_stage_imports" in r.stdout, r.stdout + r.stderr
    assert again(MOD, repo, *ARGS, "--installed").returncode == 2   # --installed needs --stage


def test_selftest_proves_both_directions(new_repo) -> None:
    _, r = run(new_repo, MOD, _files(), "--selftest")
    assert r.returncode == 0, r.stdout + r.stderr


def test_installed_mode_roots_at_the_cwd_where_there_is_no_git_at_all(tmp_path) -> None:
    """A built image: no `.git`, no git binary on PATH. The root falls back to the cwd (v1.73.1;
    v1.73.0 let the missing binary escape as an OSError, exit 2, so a RUN needed --root)."""
    import os
    import sys

    for rel, text in _files().items():
        write(tmp_path / rel, text)
    env = {**os.environ, "PATH": os.path.dirname(sys.executable)}
    env.pop("CI_KIT_ROOT", None)
    r = subprocess.run([sys.executable, "-P", "-m", "ci_kit.stage_imports", *ARGS, "--installed", "--stage", "full"],
                       cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stdout + r.stderr
