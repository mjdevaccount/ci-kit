"""ci-pin-drift must-fire: lagging pin -> 1, current pin -> 0, nothing to compare -> 2.

The remote is a REAL git repo with real tags (`git ls-remote` against a path), not a mocked list.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from conftest import git, run_tool, write

from ci_kit import pin_drift

OLD = 1_600_000_000  # 2020-09-13: every fixture tag is long past any grace unless a test says otherwise


def _dated(repo: Path, when: int, *args: str) -> None:
    """git with committer (and so tagger) date `when` -- a lightweight tag's age is its commit's."""
    env = {**os.environ, "GIT_COMMITTER_DATE": f"{when} +0000", "GIT_AUTHOR_DATE": f"{when} +0000"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _remote(new_repo, *tags: str) -> Path:
    r = new_repo("ci-kit")
    write(r / "README.md", "x\n")
    git(r, "add", "-A")
    _dated(r, OLD, "commit", "-q", "-m", "init")
    for t in tags:
        git(r, "tag", t)
    return r


def _release(repo: Path, tag: str, age_h: float) -> None:
    """An ANNOTATED release tag made `age_h` hours ago (its tagger date is the release date)."""
    _dated(repo, int(time.time() - age_h * 3600), "tag", "-a", tag, "-m", tag)


def _consumer(tmp_path: Path, text: str, name: str = "uv.lock") -> Path:
    p = tmp_path / "consumer" / name
    write(p, text)
    return p


LOCK = 'source = { git = "https://github.com/example-org/ci-kit.git?tag=v1.1.0#abc" }\n'


def test_pins_in_reads_every_spelling_and_skips_moving_refs() -> None:
    text = ("a ci-kit@v1.1.0\n"
            "b ci-kit?tag=v1.2.3\n"
            "c ci-kit.git?tag=v2.0.10#sha\n"
            "d uses: example-org/ci-kit@v1\n"                 # moving major: not a pin
            "e uses: example-org/ci-kit@06e8cf2a9a55\n"       # sha: not a pin
            "f ci-kit@v1.1.0.dev1\n"                           # not exact semver
            "g uses: example-org/ci-kit/.github/workflows/doc-refs.yml@v1.4.0\n"  # reusable wf
            "h my-ci-kit@v0.1.0\n"                             # a different name
            "i ci-kit@v1.1.0-rc1\n")                           # pre-release: not a release pin
    assert pin_drift.pins_in(text, "ci-kit") == [(1, "v1.1.0"), (2, "v1.2.3"), (3, "v2.0.10"), (7, "v1.4.0")]


def test_pins_in_reads_a_release_asset_url() -> None:
    url = "https://github.com/example-org/ci-kit/releases/download/{}/ci_kit-1-py3-none-any.whl"
    text = (f'a "ci-kit @ {url.format("v0.1.1")}",\n'                 # pyproject PEP 508
            f'b ci-kit = {{ url = "{url.format("v0.2.0")}" }}\n'        # [tool.uv.sources] / uv.lock
            f'c "{url.format("v0.1.1-rc1")}"\n'                         # pre-release: not a pin
            'd https://github.com/example-org/my-ci-kit/releases/download/v9.9.9/x.whl\n')
    assert pin_drift.pins_in(text, "ci-kit") == [(1, "v0.1.1"), (2, "v0.2.0")]


def test_lagging_release_asset_pin_is_exit_1(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v0.1.0", "v0.1.1", "v0.2.0")
    lock = _consumer(tmp_path, 'source = { url = "https://github.com/example-org/ci-kit/releases/'
                               'download/v0.1.1/ci_kit-0.1.1-py3-none-any.whl" }\n')
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "behind ci-kit v0.2.0" in r.stdout and f"{lock}:1: v0.1.1" in r.stdout


def test_pin_naming_no_release_is_exit_1(new_repo, tmp_path: Path) -> None:
    # newer than the newest tag (typo / bump past a release) AND a hole between real tags
    rem = _remote(new_repo, "v1.0.0", "v1.1.0")
    for bad in ("v1.9.0", "v1.0.5"):
        f = _consumer(tmp_path, f"ci-kit@{bad}\nci-kit@v1.1.0\n", name=f"{bad}.yml")
        r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(rem))
        assert r.returncode == 1, (bad, r.stdout, r.stderr)
        assert "name no ci-kit release tag" in r.stdout and f"{f}:1: {bad}" in r.stdout


def test_unreadable_file_is_exit_2(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.1.0")
    f = tmp_path / "consumer" / "bin.lock"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"ci-kit@v1.1.0\n\xff\xfe\xfa\n")
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(rem))
    assert r.returncode == 2 and "could not read" in r.stderr


def test_lagging_pin_is_exit_1(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1", "v1.0.0", "v1.1.0", "v1.10.0", "v1.2.0")  # numeric, not lexical
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "behind ci-kit v1.10.0" in r.stdout and f"{lock}:1: v1.1.0" in r.stdout


def test_current_pin_is_exit_0(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1", "v1.0.0", "v1.1.0")
    lock = _consumer(tmp_path, LOCK)
    wf = _consumer(tmp_path, "      - uses: example-org/ci-kit@v1.1.0\n", name="ci.yml")
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--file", str(wf), "--remote", str(rem))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 pin(s), all at the newest ci-kit tag v1.1.0" in r.stdout


def test_one_lagging_file_among_current_ones_is_1(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.1.0", "v1.2.0")
    cur = _consumer(tmp_path, LOCK.replace("v1.1.0", "v1.2.0"))
    old = _consumer(tmp_path, "ci-kit@v1.1.0\n", name="ci.yml")
    r = run_tool("pin_drift", tmp_path, "--file", str(cur), "--file", str(old), "--remote", str(rem))
    assert r.returncode == 1
    assert f"{old}:1: v1.1.0" in r.stdout and str(cur) not in r.stdout


def test_no_pin_found_is_exit_2(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.1.0")
    f = _consumer(tmp_path, "uses: example-org/ci-kit@v1\n")
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(rem))
    assert r.returncode == 2 and "has verified nothing" in r.stderr


def test_missing_file_is_exit_2(tmp_path: Path) -> None:
    r = run_tool("pin_drift", tmp_path, "--file", str(tmp_path / "nope.lock"), "--remote", str(tmp_path))
    assert r.returncode == 2


def test_unreachable_remote_is_exit_2(tmp_path: Path) -> None:
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(tmp_path / "no_such_remote"),
                 "--name", "ci-kit")
    assert r.returncode == 2 and "could not look" in r.stderr


def test_remote_without_semver_tags_is_exit_2(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1", "latest")
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 2 and "no vX.Y.Z tag" in r.stderr


def test_name_is_derived_from_the_remote_or_given(new_repo, tmp_path: Path) -> None:
    for remote, want in (("https://github.com/o/ci-kit.git", "ci-kit"), ("https://github.com/o/ci-kit", "ci-kit"),
                         ("git@github.com:o/my-kit.git", "my-kit"), ("/tmp/kits/ci-kit/", "ci-kit")):
        assert pin_drift.name_of(remote) == want, remote
    # the pin's name need not match the remote's path: --name overrides it
    rem = _remote(new_repo, "v1.1.0")
    f = _consumer(tmp_path, "other-kit@v1.1.0" + chr(10), name="ci.yml")
    assert run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(rem)).returncode == 2
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(rem), "--name", "other-kit")
    assert r.returncode == 0, r.stdout + r.stderr


def test_pins_in_reads_a_pep508_index_pin() -> None:
    text = ('a "ci-kit==1.2.0",\n'                                   # plain exact pin
            'b "ci-kit[sql,dev]==1.3.0",\n'                          # with extras
            'c "ci_kit == 2.0.10"\n'                                 # PEP 503: _ equals -, spaces
            'd "CI.Kit==1.0.0"\n'                                    # any case, any separator
            'e "ci-kit>=1.2.0"\n'                                    # a range: not a pin
            'f "ci-kit==1.2.0rc1"\n'                                 # pre-release: not a pin
            'g "ci-kit==1.2.0.post1"\n'                              # post release: not a pin
            'h "my-ci-kit==9.9.9"\n'                                 # a different name
            'i "ci-kit==1.2.0+local"\n')                             # local version: not a pin
    assert pin_drift.pins_in(text, "ci-kit") == [(1, "v1.2.0"), (2, "v1.3.0"), (3, "v2.0.10"), (4, "v1.0.0")]


def test_lagging_index_pin_is_exit_1_and_current_is_0(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.0.0rc1", "v1.0.0", "v1.1.0")
    old = _consumer(tmp_path, 'dependencies = ["ci-kit[sql]==1.0.0"]\n', "old/pyproject.toml")
    r = run_tool("pin_drift", tmp_path, "--file", str(old), "--remote", str(rem))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "v1.0.0" in r.stdout and "v1.1.0" in r.stdout
    new = _consumer(tmp_path, 'dependencies = ["ci-kit[sql]==1.1.0"]\n', "new/pyproject.toml")
    r = run_tool("pin_drift", tmp_path, "--file", str(new), "--remote", str(rem))
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_prerelease_index_pin_alone_is_no_pin_exit_2(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.0.0")
    rc = _consumer(tmp_path, 'dependencies = ["ci-kit==1.1.0rc1"]\n', "pyproject.toml")
    r = run_tool("pin_drift", tmp_path, "--file", str(rc), "--remote", str(rem))
    assert r.returncode == 2, r.stdout + r.stderr


# ---- grace: a lag on a release younger than --grace-hours is PENDING (0), older is STALE (1) ----

def test_lag_on_a_fresh_release_is_pending_exit_0(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=2)            # Renovate has not got to it yet
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PENDING - 1 pin(s) behind ci-kit v1.2.0" in r.stdout and f"{lock}:1: v1.1.0 (oldest missing release 2.0h ago)" in r.stdout
    assert "OK -" not in r.stdout                # pending is said, never reported as clean


def test_lag_past_the_grace_still_fires(new_repo, tmp_path: Path) -> None:
    # the class this guard exists for: a bump nobody landed. Annotated tag, real tagger date.
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=50)
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "behind ci-kit v1.2.0" in r.stdout and "PENDING" not in r.stdout


def test_a_release_waiting_for_the_daily_kit_window_is_pending_must_not_fire(new_repo, tmp_path: Path) -> None:
    # v1.35.0: Renovate opens a kit bump only in its daily window (00:00-11:59 ET since 2026-11-20);
    # a release after it waits for the next one plus the queue's landing. 30h was red under the old
    # 24h default; under 48h it is pending.
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=30)
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 0 and "PENDING" in r.stdout, r.stdout + r.stderr


def test_grace_reads_the_oldest_missing_release_not_the_newest(new_repo, tmp_path: Path) -> None:
    # two releases behind: v1.2.0 is 3 days old, v1.3.0 an hour -- a fresh newest tag must not
    # hide a stale pin (a kit that releases daily would otherwise never fire).
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=72)
    _release(rem, "v1.3.0", age_h=1)
    old = _consumer(tmp_path, LOCK)                                   # v1.1.0 -> misses v1.2.0: stale
    near = _consumer(tmp_path, "ci-kit@v1.2.0\n", name="ci.yml")     # misses only v1.3.0: pending
    r = run_tool("pin_drift", tmp_path, "--file", str(old), "--file", str(near), "--remote", str(rem))
    assert r.returncode == 1, r.stdout + r.stderr
    assert f"{old}:1: v1.1.0" in r.stdout and f"{near}:1: v1.2.0 (oldest missing release 1.0h ago)" in r.stdout


def test_grace_zero_is_strict(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=1)
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem), "--grace-hours", "0")
    assert r.returncode == 1 and "behind ci-kit v1.2.0" in r.stdout


def test_a_phantom_pin_is_never_graced(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=1)
    f = _consumer(tmp_path, "ci-kit@v1.1.5\n", name="ci.yml")
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(rem))
    assert r.returncode == 1 and "name no ci-kit release tag" in r.stdout


def test_unreadable_release_date_gets_no_grace(new_repo, tmp_path: Path, monkeypatch, capsys) -> None:
    # unknown is not "young": a date the fetch cannot read must leave the lag red
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=1)
    lock = _consumer(tmp_path, LOCK)
    monkeypatch.setattr(pin_drift, "tag_dates", lambda remote, tags: {})
    rc = pin_drift.main(["--file", str(lock), "--remote", str(rem)])
    out = capsys.readouterr().out
    assert rc == 1 and "behind ci-kit v1.2.0" in out and "PENDING" not in out


def test_tag_dates_reads_annotated_and_lightweight(new_repo) -> None:
    rem = _remote(new_repo, "v1.0.0")                 # lightweight: its commit's date, OLD
    _release(rem, "v1.1.0", age_h=5)                  # annotated: its tagger date
    d = pin_drift.tag_dates(str(rem), ["v1.0.0", "v1.1.0"])
    assert d["v1.0.0"] == OLD
    assert abs((time.time() - d["v1.1.0"]) / 3600 - 5) < 0.1


def test_negative_grace_is_exit_2(new_repo, tmp_path: Path) -> None:
    rem = _remote(new_repo, "v1.1.0")
    r = run_tool("pin_drift", tmp_path, "--file", str(_consumer(tmp_path, LOCK)), "--remote", str(rem),
                 "--grace-hours", "-1")
    assert r.returncode == 2


def test_a_late_low_version_does_not_hide_a_stale_pin(new_repo, tmp_path: Path) -> None:
    # reviewer 591 F1: version order != date order (a consumer kit's v1.19.0 is dated AFTER its v1.20.0).
    # Pin v1.2.0 misses v1.3.0 (5 days old) and a backport v1.2.1 (1 hour): stale by DATE.
    rem = _remote(new_repo, "v1.2.0")
    _release(rem, "v1.3.0", age_h=120)
    _release(rem, "v1.2.1", age_h=1)
    f = _consumer(tmp_path, "ci-kit@v1.2.0\n", name="ci.yml")
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(rem))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "PENDING" not in r.stdout and f"{f}:1: v1.2.0" in r.stdout


def test_a_remade_tag_does_not_reset_the_grace_of_an_older_one(new_repo, tmp_path: Path) -> None:
    # a tag deleted and re-made today must not make a pin that misses an OLD release look fresh
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=120)
    _release(rem, "v1.3.0", age_h=100)
    git(rem, "tag", "-d", "v1.2.0")
    _release(rem, "v1.2.0", age_h=0.1)       # re-made: its own date resets...
    lock = _consumer(tmp_path, LOCK)          # ...but v1.3.0 is still 100h old
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 1 and "PENDING" not in r.stdout, r.stdout + r.stderr


def test_a_future_dated_release_gets_no_grace(new_repo, tmp_path: Path) -> None:
    # reviewer 591 F2: a negative age is a clock we cannot trust, not a young release
    rem = _remote(new_repo, "v1.1.0")
    _release(rem, "v1.2.0", age_h=-720)
    lock = _consumer(tmp_path, LOCK)
    r = run_tool("pin_drift", tmp_path, "--file", str(lock), "--remote", str(rem))
    assert r.returncode == 1 and "PENDING" not in r.stdout, r.stdout + r.stderr


def test_tag_dates_on_an_unfetchable_remote_is_empty(tmp_path: Path, capsys) -> None:
    # the REAL fetch-failure branch, not a stub: no dates -> the caller grants no grace
    assert pin_drift.tag_dates(str(tmp_path / "no-such-remote"), ["v1.0.0"]) == {}
    assert "no grace applied" in capsys.readouterr().err


def test_pending_age_is_the_oldest_missing_release() -> None:
    tags, now = ["v1.0.0", "v1.1.0", "v1.2.0"], 1_000_000.0
    dates = {"v1.1.0": int(now - 3 * 3600), "v1.2.0": int(now - 5 * 3600)}   # out of order
    assert pin_drift.pending_age_h("v1.0.0", tags, dates, 24, now) == 5
    assert pin_drift.pending_age_h("v1.0.0", tags, dates, 4, now) is None      # v1.2.0 past grace
    assert pin_drift.pending_age_h("v1.0.0", tags, {"v1.2.0": dates["v1.2.0"]}, 24, now) is None


# --- a remote read is tried REMOTE_TRIES times, each bounded (v1.47.0) ---------------------------
class _Answer:
    def __init__(self, returncode: int, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _scripted(*steps):
    """A stand-in for subprocess.run that plays `steps` in order and records every call."""
    calls: list[dict] = []
    todo = list(steps)

    def run(argv, **kw):
        calls.append({"argv": argv, **kw})
        step = todo.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step
    return run, calls


_STALL = subprocess.TimeoutExpired(cmd="git", timeout=pin_drift.REMOTE_TRY_S)


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch) -> None:
    """In-process tries do not wait between themselves (the pause is asserted where it matters)."""
    monkeypatch.setattr(pin_drift, "_sleep", lambda s: None)
_TAGS = b"aaaa\trefs/tags/v1.0.0\nbbbb\trefs/tags/v1.1.0\n"


def test_a_stalled_read_is_tried_again_and_the_recovery_is_seen_must_fire(capsys) -> None:
    run, calls = _scripted(_STALL, _Answer(0, _TAGS))
    r, why = pin_drift.read_remote(["git", "ls-remote", "x"], "git ls-remote x", run)
    assert r is not None and r.stdout == _TAGS and why == ""
    assert len(calls) == 2 and all(c["timeout"] == pin_drift.REMOTE_TRY_S for c in calls)
    io = capsys.readouterr()
    assert "try 1/3 failed (no answer in 40s)" in io.err
    assert io.out.startswith("::warning::ci-pin-drift: git ls-remote x answered on try 2/3")


def test_a_read_that_answers_first_time_is_one_call_and_silent_must_not_fire(capsys) -> None:
    run, calls = _scripted(_Answer(0, _TAGS))
    r, _ = pin_drift.read_remote(["git", "ls-remote", "x"], "git ls-remote x", run)
    assert r is not None and len(calls) == 1
    io = capsys.readouterr()
    assert io.out == "" and io.err == ""


def test_three_failures_are_none_with_the_last_reason_must_fire(capsys) -> None:
    run, calls = _scripted(_STALL, _Answer(128, stderr=b"fatal: early\n"), _Answer(128, stderr=b"x\nfatal: last\n"))
    r, why = pin_drift.read_remote(["git", "ls-remote", "x"], "git ls-remote x", run)
    assert r is None and why == "fatal: last" and len(calls) == pin_drift.REMOTE_TRIES
    err = capsys.readouterr().err
    assert "try 2/3 failed (fatal: early)" in err and "try 3/3 failed (fatal: last)" in err


def test_the_tries_fit_inside_the_old_single_limit() -> None:
    # the fix is a faster failure and a second look, never a longer wait
    assert pin_drift.REMOTE_TRIES * pin_drift.REMOTE_TRY_S <= 120 and pin_drift.REMOTE_TRIES >= 2


def test_a_stall_then_an_answer_is_still_a_verdict_must_not_fire(new_repo, tmp_path: Path, monkeypatch) -> None:
    # through release_tags against a REAL remote: only the first call is made to stall
    remote = _remote(new_repo, "v1.0.0", "v1.1.0")
    real, seen = subprocess.run, []

    def run(argv, **kw):
        seen.append(argv)
        if len(seen) == 1:
            raise _STALL
        return real(argv, **kw)
    monkeypatch.setattr(pin_drift.subprocess, "run", run)
    assert pin_drift.release_tags(str(remote)) == ["v1.0.0", "v1.1.0"]
    assert len(seen) == 2


def test_a_missing_git_is_not_retried(monkeypatch, capsys) -> None:
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        raise FileNotFoundError("git")
    monkeypatch.setattr(pin_drift.subprocess, "run", run)
    try:
        pin_drift.release_tags("anything")
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("a git that is not there must be exit 2")
    assert len(calls) == 1 and "could not run git ls-remote" in capsys.readouterr().err


def test_the_ssh_route_ends_a_stalled_connection() -> None:
    # read from the script itself (the route tests need bash + ssh-agent): the options a stalled
    # peer is cut by must stay on the one command every routed git call uses
    text = (Path(pin_drift.__file__).parent / "git_ssh.sh").read_text(encoding="utf-8")
    (line,) = [ln for ln in text.splitlines() if ln.strip().startswith('export GIT_SSH_COMMAND="ssh ')]
    for opt in ("ConnectTimeout=20", "ServerAliveInterval=15", "ServerAliveCountMax=3", "BatchMode=yes"):
        assert f"-o {opt}" in line, opt


def test_tries_are_spaced_and_the_first_is_not_delayed(monkeypatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(pin_drift, "_sleep", waits.append)
    run, _ = _scripted(_Answer(1, stderr=b"fatal: a\n"), _Answer(1, stderr=b"fatal: b\n"), _Answer(0, _TAGS))
    assert pin_drift.read_remote(["git", "x"], "x", run)[0] is not None
    assert waits == [pin_drift.REMOTE_PAUSE_S] * 2


def test_three_failed_reads_say_why_and_how_many_must_fire(monkeypatch, capsys) -> None:
    def run(argv, **kw):
        return _Answer(128, stderr=b"fatal: the last reason\n")
    monkeypatch.setattr(pin_drift.subprocess, "run", run)
    try:
        pin_drift.release_tags("anything")
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("three failed reads must be exit 2")
    assert "failed 3 time(s) (fatal: the last reason) -- exit 2, could not look" in capsys.readouterr().err


def test_a_date_fetch_killed_mid_transfer_does_not_poison_the_next_try_must_fire(new_repo, monkeypatch) -> None:
    """A fetch killed at its limit leaves `shallow.lock` in its repo; git then refuses every later
    fetch into it. The stand-in does exactly that to the FIRST fetch (lock written, then the
    timeout), and every other call is real git against a real remote."""
    remote = _remote(new_repo, "v1.0.0", "v1.1.0")
    real, fetches = subprocess.run, []

    def run(argv, **kw):
        if "fetch" in argv:
            fetches.append(argv[2])
            if len(fetches) == 1:
                (Path(argv[2]) / "shallow.lock").write_text("")
                raise _STALL
        return real(argv, **kw)
    monkeypatch.setattr(pin_drift.subprocess, "run", run)
    dates = pin_drift.tag_dates(str(remote), ["v1.0.0", "v1.1.0"])
    assert set(dates) == {"v1.0.0", "v1.1.0"} and all(v > 0 for v in dates.values())
    assert len(fetches) == 2 and fetches[0] != fetches[1], "the retry reused the killed try's repo"


# ---- --package: a workspace releasing each package on its own `<pkg>-vX.Y.Z` tag (v1.108.0) ----

def test_pins_in_reads_only_this_packages_tags() -> None:
    text = ('a uvx --from "git+https://github.com/example-org/groundwork@host-kit-v0.2.0#subdirectory=x"\n'
            "b groundwork.git?tag=host-kit-v0.1.5#abc\n"
            "c groundwork/releases/download/host-kit-v0.3.0/host_kit-0.3.0-py3-none-any.whl\n"
            "d groundwork@platform-kit-v0.37.0\n"          # another package's line: not this one's pin
            "e groundwork@v1.0.0\n"                        # the plain shape: not a package pin
            "f groundwork@host-kit-v0.2.0-rc1\n"           # pre-release
            "g host-kit==0.2.0\n")                         # an index pin: not read in this mode
    assert pin_drift.pins_in(text, "groundwork", "host-kit") == [(1, "host-kit-v0.2.0"), (2, "host-kit-v0.1.5"),
                                                                  (3, "host-kit-v0.3.0")]
    assert pin_drift.pins_in(text, "groundwork") == [(5, "v1.0.0")]   # the plain mode never reads a package tag


def _workspace(new_repo, *tags: str) -> Path:
    r = new_repo("groundwork")
    write(r / "README.md", "x\n")
    git(r, "add", "-A")
    _dated(r, OLD, "commit", "-q", "-m", "init")
    for t in tags:
        git(r, "tag", t)
    return r


WS_TAGS = ("host-kit-v0.1.0", "host-kit-v0.2.0", "platform-kit-v9.0.0", "v5.0.0")


def test_a_lagging_package_pin_is_exit_1_must_fire(new_repo, tmp_path: Path) -> None:
    remote = _workspace(new_repo, *WS_TAGS)
    f = _consumer(tmp_path, "run: uvx --from git+https://x/groundwork@host-kit-v0.1.0#sub\n", "ci.yml")
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(remote), "--package", "host-kit")
    assert r.returncode == 1, r.stdout + r.stderr
    assert ":1: host-kit-v0.1.0" in r.stdout and "behind groundwork host-kit host-kit-v0.2.0" in r.stdout


def test_a_current_package_pin_is_exit_0_whatever_other_packages_released_must_not_fire(
        new_repo, tmp_path: Path) -> None:
    remote = _workspace(new_repo, *WS_TAGS)
    f = _consumer(tmp_path, "run: uvx --from git+https://x/groundwork@host-kit-v0.2.0#sub\n", "ci.yml")
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(remote), "--package", "host-kit")
    assert r.returncode == 0, r.stdout + r.stderr  # platform-kit-v9.0.0 and v5.0.0 are other release lines, never this pin's lag


def test_a_package_with_no_release_tag_is_exit_2(new_repo, tmp_path: Path) -> None:
    remote = _workspace(new_repo, "platform-kit-v9.0.0", "v5.0.0")
    f = _consumer(tmp_path, "groundwork@host-kit-v0.2.0\n", "ci.yml")
    r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(remote), "--package", "host-kit")
    assert r.returncode == 2 and "no host-kit-vX.Y.Z tag" in r.stderr


def test_a_package_name_that_is_not_one_is_exit_2(new_repo, tmp_path: Path) -> None:
    remote = _workspace(new_repo, *WS_TAGS)
    f = _consumer(tmp_path, "groundwork@host-kit-v0.2.0\n", "ci.yml")
    for bad in ("Host_Kit", "host-kit-v", "-x", "a b"):
        r = run_tool("pin_drift", tmp_path, "--file", str(f), "--remote", str(remote), f"--package={bad}")
        assert r.returncode == 2 and "not a package name" in r.stderr, bad
