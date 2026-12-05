"""queue-drift (ci_kit/queue_drift.py): the queue's `required-checks` copy vs branch protection.

Must-fire both directions: a copy missing a required context ends the pass RED naming it (the
2026-11-30 shape: scraper-repo's copy lacked `doc-refs / lint`, `dup-code / lint` and
`gitleaks (secret scan) / scan`); a copy in step is one quiet line; an unreadable protection
summary is UNCHECKED, never clean and never red; `required-checks: ''` reads nothing at all.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from ci_kit import pr_autoupdate, pr_queue, queue_drift
from ci_kit.queue_drift import check as real_check

SCRAPER = ["build-test", "dup-code / lint", "gitleaks (secret scan) / scan", "doc-refs / lint"]


def _done(body: object) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["gh"], 0, json.dumps(body), "")


def _reader(contexts: list[str] | None, rules: list | None = None, branch: str = "main", fail: str = ""):
    calls: list[str] = []

    def read(*args: str) -> subprocess.CompletedProcess[str]:
        path = args[1]
        calls.append(path)
        if fail and fail in path:
            raise subprocess.CalledProcessError(1, ["gh", *args[:2]], "", "HTTP 403")
        if path == "repos/o/r":
            return _done({"default_branch": branch})
        if path == f"repos/o/r/branches/{branch}":
            prot = {} if contexts is None else {"required_status_checks": {"contexts": contexts}}
            return _done({"name": branch, "protection": prot})
        if path == f"repos/o/r/rules/branches/{branch}?per_page=100":
            return _done(rules if rules is not None else [])
        raise AssertionError(f"unexpected read {path}")
    read.calls = calls  # type: ignore[attr-defined]
    return read


def test_a_copy_missing_required_contexts_is_red_and_named(capsys) -> None:
    line, red = real_check("o/r", ("build-test",), _reader(SCRAPER))
    assert red
    for ctx in SCRAPER[1:]:
        assert repr(ctx) in line
    assert "::error" in capsys.readouterr().out


def test_an_extra_context_is_drift_too() -> None:
    line, red = real_check("o/r", (*SCRAPER, "retired-job"), _reader(SCRAPER))
    assert red and "extra ['retired-job']" in line and "missing []" in line


def test_a_copy_in_step_is_quiet_and_queue_position_is_exempt_both_ways(capsys) -> None:
    line, red = real_check("o/r", tuple(SCRAPER), _reader([*SCRAPER, queue_drift.QUEUE_CONTEXT]))
    assert not red and "in step" in line
    line, red = real_check("o/r", (*SCRAPER, queue_drift.QUEUE_CONTEXT), _reader(SCRAPER))
    assert not red
    assert "::error" not in capsys.readouterr().out


def test_a_ruleset_required_check_counts_as_protection() -> None:
    rules = [{"type": "pull_request", "parameters": {}},
             {"type": "required_status_checks",
              "parameters": {"required_status_checks": [{"context": "review gate", "integration_id": 1}]}}]
    line, red = real_check("o/r", tuple(SCRAPER), _reader(SCRAPER, rules))
    assert red and "missing ['review gate']" in line
    assert not real_check("o/r", (*SCRAPER, "review gate"), _reader(SCRAPER, rules))[1]


@pytest.mark.parametrize("params", ["x", None, {"required_status_checks": "x"}])
def test_a_malformed_required_checks_rule_is_unchecked_never_a_crash(params) -> None:
    rules = [{"type": "required_status_checks", "parameters": params}]
    line, red = real_check("o/r", tuple(SCRAPER), _reader(SCRAPER, rules))
    assert not red and "UNCHECKED" in line


def test_the_default_branch_is_read_not_assumed() -> None:
    read = _reader(["unit"], branch="master")
    line, red = real_check("o/r", ("unit",), read)
    assert not red and "master" in line
    assert "repos/o/r/branches/master" in read.calls


@pytest.mark.parametrize("why", ["no-summary", "branch-refused", "rules-refused", "repo-refused"])
def test_unreadable_protection_is_unchecked_never_clean_never_red(capsys, why) -> None:
    read = {"no-summary": _reader(None),
            "branch-refused": _reader(SCRAPER, fail="/branches/"),
            "rules-refused": _reader(SCRAPER, fail="/rules/"),
            "repo-refused": _reader(SCRAPER, fail="repos/o/r")}[why]
    line, red = real_check("o/r", ("build-test",), read)
    assert not red and "UNCHECKED" in line and "in step" not in line
    assert "::warning" in capsys.readouterr().out


def test_every_check_mode_reads_nothing() -> None:
    read = _reader(SCRAPER)
    assert real_check("o/r", (), read) == ("", False)
    assert read.calls == []


def _main(monkeypatch, required: str, read) -> int:
    monkeypatch.setattr(queue_drift, "check", real_check)
    monkeypatch.setattr(pr_autoupdate, "_gh_read", read)
    monkeypatch.setattr(pr_autoupdate, "run", lambda repo, summary, relock, opts, *a: 0)
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", required)
    for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "CI_KIT_TRAIN_TESTS"):
        monkeypatch.delenv(k, raising=False)
    return pr_autoupdate.main(["--repo", "o/r"])


def test_main_ends_a_drifted_pass_red_and_an_in_step_one_green(monkeypatch, capsys) -> None:
    assert _main(monkeypatch, "build-test", _reader(SCRAPER)) == 1
    assert "DRIFTED" in capsys.readouterr().out
    assert _main(monkeypatch, ",".join(SCRAPER), _reader(SCRAPER)) == 0
    assert "in step" in capsys.readouterr().out
    # a matrix context's comma is part of its name (check_names, v1.79.1): listed, in step
    mx = ["pytest (ubuntu-latest, 3.12)", "lint"]
    assert _main(monkeypatch, ",".join(mx), _reader(mx)) == 0


# ---- `required-checks: auto` (v1.113.0): no copy, read from protection every run

def test_auto_reads_protection_sorted_and_drops_queue_position() -> None:
    read = _reader([*SCRAPER, queue_drift.QUEUE_CONTEXT])
    names, line, unread = queue_drift.resolve(" AUTO ", "o/r", read)
    assert not unread and names == tuple(sorted(SCRAPER))
    assert "auto" in line and "main" in line and str(len(SCRAPER)) in line
    assert "repos/o/r/branches/main" in read.calls


def test_auto_adds_a_ruleset_required_check_and_reads_the_named_base() -> None:
    rules = [{"type": "required_status_checks",
              "parameters": {"required_status_checks": [{"context": "review gate"}]}}]
    read = _reader(SCRAPER, rules, branch="release")
    names, _, unread = queue_drift.resolve("auto", "o/r", read, "release")
    assert not unread and "review gate" in names and set(SCRAPER) <= set(names)
    assert "repos/o/r" not in read.calls  # an explicit base is not re-read from the repo


def test_a_newly_required_check_is_in_the_auto_list_on_the_next_run() -> None:
    """The 2026-12-04 shape: protection gains a context no caller lists. A copy drifts (red);
    `auto` carries it with no edit."""
    grown = [*SCRAPER, "unlocked-installs / lint"]
    assert real_check("o/r", tuple(SCRAPER), _reader(grown))[1]
    names, _, unread = queue_drift.resolve("auto", "o/r", _reader(grown))
    assert not unread and "unlocked-installs / lint" in names


@pytest.mark.parametrize("why", ["no-summary", "branch-refused", "rules-refused", "repo-refused", "bad-rule"])
def test_auto_with_protection_unread_is_did_not_look_never_every_check(capsys, why) -> None:
    read = {"no-summary": _reader(None),
            "branch-refused": _reader(SCRAPER, fail="/branches/"),
            "rules-refused": _reader(SCRAPER, fail="/rules/"),
            "repo-refused": _reader(SCRAPER, fail="repos/o/r"),
            "bad-rule": _reader(SCRAPER, [{"type": "required_status_checks", "parameters": None}])}[why]
    names, line, unread = queue_drift.resolve("auto", "o/r", read)
    assert unread and names == () and "could not read" in line
    assert "::error" in capsys.readouterr().out


def test_auto_on_a_protection_requiring_nothing_is_every_check_with_a_warning(capsys) -> None:
    names, _, unread = queue_drift.resolve("auto", "o/r", _reader([]))
    assert not unread and names == ()
    assert "::warning" in capsys.readouterr().out


@pytest.mark.parametrize("raw", ["", "build-test,doc-refs / lint", "pytest (ubuntu-latest, 3.12),lint"])
def test_an_explicit_list_reads_nothing_and_parses_as_before(raw) -> None:
    read = _reader(SCRAPER)
    names, line, unread = queue_drift.resolve(raw, "o/r", read)
    assert names == pr_queue.check_names(raw) and line == "" and not unread
    assert read.calls == []


def test_main_auto_runs_with_protections_list_and_never_reports_drift(monkeypatch, capsys) -> None:
    seen: list = []
    monkeypatch.setattr(pr_autoupdate, "run", lambda repo, summary, relock, opts, *a: seen.append(opts) or 0)
    read = _reader(SCRAPER, branch="master")  # the DEFAULT branch is looked up, never assumed main
    monkeypatch.setattr(pr_autoupdate, "_gh_read", read)
    monkeypatch.setattr(queue_drift, "check", lambda *a: pytest.fail("auto has no copy to compare"))
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", "auto")
    for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "CI_KIT_TRAIN_TESTS"):
        monkeypatch.delenv(k, raising=False)
    assert pr_autoupdate.main(["--repo", "o/r"]) == 0
    assert seen and seen[0].required == tuple(sorted(SCRAPER))
    out = capsys.readouterr().out
    assert "required-checks: auto" in out and "DRIFTED" not in out
    assert "repos/o/r" in read.calls and "repos/o/r/branches/master" in read.calls


def test_main_auto_unread_exits_2_and_updates_nothing(monkeypatch, capsys, tmp_path) -> None:
    out_file = tmp_path / "out"
    monkeypatch.setattr(pr_autoupdate, "run", lambda *a: pytest.fail("the queue ran with no list"))
    monkeypatch.setattr(pr_autoupdate, "_gh_read", _reader(SCRAPER, fail="/branches/"))
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", "auto")
    monkeypatch.setenv("CI_KIT_TRAIN_TESTS", "build-test")  # must not add a train-tests refusal
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert pr_autoupdate.main(["--repo", "o/r"]) == 2
    out = capsys.readouterr().out
    assert "DID NOT FINISH" in out and "could not read" in out and "train-tests refused" not in out
    assert "relock=[]" in out_file.read_text() and "heal=[]" in out_file.read_text()


def test_merge_train_auto_reads_its_base_and_unread_exits_2(monkeypatch) -> None:
    from ci_kit.merge_train import cli
    seen: list = []
    monkeypatch.setattr(cli, "run", lambda o, p: seen.append((o, p)) or 0)
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", "auto")
    for k in ("GITHUB_STEP_SUMMARY", "CI_KIT_TRAIN_TESTS"):
        monkeypatch.delenv(k, raising=False)
    read = _reader(SCRAPER, branch="trunk")
    monkeypatch.setattr(cli, "_gh_read", read)
    assert cli.main(["--repo", "o/r", "--base", "trunk", "--dry-run"]) == 0
    o, p = seen[0]
    assert o.required == tuple(sorted(SCRAPER)) and any("auto" in s for s in p.summary)
    # --base is READ, never the default branch looked up in its place (review: a dropped base passed)
    assert "repos/o/r" not in read.calls and "repos/o/r/branches/trunk" in read.calls
    monkeypatch.setattr(cli, "_gh_read", _reader(None, branch="trunk"))
    monkeypatch.setattr(cli, "run", lambda *a: pytest.fail("the train ran with no list"))
    assert cli.main(["--repo", "o/r", "--base", "trunk", "--dry-run"]) == 2
