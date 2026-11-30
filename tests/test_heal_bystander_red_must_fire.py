"""A HEAL'S RED BELONGS TO THE PR IT HEALS (v1.74.1, ci_kit/pr_ladder.py bystander_rc).

Measured on a consumer 2026-11-30: pass run 46363219913 was started by #3374's `pull_request_target`,
healed #3373, tier 3 could not start (bubblewrap, no user namespaces), the page was published -- and
the report job exited 1, so untouched #3374 wore a red `heal (3373, ...) / report (tier 4)` check and
read as broken. Each test fails in one direction: a bystander's run with the alarm delivered is
green; the healed PR's own run, a run with no PR, an undelivered page and a failed record stay red.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from ci_kit import pr_ladder

H1 = "a" * 40
ROOT = Path(__file__).resolve().parents[1]
NO_USERNS = "bubblewrap cannot build a sandbox on this runner (exit 1): No permissions to create new namespace"


class _Done:
    def __init__(self, rc: int = 0) -> None:
        self.returncode, self.stdout, self.stderr = rc, "", "" if rc == 0 else "boom"


def _main(monkeypatch, *, event_pr: str | None, page_says: str = "published (200)", comment_rc: int = 0,
          fix: str = "failed", fix_why: str = f"KIND=cannot-start: {NO_USERNS}", paged_before: bool = False,
          record: list[str] | None = None) -> int:
    from ci_kit import ntfy, pr_heal
    record = [] if record is None else record  # the comments this run posts; a re-run reads them back
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    if event_pr is None:
        monkeypatch.delenv(pr_ladder.EVENT_PR_ENV, raising=False)
    else:
        monkeypatch.setenv(pr_ladder.EVENT_PR_ENV, event_pr)
    monkeypatch.setattr(pr_heal, "write",
                        lambda *a, input_text=None: (record.append(input_text or ""), _Done(comment_rc))[1])
    prior = [pr_ladder.PAGED.format(head=H1, why="cannot-start") + pr_ladder.DELIVERED.format(head=H1)] \
        if paged_before else list(record)
    monkeypatch.setattr(pr_heal, "comments_of", lambda r, n: prior)
    monkeypatch.setattr(ntfy, "page", lambda title, body, url: page_says)
    return pr_ladder.main(["report", "--repo", "o/r", "--pr", "3373", "--head", H1, "--go", "true",
                           "--plan-why", "eligible", "--regen", "nothing", "--claude", "true",
                           "--fix", fix, "--fix-why", fix_why])


# ---- must fire: the measured case goes green on the bystander

@pytest.mark.parametrize("why", [f"KIND=cannot-start: {NO_USERNS}", "KIND=error exit=1: boom"],
                         ids=["cannot-start", "failed"])
def test_a_bystanders_run_is_green_once_the_page_is_delivered(monkeypatch, capsys, why: str) -> None:
    assert _main(monkeypatch, event_pr="3374", fix_why=why) == 0
    out = capsys.readouterr().out
    assert "::warning::heal of #3373" in out and "#3374" in out


def test_already_paged_at_this_head_counts_as_delivered(monkeypatch) -> None:
    assert _main(monkeypatch, event_pr="3374", page_says="push FAILED: never called", paged_before=True) == 0


@pytest.mark.parametrize("first, again", [("published (200)", 0), ("push FAILED: timeout", 1)],
                         ids=["delivered-then-rerun", "undelivered-then-rerun"])
def test_a_rerun_counts_only_a_published_page_as_delivered(monkeypatch, first: str, again: int) -> None:
    """Reviewer 946 (CONFIRMED): the PAGED marker is written on a FAILED push too (the once-per-head
    budget), so a re-run of a red bystander report read it as delivered and went green."""
    record: list[str] = []
    assert _main(monkeypatch, event_pr="3374", page_says=first, record=record) == again
    assert _main(monkeypatch, event_pr="3374", page_says="published (never called)", record=record) == again


def test_a_paged_marker_without_delivery_stays_red_on_a_bystander(monkeypatch) -> None:
    record = [pr_ladder.PAGED.format(head=H1, why="cannot-start") + "\nPaged: push FAILED: timeout."]
    assert _main(monkeypatch, event_pr="3374", record=record) == 1


# ---- must not fire: every other case keeps the red

def test_the_healed_prs_own_run_stays_red(monkeypatch) -> None:
    assert _main(monkeypatch, event_pr="3373") == 1


@pytest.mark.parametrize("ev", [None, ""], ids=["unset", "push-or-schedule"])
def test_a_run_with_no_pr_stays_red(monkeypatch, ev) -> None:
    assert _main(monkeypatch, event_pr=ev) == 1


@pytest.mark.parametrize("said", ["push FAILED: timeout", "NTFY_URL unset: NOT pushed"])
def test_an_undelivered_page_keeps_the_red_on_a_bystander(monkeypatch, said: str) -> None:
    assert _main(monkeypatch, event_pr="3374", page_says=said) == 1


def test_a_failed_record_comment_keeps_the_red_on_a_bystander(monkeypatch) -> None:
    assert _main(monkeypatch, event_pr="3374", comment_rc=1) == 1


def test_a_clean_heal_was_never_red(monkeypatch) -> None:
    for ev in (None, "3373", "3374"):
        assert pr_ladder.bystander_rc("pushed", 3373, ev or "", False) == 0


# ---- the workflow hands the event's PR to the report step

def test_pr_heal_wires_the_event_pr_to_the_report_step() -> None:
    text = (ROOT / ".github" / "workflows" / "pr-heal.yml").read_text(encoding="utf-8")
    assert f"{pr_ladder.EVENT_PR_ENV}: ${{{{ github.event.pull_request.number || '' }}}}" in text
