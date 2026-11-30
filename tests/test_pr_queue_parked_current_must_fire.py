"""A CURRENT parked PR red only from the queue's own cancels is the head, not skipped (v1.72.0).

Must fire both ways. The fixture is the live shape of trade-data #3367 at 2026-11-30 04:57Z
(`gh pr view 3367 --json statusCheckRollup`): up to date with main, labelled `queue:parked`,
`review gate` SUCCESS, `lint + doc checks` and `unit tests` CANCELLED by the scheduler's
preemption (run 46350412550), `image-pr-build` SKIPPED. Before, `pr_queue.blocked` skipped it
until main moved: the scheduler re-runs the head's parked runs at once, but a skipped PR is never
the head, and a non-head is re-run only when the pools have room.
"""
from __future__ import annotations

import ast
from pathlib import Path

from ci_kit import pr_queue, redclass

REQ = ("lint + doc checks", "unit tests", "review gate", "image-pr-build", "queue/position")
N = 3367


def _c(name: str, conclusion: str, started: str = "2026-11-30T04:50:45Z") -> dict:
    return {"__typename": "CheckRun", "name": name, "status": "COMPLETED", "conclusion": conclusion,
            "startedAt": started}


def _live_3367(**over: str) -> list[dict]:
    got = {"lint + doc checks": "CANCELLED", "unit tests": "CANCELLED", "review gate": "SUCCESS",
           "image-pr-build": "SKIPPED", **over}
    return [_c(n, c) for n, c in got.items()] + [
        {"__typename": "StatusContext", "context": "queue/position", "state": "PENDING"}]


def _pr(rollup: list[dict], merge: str = "BLOCKED", n: int = N) -> dict:
    return {"number": n, "mergeStateStatus": merge, "mergeable": "MERGEABLE", "baseRefName": "main",
            "isDraft": False, "isCrossRepository": False, "autoMergeRequest": {"enabledAt": "x"},
            "headRefName": f"claude/{n}", "labels": [{"name": "queue:parked"}], "statusCheckRollup": rollup}


def _blocked(prs: list[dict], parked: frozenset[int]) -> frozenset[int]:
    return pr_queue.blocked(prs, REQ, parked, "main", parked)


def test_the_live_3367_shape_is_the_head_must_fire() -> None:
    p = _pr(_live_3367())
    assert redclass.red_checks(p["statusCheckRollup"], REQ) == ["lint + doc checks", "unit tests"]
    assert redclass.cancelled_only(p["statusCheckRollup"], REQ)
    assert _blocked([p], frozenset({N})) == frozenset()
    later = _pr(_live_3367(**{"lint + doc checks": "SUCCESS", "unit tests": "SUCCESS"}), n=N + 3)
    assert pr_queue.head([p, later], _blocked([p, later], frozenset({N})))["number"] == N


def test_without_the_park_label_it_is_still_skipped_must_not_fire() -> None:
    # the label is the scheduler's own record that IT cancelled the run: a cancel it did not make
    # (a hand cancel, a timeout on an unparked PR) is pr_heal's to classify, not presumed ours
    p = _pr(_live_3367())
    assert pr_queue.blocked([p], REQ, frozenset(), "main", frozenset()) == frozenset({N})


def test_a_failure_still_blocks_a_parked_pr_must_not_fire() -> None:
    # `review gate` FAILURE (an alls-green over a cancelled review) is never presumed the queue's
    gate_red = _pr(_live_3367(**{"review gate": "FAILURE"}))
    assert not redclass.cancelled_only(gate_red["statusCheckRollup"], REQ)
    assert _blocked([gate_red], frozenset({N})) == frozenset({N})
    lint_red = _pr(_live_3367(**{"lint + doc checks": "FAILURE"}))
    assert _blocked([lint_red], frozenset({N})) == frozenset({N})


def test_the_newest_answer_per_name_decides_must_not_fire() -> None:
    # a re-run that FAILED after the cancel is red, whatever the older cancelled suite said
    rollup = _live_3367() + [_c("unit tests", "FAILURE", "2026-11-30T05:20:00Z")]
    assert _blocked([_pr(rollup)], frozenset({N})) == frozenset({N})
    # and a re-run that was cancelled after an older failure is cancelled_only
    rollup = _live_3367(**{"unit tests": "FAILURE"}) + [_c("unit tests", "CANCELLED", "2026-11-30T05:20:00Z")]
    assert _blocked([_pr(rollup)], frozenset({N})) == frozenset()


def test_dirty_stays_blocked_whatever_the_park_says() -> None:
    p = {**_pr(_live_3367()), "mergeStateStatus": "DIRTY"}
    assert _blocked([p], frozenset({N})) == frozenset({N})


def test_green_reds_none_is_unchanged() -> None:
    p = _pr(_live_3367(**{"lint + doc checks": "SUCCESS", "unit tests": "SUCCESS"}))
    assert redclass.cancelled_only(p["statusCheckRollup"], REQ)  # vacuous: no red at all
    assert _blocked([p], frozenset()) == frozenset()


def test_every_head_pr_autoupdate_computes_passes_the_parked_set() -> None:
    """Who calls it: both of pr_autoupdate's `pr_queue.blocked` calls (the hold's fallback and THE
    head) hand it the parked set as `parked` -- an exception nothing passes cannot fire."""
    tree = ast.parse(Path(pr_queue.__file__).with_name("pr_autoupdate.py").read_text(encoding="utf-8"))
    calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
             and c.func.attr == "blocked" and isinstance(c.func.value, ast.Name) and c.func.value.id == "pr_queue"]
    assert len(calls) == 2
    for c in calls:
        assert len(c.args) == 5 and isinstance(c.args[4], ast.Name) and c.args[4].id == "parked", ast.unparse(c)


def test_the_merge_train_gives_the_lane_back_to_the_same_head_must_fire() -> None:
    """merge_train.ops.queue_now (the lane given back after a train) reads the same `queue:parked`
    label, so it names the head pr-autoupdate's hold names -- never two lane holders."""
    from ci_kit.merge_train import ops
    p = _pr(_live_3367())
    q = _pr(_live_3367(**{"lint + doc checks": "SUCCESS", "unit tests": "SUCCESS"}), n=N + 3)
    want = ops.queue_now(ops.Opts(repo="o/r", required=REQ), [p, q])
    assert want[N][0] == "success" and want[N + 3][0] == "pending"
    unlabelled = {**p, "labels": []}
    want = ops.queue_now(ops.Opts(repo="o/r", required=REQ), [unlabelled, q])
    assert want[N][0] == "pending" and want[N + 3][0] == "success"
