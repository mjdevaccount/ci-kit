"""A supervisor run that did not finish looking SAYS WHY, and a write that was never sent is retried.

Two rules in sh/supervisor.sh, each held both ways on the PACKAGED script:

  fail_note   is the ONLY writer of `ok=0` (collect_ok 0, exit 2). A miss that set ok=0 and said
              nothing -- a pool booked blind on a timed-out runs list, a run's jobs read that timed
              out -- left a bare exit 2 in the journal, a verdict with no reason. The static rule
              finds every `ok=0` outside the helper; the run prints the note as it happens and the
              closing line names every one (or names that none was noted).
  gh_api      retries a call only when curl reports NO TLS session (%{time_appconnect} 0: nothing
              was sent), twice; a call that reached TLS -- an HTTP error, a lost reply -- is never
              resent, because a mint whose reply was lost may already have registered a runner.

Real bash, a stub `curl` function. A missing bash FAILS in CI (`$CI` set) and skips only on a
workstation without it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

import pytest

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")


def _bash() -> str:
    bash = shutil.which("bash")  # resolved: a bare "bash" on Windows is System32's WSL launcher
    if bash is None:
        if os.environ.get("CI"):
            pytest.fail("bash must be on PATH: the supervisor's rules cannot be run")
        pytest.skip("bash not on PATH (workstation)")
    return bash


def _fn(name: str, src: str = SUP) -> str:
    lines = src.split("\n")
    start = [i for i, line in enumerate(lines) if line.startswith(f"{name}() {{")]
    assert len(start) == 1, f"{name}: defined {len(start)} times in supervisor.sh"
    if "; }" in lines[start[0]]:
        return lines[start[0]]
    end = lines.index("}", start[0])
    return "\n".join(lines[start[0] : end + 1])


def _run(script: str) -> subprocess.CompletedProcess:
    fd, path = tempfile.mkstemp(suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("set -uo pipefail\n" + script)
        return subprocess.run([_bash(), path], capture_output=True, text=True, check=False)
    finally:
        os.unlink(path)


# ---- fail_note: the only writer of ok=0 ---------------------------------------------------------


def _silent_ok0(src: str) -> list[str]:
    """Every code line that sets ok=0 outside fail_note's own definition (comments are not code)."""
    out = []
    for line in src.split("\n"):
        code = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
        if re.search(r"(?<![A-Za-z0-9_])ok=0", code) and not line.startswith("fail_note() {"):
            out.append(line.strip())
    return out


def test_fail_note_is_the_only_writer_of_ok0():
    assert _silent_ok0(SUP) == []
    assert SUP.count("fail_note() {") == 1


def test_must_fire_a_bare_ok0_is_found():
    """MUST-FIRE: the shape the live supervisor had -- a blind pool's `|| { ok=0; ...; continue; }` --
    is a finding, and a sibling counter (jobs_ok=0) or a comment is not."""
    bad = SUP + '\n    || { ok=0; state="x"; continue; }\n'
    assert _silent_ok0(bad) == ['|| { ok=0; state="x"; continue; }']
    assert _silent_ok0("  jobs_ok=0\n  # read is ok=0, never a quiet pool.\n") == []


def test_a_noted_miss_is_printed_and_kept_for_the_closing_line():
    r = _run(
        _fn("fail_note") + '\nok=1; FAILS=()\nfail_note "alpha: blind this tick"\n'
        'fail_note "beta: run 7\'s jobs could not be read"\necho "ok=${ok} n=${#FAILS[@]}"\n'
    )
    assert r.stdout.strip() == "ok=0 n=2"
    assert r.stderr.splitlines() == [
        "ci-runner-supervisor: alpha: blind this tick",
        "ci-runner-supervisor: beta: run 7's jobs could not be read",
    ]


def _closing() -> str:
    """The run's closing block, as it ships (from the ok check to the final exit 0)."""
    m = re.search(r'^if \[ "\$\{ok\}" != 1 \]; then\n.*?\nfi\nexit 0$', SUP, re.M | re.S)
    assert m is not None, "the closing block moved -- re-aim this test"
    return m.group(0)


