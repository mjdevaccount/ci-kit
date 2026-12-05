"""What the supervisor's DECISION PATH (lock -> first start, <prefix>runner_decide_seconds) may spend.

A consumer's traced tick (2026-12-05, 16 pools on 12 repositories, a loaded host) reached its first
start at 51 s against a 50 s bar (CIRunnerDecideSlow): 787 jq forks, 280 of them open_runs re-parsing
lists memo_get had already read; 10.2 s in ONE guest exec, the work-folder sweep's `rm -rf`; and five
serial guest execs for facts a single exec could print. Each rule is held both ways here, on the
PACKAGED scripts, in real bash (and jq):

  open_runs       parses a repository's lists ONCE a tick: N calls fork exactly the jq of one, and
                  with the cache off (OPEN_CACHE=0, the shape before) they fork N times as many.
                  A call that could not read is not kept: the next one reads again.
  the sweep       RENAMES a dead work folder into the trash and leaves a live one; it deletes
                  nothing in line. maint_disk empties the trash and says what is left.

A missing bash or jq FAILS in CI (`$CI` set) and skips only on a workstation without them.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from _supervisor_sh import bash_path, sh_function

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")
LIB = SH_DIR / "runs.sh"
_R = "/repos/o/r/actions/runs"


def _bash() -> str:
    if shutil.which("jq") is None:
        if os.environ.get("CI"):
            pytest.fail("jq must be on PATH: a supervisor cannot run without it")
        pytest.skip("jq not on PATH (workstation)")
    return bash_path()


def _sh(body: str, env: dict[str, str] | None = None) -> str:
    """runs.sh sourced; every jq the library forks is counted in $JQLOG (a file: open_runs' callees
    run in $( ) subshells, where a variable would not survive)."""
    script = (
        "set -uo pipefail\n"
        'JQLOG=$(mktemp)\njq() { echo x >> "${JQLOG}"; command jq "$@" | tr -d \'\\r\'; }\n'
        f". {shlex.quote(LIB.as_posix())}\nOWNER=o\n" + body
    )
    return subprocess.run([_bash(), "-c", script], capture_output=True, text=True, check=True, env={**os.environ, **(env or {})}).stdout


# every open status's list holds one run; the unfiltered newest page is empty. FAILS=<n>: the first
# n reads of ?status=pending fail (a counter in a file: gh_get runs in a $( ))
_GH = r"""
FAILF=$(mktemp); echo 0 > "${FAILF}"
gh_get() {
  case "$1" in
    *status=pending*) local k; k=$(cat "${FAILF}"); echo $((k + 1)) > "${FAILF}"
                      [ "${k}" -lt "${FAILS:-0}" ] && return 1 ;;
  esac
  case "$1" in
    *status=*) local s="${1#*status=}" i; s="${s%%&*}"
               case "${s}" in queued) i=1 ;; in_progress) i=2 ;; pending) i=3 ;; waiting) i=4 ;; *) i=5 ;; esac
               printf '{"total_count":1,"workflow_runs":[{"id":%d,"status":"%s","created_at":"2026-01-01T00:00:00Z"}]}' \
                 "${i}" "${s}" ;;
    *) printf '{"workflow_runs":[]}' ;;
  esac
}
"""
_SHOW = (
    'echo "rc=$rc q=$(command jq -c "[.workflow_runs[].id]" <<<"$queued_runs" | tr -d \'\\r\')'
    ' a=$(command jq -c "[.workflow_runs[].id]" <<<"$active_runs" | tr -d \'\\r\') lag=$LAG unread=$UNREAD"\n'
)


def _open(calls: int, env: dict[str, str] | None = None) -> tuple[list[str], int]:
    """(each call's view, jq forks across all calls) of `calls` open_runs of one repository."""
    out = _sh(_GH + ("open_runs r; rc=$?\n" + _SHOW) * calls + 'echo "jq $(wc -l < "${JQLOG}")"\n', env).split("\n")
    out = [line for line in out if line]
    return out[:-1], int(out[-1].split()[1])


def test_sibling_pools_share_one_parse():
    views, forks = _open(3)
    one_views, one = _open(1)
    assert views == one_views * 3, "a cached answer differs from the parse it kept"
    assert one_views[0].startswith("rc=0 q=[1,3,4,5] a=[2] ")
    assert forks == one


def test_must_fire_without_the_cache_every_call_reparses():
    """MUST-FIRE: OPEN_CACHE=0 (the shape before) forks 3x the jq for 3 calls -- the count above can
    tell the two apart, and the answers are the same either way."""
    views, forks = _open(3, {"OPEN_CACHE": "0"})
    one_views, one = _open(1)
    assert views == one_views * 3
    # recent_merge keeps its own slim parse (RECENT_SLIM), so a re-parse is one jq short of the first
    assert forks > 2 * one


def test_a_call_that_could_not_read_is_not_kept():
    """A failed list (rc 1) is retried by the next call, as before the cache: the second call reads
    pending again, succeeds, and is the one kept."""
    views, _ = _open(3, {"FAILS": "1"})
    assert views[0].startswith("rc=1 ")
    assert views[1].startswith("rc=0 ") and views[2] == views[1]
    assert views[0].split()[1] == "q=[1,4,5]" and views[1].split()[1] == "q=[1,3,4,5]"  # pending = 3


# ---- the sweep and its trash -----------------------------------------------------------------


def _sweep_block() -> str:
    m = re.search(r'^WORK_TRASH="\$\{WORK_ROOT\}/\.trash"\nif \[ "\$\{ISOLATION\}" = socket \]; then\n.*?\nfi$', SUP, re.M | re.S)
    assert m is not None, "the sweep block moved -- re-aim this test"
    return m.group(0)


def _vm(tmp: str) -> str:
    """A fake VM on this host: `guest` runs the command here, `docker ps` lists pool-live only."""
    stub = Path(tmp) / "bin"
    stub.mkdir()
    (stub / "docker").write_text("#!/bin/sh\necho pool-live\n", newline="\n")
    (stub / "docker").chmod(0o755)
    # a drive path (C:/...) would split on its colon in PATH: cygpath where there is one (Git Bash)
    q = shlex.quote(stub.as_posix())
    return "\n".join(
        [
            f'PATH="$(cygpath -u {q} 2>/dev/null || echo {q}):$PATH"',
            'guest() { shift; "$@"; }',
            'isnum() { [[ "$1" =~ ^[0-9]+$ ]]; }',
            'emit() { echo "EMIT $1"; }',
            f'ISOLATION=socket; WORK_ROOT="{Path(tmp).as_posix()}/w"; PREFIX=pool-; MP=ci_',
            "",
        ]
    )


def _run_file(body: str, check: bool) -> str:
    """Run `body` from a script file: a long `bash -c` argument is re-quoted on its way through
    Windows' CreateProcess and arrives mangled."""
    fd, path = tempfile.mkstemp(suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
        return subprocess.run([_bash(), path], capture_output=True, text=True, check=check).stdout
    finally:
        os.unlink(path)


def _tree(tmp: str) -> Path:
    w = Path(tmp) / "w"
    for d in ("pool-live", "pool-dead-1", "pool-dead-2", "other"):
        (w / d / "_work").mkdir(parents=True)
        (w / d / "_work" / "f").write_text("x")
    return w


def test_the_sweep_moves_dead_folders_to_the_trash_and_keeps_the_live_one():
    with tempfile.TemporaryDirectory() as tmp:
        w = _tree(tmp)
        _run_file("set -uo pipefail\n" + _vm(tmp) + _sweep_block() + "\n", check=True)
        assert sorted(p.name for p in w.iterdir()) == [".trash", "other", "pool-live"]
        trash = sorted(p.name.split(".")[0] for p in (w / ".trash").iterdir())
        assert trash == ["pool-dead-1", "pool-dead-2"]
        assert all((p / "_work" / "f").exists() for p in (w / ".trash").iterdir()), "deleted in line"


def test_maint_disk_empties_the_trash_and_says_what_is_left():
    with tempfile.TemporaryDirectory() as tmp:
        w = _tree(tmp)
        body = (
            "set -uo pipefail\n"
            + _vm(tmp)
            + _sweep_block()
            + "\n"
            # every other guest exec in maint_disk fails: only the trash purge answers
            + 'guest() { shift; case "$*" in *"-exec rm -rf"*) "$@" ;; *) return 2 ;; esac; }\n'
            + sh_function("maint_disk", SUP).replace("maint_disk() {", "md() {", 1)
            + '\nSTATE=$(mktemp -d); REG_ID=""; STRAY_JQ="."; L_KEEP=k; md\n'
        )
        # every other step's miss is its own business (its gauge absent): the run's rc is not ours
        out = _run_file(body, check=False)
        assert "EMIT ci_runner_vm_workdir_trash_left 0" in out.split("\n")
        assert list((w / ".trash").iterdir()) == []
        assert (w / "pool-live" / "_work" / "f").exists()
