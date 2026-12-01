"""Upkeep runs off the decision path and publish() still carries every gauge it emits.

sh/supervisor.sh's maint_bg runs a tick's disk and cache upkeep (guest execs: prunes, du, the
registry) in background subshells while the reads, the allocator and the starts run; maint_join --
the first thing publish() does -- waits for each stream and adds its samples. Held both ways on the
PACKAGED functions, in real bash:

  * a stream's samples reach the published set, and only once (a second publish adds none);
  * a stream that dies before writing its samples reads runner_maint_ok 0 and is named on stderr,
    never a silent gap;
  * the streams really run side by side (two 1 s streams join in well under 2 s);
  * publish() joins before it writes, and no upkeep stream can write ok=0 (fail_note in a subshell
    dies with it).

A missing bash FAILS in CI (`$CI` set) and skips only on a workstation without it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

import pytest
from _supervisor_sh import sh_function

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")


def _bash() -> str:
    bash = shutil.which("bash")  # resolved: a bare "bash" on Windows is System32's WSL launcher
    if bash is None:
        if os.environ.get("CI"):
            pytest.fail("bash must be on PATH: the supervisor's rules cannot be run")
        pytest.skip("bash not on PATH (workstation)")
    return bash


def _run(body: str) -> subprocess.CompletedProcess:
    run_dir = tempfile.mkdtemp()
    fns = "\n".join(sh_function(n, SUP) for n in ("emit", "maint_bg", "maint_join"))
    script = (
        "set -uo pipefail\n"
        f"RUN='{run_dir.replace(os.sep, '/')}'\nMP=kit_\nmetrics=()\n"
        "MAINT_PIDS=()\nMAINT_NAMES=()\n" + fns + "\n" + body
    )
    fd, path = tempfile.mkstemp(suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(script)
        return subprocess.run([_bash(), path], capture_output=True, text=True, check=False, timeout=60)
    finally:
        os.unlink(path)
        shutil.rmtree(run_dir, ignore_errors=True)


def test_a_streams_samples_are_published_once():
    r = _run(
        "emit 'kit_before 1'\n"
        "a() { emit 'kit_a_bytes 7'; emit 'kit_a_ok 1'; }\n"
        "b() { emit 'kit_b_bytes 9'; }\n"
        "maint_bg one a\nmaint_bg two b\n"
        "emit 'kit_main 2'\n"
        "maint_join\nmaint_join\n"
        "printf '%s\\n' \"${metrics[@]}\"\n"
    )
    assert r.returncode == 0, r.stderr
    lines = r.stdout.split("\n")
    for want in ("kit_a_bytes 7", "kit_a_ok 1", "kit_b_bytes 9", "kit_before 1", "kit_main 2"):
        assert lines.count(want) == 1, (want, r.stdout)
    assert lines.count("kit_runner_maint_ok 1") == 1, r.stdout
    assert len([x for x in lines if x.startswith("kit_runner_maint_wait_seconds ")]) == 1, r.stdout
    assert "" not in lines[:-1], "an empty sample line"  # a stream that emits nothing adds no blank


def test_must_fire_a_stream_that_dies_reads_maint_ok_0_and_says_so():
    r = _run(
        "good() { emit 'kit_good 1'; }\n"
        "dies() { emit 'kit_lost 1'; kill -9 $BASHPID; }\n"
        "maint_bg good good\nmaint_bg dies dies\nmaint_join\n"
        "printf '%s\\n' \"${metrics[@]}\"\n"
    )
    assert r.returncode == 0, r.stderr
    assert "kit_runner_maint_ok 0" in r.stdout.split("\n"), r.stdout
    assert "kit_good 1" in r.stdout and "kit_lost 1" not in r.stdout, r.stdout
    assert "upkeep stream dies wrote no samples" in r.stderr, r.stderr


def test_streams_run_side_by_side():
    r = _run(
        "s() { sleep 1; emit 'kit_s 1'; }\n"
        "t0=$(date +%s%N)\nmaint_bg x s\nmaint_bg y s\nmaint_join\n"
        "echo elapsed_ms=$(( ($(date +%s%N) - t0) / 1000000 ))\n"
    )
    assert r.returncode == 0, r.stderr
    ms = int(re.search(r"elapsed_ms=(\d+)", r.stdout).group(1))
    assert ms < 1900, f"two 1 s streams took {ms} ms: serial, not side by side"


def test_maint_bg_0_runs_each_stream_in_launch_order():
    r = _run(
        "MAINT_BG=0\n"
        "s() { sleep 1; emit 'kit_s 1'; }\n"
        "u() { emit 'kit_u 1'; }\n"
        "t0=$(date +%s%N)\nmaint_bg x s\nmaint_bg y u\nmaint_join\n"
        "echo elapsed_ms=$(( ($(date +%s%N) - t0) / 1000000 ))\n"
        "printf '%s\\n' \"${metrics[@]}\"\n"
    )
    assert r.returncode == 0, r.stderr
    lines = r.stdout.split("\n")
    assert lines.index("kit_s 1") < lines.index("kit_u 1"), r.stdout
    assert "kit_runner_maint_ok 1" in lines, r.stdout


def test_publish_joins_first_and_upkeep_never_decides():
    pub = sh_function("publish", SUP).split("\n")
    assert pub[1].strip() == "maint_join", "publish() must join upkeep before it writes the file"
    for fn in ("maint_disk", "maint_bg", "maint_join"):
        assert "fail_note" not in sh_function(fn, SUP), fn
    cache = SUP.split("  maint_cache() {\n", 1)[1].split("\n  }\n", 1)[0]  # defined inside the socket branch
    assert "registry_tick" in cache and "fail_note" not in cache
    assert "fail_note" not in sh_function("registry_tick", SUP)
    # both streams are launched by the socket instance only; secure runs the disk upkeep in line
    assert SUP.count("maint_bg disk maint_disk") == 1 and SUP.count("maint_bg cache maint_cache") == 1
    assert '[ "${ISOLATION}" = socket ] || maint_disk' in SUP
