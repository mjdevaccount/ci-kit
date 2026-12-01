"""Shared fixtures: throwaway git repos where the bad condition is REAL, not mocked.

The must-fire convention (W3-1): every gate is driven against a known-BAD input (exit 1), a
known-GOOD input (exit 0) and a BLIND one it cannot read (exit 2). A gate only ever seen passing
is indistinguishable from one that cannot fail.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

NL = chr(10)


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=False)


def run_tool(module: str, cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Run a tool the way a caller does: from INSIDE the caller's checkout, not from the kit's own checkout."""
    # -P: `python -m` would put cwd (the caller's checkout) on sys.path, which the installed
    # console script never does -- a root-relative import in a guard would pass here only.
    return subprocess.run([sys.executable, "-P", "-m", f"ci_kit.{module}", *args], cwd=cwd,
                          capture_output=True, text=True, check=False, encoding="utf-8",
                          errors="replace")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline=NL)


@pytest.fixture
def new_repo(tmp_path: Path):
    def make(name: str = "r") -> Path:
        r = tmp_path / name
        r.mkdir()
        git(r, "init", "-q", "-b", "main")
        git(r, "config", "user.email", "t@example.com")
        git(r, "config", "user.name", "t")
        git(r, "config", "core.autocrlf", "false")
        return r
    return make


@pytest.fixture(autouse=True)
def _no_unknown_reread(monkeypatch):
    """pr_list.settle re-reads an UNKNOWN merge state with a real sleep; fixtures that omit
    mergeStateStatus read UNKNOWN. Off here; tests/test_pr_list_settle.py drives it explicitly."""
    from ci_kit import pr_list
    monkeypatch.setattr(pr_list, "UNKNOWN_TRIES", 0)


@pytest.fixture(autouse=True)
def _no_live_queue_drift_read(monkeypatch):
    """pr_autoupdate.main compares required-checks with branch protection through a live `gh api`
    read (ci_kit/queue_drift.py). Tests driving main with a required list would call GitHub. Off
    here; tests/test_queue_drift.py drives it explicitly (it keeps the real function by name)."""
    from ci_kit import queue_drift
    monkeypatch.setattr(queue_drift, "check", lambda repo, required, read: ("", False))
