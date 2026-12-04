"""THE SHARED-RED CASE (ci_kit.pr_baseretry.shared_reason, v1.101.0), both directions, through run().

2026-12-04: a dependency's new release started warning on import, the suite errors on warnings, and
every open PR went red on `test` at once while main recorded no red (no commit landed there). The fix
merged as a PR of its own; the other armed PRs stayed BEHIND and red, held as "no evidence main fixed
it: never red on main at its base", waiting for author pushes they did not need.

Must fire: the same check red on two BEHIND PRs with different heads, main green on it since, main
moved after both red runs -> each is retried once, its marker saying only what was computed.
Must refuse: a red on ONE PR (its own bug: the reviewer's case against 6e69e0d stands), the other PR
current with main (and still red), a different check, the same head twice, main not moved since,
main still red, an unknown red-run time, a check main cannot speak for.
"""
from __future__ import annotations

import pytest

from ci_kit import pr_baseretry as br
from tests.test_pr_baseretry_must_fire import CI, GREEN, L2, MB, RED, World, X, _pr, _run

ALWAYS_GREEN = {MB: [("test", "SUCCESS", CI)], L2: [("test", "SUCCESS", CI)]}  # main never recorded the red


def test_a_red_shared_by_two_behind_prs_main_green_since_is_retried_must_fire(monkeypatch: pytest.MonkeyPatch) -> None:
    w = World(monkeypatch, [_pr(107), _pr(108, headRefOid=X)], main=ALWAYS_GREEN)
    rc, summary = _run(w, cap=1, slots=2)
    assert rc == 0 and sorted(w.puts()) == [107, 108]
    assert w.order.index("comment 107") < w.order.index("put 107")  # the record before the update
    assert all(br.SHARED in body and br.FIXED_ON_MAIN not in body for _, body in w.comments)
    assert "NOT seen red" in w.comments[0][1]
    assert sum("SHARED RED (`test` red on another PR behind main too" in s and "1 of 1" in s for s in summary) == 2


def test_one_slot_retries_the_lowest_and_names_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    w = World(monkeypatch, [_pr(108, headRefOid=X), _pr(107)], main=ALWAYS_GREEN)
    rc, summary = _run(w, cap=1, slots=1)
    assert rc == 0 and w.puts() == [107]


def test_a_red_on_one_pr_alone_is_held_and_reads_nothing_since(monkeypatch: pytest.MonkeyPatch) -> None:
    """The PR's own bug: no other PR shares it, so the old hold stands and main's commits since are unread."""
    w = World(monkeypatch, [_pr(107), _pr(108, GREEN, headRefOid=X)], main=ALWAYS_GREEN)
    rc, summary = _run(w, cap=1, slots=2)
    assert w.puts() == [108] and w.comments == []
    assert any("#107: red and behind -> base-driven hold" in s and "never red on main at its base" in s for s in summary)
    assert not any("shared red" in s for s in summary)
    assert not any(L2 in x for r in w.reads for x in r)


@pytest.mark.parametrize("other", [
    {"headRefOid": X, "mergeStateStatus": "BLOCKED"},  # current with main and STILL red: main did not fix it
    {},                                                # the same head twice is one diff, not two
    {"headRefOid": X, "statusCheckRollup": [{k: v for k, v in RED.items() if k != "completedAt"}]},  # when? unknown
])
def test_no_qualifying_other_pr_is_the_old_hold_unread(monkeypatch: pytest.MonkeyPatch, other: dict) -> None:
    w = World(monkeypatch, [_pr(107), _pr(108, **other)], main=ALWAYS_GREEN)
    rc, summary = _run(w, cap=1, slots=2)
    assert 107 not in w.puts() and not any(n == 107 for n, _ in w.comments)
    assert any("#107: red and behind -> base-driven hold" in s and "never red on main at its base" in s
               and "shared red" not in s for s in summary), summary


@pytest.mark.parametrize("other,world,why", [
    # main moved BEFORE the red runs finished: its green says nothing about them
    ({"headRefOid": X}, {"moved": "2026-11-15T01:30:00Z"}, "main has not moved since the red runs"),
    # main is red on it since
    ({"headRefOid": X}, {"main": {MB: [("test", "SUCCESS", CI)], L2: [("test", "FAILURE", CI)]}}, "still failure on main"),
    # main never ran it since
    ({"headRefOid": X}, {"main": {MB: [("test", "SUCCESS", CI)]}}, "no finished result on main"),
])
def test_without_the_shared_evidence_it_is_held(monkeypatch: pytest.MonkeyPatch, other: dict, world: dict, why: str) -> None:
    w = World(monkeypatch, [_pr(107), _pr(108, **other)], **{"main": ALWAYS_GREEN, **world})
    rc, summary = _run(w, cap=1, slots=2)
    assert w.puts() == [] and w.comments == []
    assert any("#107: red and behind -> base-driven hold" in s and "shared red:" in s and why in s for s in summary), summary


