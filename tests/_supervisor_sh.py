"""The ONE cutter of a bash function out of the packaged sh/supervisor.sh, for the tests that run
the shipped functions in real bash (test_runners_tick_parity, test_runners_supervisor_misses_must_fire)."""

from __future__ import annotations

import os
import shutil

import pytest


def bash_path() -> str:
    """bash, resolved (a bare "bash" on Windows is System32's WSL launcher). Missing: FAIL in CI
    (`$CI` set), skip on a workstation without it."""
    bash = shutil.which("bash")
    if bash is None:
        if os.environ.get("CI"):
            pytest.fail("bash must be on PATH: the supervisor's rules cannot be run")
        pytest.skip("bash not on PATH (workstation)")
    return bash


def sh_function(name: str, src: str) -> str:
    """The function `name` as `src` defines it (a one-liner, or through its closing `}` line)."""
    lines = src.split("\n")
    start = [i for i, line in enumerate(lines) if line.startswith(f"{name}() {{")]
    assert len(start) == 1, f"{name}: defined {len(start)} times in supervisor.sh"
    if "; }" in lines[start[0]]:
        return lines[start[0]]
    end = lines.index("}", start[0])
    return "\n".join(lines[start[0] : end + 1])
