"""A failed GitHub read says WHOSE failure it was (v1.94.0).

2026-12-04 00:35-01:25Z: GitHub's own Actions incident answered one run's /jobs read 502 on every
tick. The supervisor's single `error` bucket and its retry total read exactly like a lossy link, and
CIRunnerGitHubRetrying blamed the connection while the egress probe's api.github.com reads were
clean. publish() now buckets a 5xx as server_error and a 000 (no HTTP answer) as no_answer, and
publishes the share of the tick's retries spent on reads that ended 5xx.

Run against the packaged script's OWN awk program (extracted from publish()), so an edit to the
bucketing is what gets tested, not a copy of it.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")


def _publish_awk() -> str:
    m = re.search(r"""awk -v p="\$\{MP\}" '(.*?)' "\$\{API_LOG\}\"""", SUP, re.S)
    assert m, "publish()'s API_LOG awk program not found"
    return m.group(1)


def _run(log: str) -> dict[str, int]:
    awk = shutil.which("awk")
    if awk is None:
        pytest.skip("no awk on PATH")
    out = subprocess.run([awk, "-v", "p=edge_ci_", _publish_awk()], input=log, capture_output=True, text=True, check=True).stdout
    return {ln.rsplit(" ", 1)[0]: int(ln.rsplit(" ", 1)[1]) for ln in out.splitlines() if ln}


# API_LOG lines: "<code> <remaining> <tries> <limit>"
TICK_502 = "\n".join(
    [
        "304 7400 0 7450",
        "200 7399 0 7450",
        "502 - 2 -",  # GitHub's incident: answered 5xx after both retries
        "000 - 2 -",  # the link: no HTTP answer at all
        "404 7398 0 7450",
        "200 7397 1 7450",  # a retry that ended 200: the link's share (curl reports only the last code)
    ]
)


def test_each_failure_lands_in_its_own_bucket():
    got = _run(TICK_502)
    assert got['edge_ci_github_requests{result="server_error"}'] == 1
    assert got['edge_ci_github_requests{result="no_answer"}'] == 1
    assert got['edge_ci_github_requests{result="error"}'] == 1
    assert got['edge_ci_github_requests{result="ok"}'] == 2
    assert got['edge_ci_github_requests{result="not_modified"}'] == 1


def test_retries_total_is_unchanged_and_the_5xx_share_is_split_out():
    got = _run(TICK_502)
    assert got["edge_ci_github_request_retries"] == 5
    assert got["edge_ci_github_request_server_error_retries"] == 2


def test_a_clean_tick_publishes_zero_server_error_retries_not_nothing():
    # absent would make a rule's `total - server` fall back silently; a clean tick says 0
    got = _run("304 7400 0 7450\n200 7399 0 7450")
    assert got["edge_ci_github_request_server_error_retries"] == 0
    assert got["edge_ci_github_request_retries"] == 0


def test_must_fire_the_old_single_bucket_is_caught():
    old = _publish_awk().replace('($1 ~ /^5[0-9][0-9]$/ ? "server_error" : ($1 == "000" ? "no_answer" : "error"))', '"error"')
    assert old != _publish_awk(), "the bucketing expression moved; update this must-fire"
    awk = shutil.which("awk")
    if awk is None:
        pytest.skip("no awk on PATH")
    out = subprocess.run([awk, "-v", "p=edge_ci_", old], input=TICK_502, capture_output=True, text=True, check=True)
    assert 'result="server_error"' not in out.stdout