def test_a_different_check_red_elsewhere_is_not_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    lint = {**RED, "name": "lint"}
    w = World(monkeypatch, [_pr(107), _pr(108, lint, headRefOid=X)], main=ALWAYS_GREEN)
    rc, summary = _run(w, cap=1, slots=2)
    assert w.puts() == [] and w.comments == []
    assert any("#107" in s and "red on no other behind PR: `test`" in s for s in summary), summary


def test_a_check_main_cannot_speak_for_still_holds_a_shared_red(monkeypatch: pytest.MonkeyPatch) -> None:
    review = {"__typename": "StatusContext", "context": "review", "state": "FAILURE", "createdAt": "2026-11-15T01:37:00Z"}
    w = World(monkeypatch, [_pr(107, RED, review), _pr(108, RED, review, headRefOid=X)], main=ALWAYS_GREEN)
    rc, summary = _run(w, cap=1, slots=2)
    assert w.puts() == [] and any("`review` not identified at its head" in s for s in summary), summary


def test_cap_zero_turns_the_shared_case_off(monkeypatch: pytest.MonkeyPatch) -> None:
    w = World(monkeypatch, [_pr(107), _pr(108, headRefOid=X)], main=ALWAYS_GREEN)
    rc, _ = _run(w, cap=0, slots=2)
    assert rc == 0 and w.puts() == [] and len(w.reads) == 1


def test_shared_names_is_pure_and_exact() -> None:
    p = _pr(107)
    assert br.shared_names(p, [p], ()) == {}                                      # itself
    assert br.shared_names(p, [_pr(108)], ()) == {}                                # same head
    assert br.shared_names(p, [_pr(108, headRefOid=X, mergeStateStatus="BLOCKED")], ()) == {}
    assert br.shared_names(p, [_pr(108, GREEN, headRefOid=X)], ()) == {}           # not red
    assert br.shared_names(p, [_pr(108, headRefOid=X)], ()) == {"test": RED["completedAt"]}
    later = {**RED, "completedAt": "2026-11-15T01:50:00Z"}
    got = br.shared_names(p, [_pr(108, headRefOid=X), _pr(109, later, headRefOid="e" * 40)], ())
    assert got == {"test": "2026-11-15T01:50:00Z"}                                 # the LATEST other red run


# ── review of 27585c5: a cancel is the queue's, and the other PR must itself be a candidate ──────
@pytest.mark.parametrize("other", [
    {"statusCheckRollup": [{**RED, "conclusion": "CANCELLED"}]},        # finding 1: the queue's own cancel
    {"statusCheckRollup": [{**RED, "conclusion": "STARTUP_FAILURE"}]},  # no step ran: no evidence
    {"statusCheckRollup": [{**RED, "conclusion": "ACTION_REQUIRED"}]},  # waiting on an approval
    {"labels": [{"name": "queue:parked"}]},                             # finding 2: not a candidate
    {"labels": [{"name": "autoland-off"}]},
    {"labels": [{"name": "conflict"}]},
    {"headRefName": "train/1"},
    {"isDraft": True},
    {"autoMergeRequest": None},
])
def test_an_other_pr_that_is_no_evidence_is_not_shared_must_fire(monkeypatch: pytest.MonkeyPatch, other: dict) -> None:
    w = World(monkeypatch, [_pr(107), _pr(108, headRefOid=X, **other)], main=ALWAYS_GREEN)
    since: dict[int, bool] = {}
    real = br.evidence
    monkeypatch.setattr(br, "evidence", lambda repo, p, *a, since=False, **k:
                        since_seen(p, since) and real(repo, p, *a, since=since, **k))

    def since_seen(p: dict, flag: bool) -> bool:
        since[int(p["number"])] = flag
        return True

    rc, summary = _run(w, cap=1, slots=2)
    assert 107 not in w.puts() and not any(n == 107 for n, _ in w.comments)
    assert any("#107: red and behind -> base-driven hold" in s and "never red on main at its base" in s
               and "shared red" not in s for s in summary), summary
    assert since[107] is False  # the lone red reads nothing since (review of af158db, finding 1)


def test_failed_checks_is_the_real_failure_subset_of_red_checks() -> None:
    from ci_kit import redclass
    rollup = [RED, {**RED, "name": "c", "conclusion": "CANCELLED"}, {**RED, "name": "s", "conclusion": "STARTUP_FAILURE"},
              {**RED, "name": "t", "conclusion": "TIMED_OUT"}, {**RED, "name": "p", "status": "IN_PROGRESS", "conclusion": ""},
              {"__typename": "StatusContext", "context": "st", "state": "FAILURE"},
              {"__typename": "StatusContext", "context": "queue/position", "state": "FAILURE"}]
    assert redclass.failed_checks(rollup) == ["st", "t", "test"]
    assert redclass.failed_checks([{**RED, "conclusion": "ACTION_REQUIRED"}]) == []
    assert set(redclass.failed_checks(rollup)) < set(redclass.red_checks(rollup))
    assert redclass.failed_checks(rollup, ("test",)) == ["test"]