@pytest.mark.parametrize(
    ("setup", "rc", "says"),
    [
        ("ok=1; FAILS=()", 0, None),
        ('ok=1; FAILS=(); fail_note "alpha: blind this tick"', 2, "(1): alpha: blind this tick; "),
        # an ok=0 that bypassed the helper is still named, never a bare exit 2
        ("ok=0; FAILS=()", 2, "no reason was noted"),
    ],
)
def test_the_closing_line_names_every_miss(setup, rc, says):
    r = _run(_fn("fail_note") + "\n" + setup + " 2>/dev/null\n" + _closing() + "\n")
    assert r.returncode == rc
    if says is None:
        assert r.stderr == ""
    else:
        assert "exit 2 -- this run did not finish looking" in r.stderr and says in r.stderr


# ---- gh_api: retry only what was never sent -----------------------------------------------------

# curl as gh_api calls it: answers from a script of attempts ("<rc> <appconnect> <body>"), one per
# call, logging each; `-w` is honoured the way curl does (printed after the body, on failure too).
CURL = r"""
curl() {  # called in gh_api's $( ): the attempt count lives in $LOG, not a variable
  local w="" a n
  while [ $# -gt 0 ]; do case "$1" in -w) w="$2"; shift 2 ;; *) shift ;; esac; done
  echo x >> "$LOG"; n=$(wc -l < "$LOG")
  a="$(sed -n "${n}p" "$PLAN")"; [ -n "$a" ] || a="0 0.050000 {\"ok\":1}"
  read -r rc ac body <<<"$a"
  [ "$rc" = 0 ] && printf '%s' "$body"
  w="${w//\\n/$'\n'}"; printf '%s' "${w//%\{time_appconnect\}/$ac}"
  return "$rc"
}
gh_auth_fresh() { :; }
sleep() { :; }
CURL_CONNECT=(--connect-timeout 5); TOKEN=t; API=https://api.example
"""


def _gh_api(plan: list[str], src: str = SUP) -> tuple[int, str, str, int]:
    """(rc, body, stderr, attempts) of one `gh_api POST /mint '{}'` against `plan`."""
    with tempfile.TemporaryDirectory() as td:
        plan_f, log_f = os.path.join(td, "plan"), os.path.join(td, "log")
        with open(plan_f, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(p + "\n" for p in plan))
        p = lambda s: s.replace("\\", "/")  # noqa: E731 -- bash on Windows reads forward slashes
        r = _run(
            f'PLAN="{p(plan_f)}"; LOG="{p(log_f)}"\n'
            + CURL
            + _fn("gh_api", src)
            + '\nbody="$(gh_api POST /mint \'{}\')"; rc=$?\nprintf \'%s|%s\' "$rc" "$body"\n'
        )
        attempts = len(open(log_f, encoding="utf-8").read().split()) if os.path.exists(log_f) else 0
        rc, _, body = r.stdout.partition("|")
        return int(rc), body, r.stderr, attempts


def test_a_call_that_never_reached_tls_is_retried():
    rc, body, err, n = _gh_api(["28 0.000000 -", '0 0.040000 {"encoded_jit_config":"J"}'])
    assert (rc, body, n) == (0, '{"encoded_jit_config":"J"}', 2)
    assert "POST /mint: no TLS session (curl 28), nothing sent; retry 1 of 2" in err


def test_the_retry_is_bounded():
    rc, body, _, n = _gh_api(["28 0.000000 -"] * 5)
    assert (rc, body, n) == (28, "", 3)


@pytest.mark.parametrize("attempt", ["22 0.120000 -", "28 0.300000 -"])
def test_a_call_that_reached_tls_is_never_resent(attempt):
    """An HTTP error, or a timeout after the handshake (the request may be at GitHub): one attempt."""
    rc, body, err, n = _gh_api([attempt, '0 0.040000 {"x":1}'])
    assert (n, body) == (1, "") and rc == int(attempt.split()[0]) and "retry" not in err


def test_a_body_keeps_its_own_newlines():
    """GitHub pretty-prints: only the write-out line is cut off the body."""
    rc, body, _, _ = _gh_api(['0 0.040000 {"a":1}'])
    assert (rc, body) == (0, '{"a":1}')


def test_must_fire_a_gh_api_without_the_retry_fails_the_mint():
    """MUST-FIRE: gh_api with its retry condition cut (the shape before this rule) makes ONE attempt
    on a lost SYN, so the first test's call fails -- the test can tell the two apart."""
    old = SUP.replace('[ "${try}" -lt 2 ] || break', "false || break")
    assert old != SUP, "the retry condition moved -- re-aim this must-fire"
    rc, _, _, n = _gh_api(["28 0.000000 -", '0 0.040000 {"encoded_jit_config":"J"}'], old)
    assert (rc, n) == (28, 1)
