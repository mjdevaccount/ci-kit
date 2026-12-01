"""queue-drift (ci_kit/queue_drift.py): the queue's `required-checks` copy vs branch protection.

Must-fire both directions: a copy missing a required context ends the pass RED naming it (the
2026-11-30 shape: TradingEdge.Scraper's copy lacked `doc-refs / lint`, `dup-code / lint` and
`gitleaks (secret scan) / scan`); a copy in step is one quiet line; an unreadable protection
summary is UNCHECKED, never clean and never red; `required-checks: ''` reads nothing at all.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from ci_kit import pr_autoupdate, queue_drift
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
