"""The overlay2 measure survives the churn it measures, and nothing else.

sh/supervisor.sh's maint_disk reads `du -sbx /var/lib/docker/overlay2` in the runner VM. du exits 1
when an entry it listed is gone before it stats it (a runner's layer removed, a build's
.tmp-committed renamed) and still prints the total; under pipefail every such tick read as a failed
measure (2026-12-05: 13 of 117 back-to-back runs in a busy VM, CIRunnerOverlay2Unmeasured firing on
a gauge that was measuring). du_settled accepts exactly that case and nothing else -- held both ways
here, on the PACKAGED function, in real bash with a stub `du` on PATH.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
from _supervisor_sh import bash_path, sh_function

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")
VANISHED = "du: cannot access '/var/lib/docker/overlay2/{}': No such file or directory"


def _run(stderr_lines: list[str], rc: int) -> subprocess.CompletedProcess:
    """du_settled against a stub du that prints a total, the given stderr lines, and exits rc."""
    with tempfile.TemporaryDirectory() as d:
        stub = Path(d) / "du"
        err = "".join(f"printf '%s\\n' {line!r} >&2\n" for line in stderr_lines)
        stub.write_text(f"#!/bin/sh\nprintf '31022552479\\t%s\\n' \"$3\"\n{err}exit {rc}\n", newline="\n")
        stub.chmod(0o755)
        script = f"{sh_function('du_settled', SUP)}\ndu_settled /var/lib/docker/overlay2\n"
        env = dict(os.environ, PATH=f"{d}{os.pathsep}{os.environ.get('PATH', '')}")
        return subprocess.run([bash_path(), "-c", script], capture_output=True, text=True, env=env, timeout=30)


@pytest.mark.parametrize(
    ("lines", "rc"),
    [
        ([], 0),
        ([VANISHED.format("25e0edacc73efec8da6ecba8ba028f0dba46a1fb7f3850732ff47068cd56989f")], 1),
        ([VANISHED.format("a"), VANISHED.format("o627fklaxpt8scy9lavyzssog/.tmp-committed1910568109")], 1),
    ],
    ids=["clean", "one-vanished-layer", "two-vanished"],
)
def test_a_walk_that_only_lost_vanished_entries_is_a_measure(lines, rc):
    p = _run(lines, rc)
    assert p.returncode == 0, p.stderr
    assert p.stdout.split("\t")[0] == "31022552479"


@pytest.mark.parametrize(
    ("lines", "rc"),
    [
        (["du: cannot read directory '/var/lib/docker/overlay2/x': Permission denied"], 1),
        (["du: fts_read failed: /var/lib/docker/overlay2/x: No such file or directory"], 1),
        ([VANISHED.format("a"), "du: cannot access '/var/lib/docker/overlay2/b': Input/output error"], 1),
        ([], 1),
    ],
    ids=["permission", "fts-read-aborts-the-walk", "vanished-plus-io-error", "silent-failure"],
)
def test_any_other_complaint_is_still_a_miss(lines, rc):
    assert _run(lines, rc).returncode != 0


def test_maint_disk_measures_through_du_settled():
    body = sh_function("maint_disk", SUP)
    calls = re.findall(r"guest \d+ (.*?/var/lib/docker/overlay2[^|]*)", body)
    assert calls, "maint_disk no longer reads overlay2 through guest"
    assert all("du_settled" in c and "declare -f du_settled" in c for c in calls), calls
