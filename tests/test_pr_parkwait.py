"""A parked review WAITS PENDING (v1.69.0) and is resumed in turn -- must fire, both directions.

ci_kit/pr_parkwait.py reads a run waiting in `queue wait` and resumes it (cancel -> ended -> WHOLE
re-run); ci_kit/pr_sched.py finds it as parked work, and neither `review_settled` nor
`review_young` reads it as a verdict still owed; ci_kit/pr_queue.blocked no longer skips a CURRENT
parked PR whose only reds are the queue's own cancels. The workflow half (the job that waits, and
that it can never pass) is tests/test_review_gate_queue_wait_must_fire.py.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from ci_kit import pr_parkwait, pr_queue, pr_sched

NOW = 1_800_000_000.0
SHA = f"{3073:040d}"


class Gh:
    """`gh api <path>` -> canned JSON (first key the path starts with); `seq` routes answer in turn."""

    def __init__(self, routes: dict[str, object], *, fail: tuple[str, ...] = (), seq: dict[str, list] | None = None):
        self.routes, self.fail, self.seq, self.calls = routes, fail, seq or {}, []

    def read(self, *args: str) -> subprocess.CompletedProcess:
        path = next(a for a in args if a.startswith("repos/"))
        self.calls.append(f"GET {path}")
        if path in self.seq and self.seq[path]:
            return subprocess.CompletedProcess(args, 0, json.dumps(self.seq[path].pop(0)), "")
        for key, val in self.routes.items():
            if path.startswith(key):
                return subprocess.CompletedProcess(args, 0, json.dumps(val), "")
        return subprocess.CompletedProcess(args, 0, json.dumps({"workflow_runs": [], "jobs": []}), "")

    def write(self, *args: str, **_: object) -> subprocess.CompletedProcess:
        line = " ".join(args)
        self.calls.append(line)
        for f in self.fail:
            if f in line:
                return subprocess.CompletedProcess(args, 1, "", f"HTTP {'409' if 'cancel' in f else '403'}: no")
        return subprocess.CompletedProcess(args, 0, "", "")

    def writes(self) -> list[str]:
        return [c for c in self.calls if not c.startswith("GET ") and not c.startswith("label ")]


def _job(name: str, status: str, conclusion: str | None = None) -> dict:
    return {"name": name, "status": status, "conclusion": conclusion, "labels": [], "created_at": None,
            "started_at": None, "steps": []}


WAITING = [_job("reviewer / review", "completed", "success"),
           _job("reviewer / model review", "completed", "success"),   # the model-admit park: steps skipped
           _job("reviewer / queue wait", "queued")]
NO_PARK = [_job("reviewer / review", "completed", "success"),
           _job("reviewer / model review", "completed", "success"),
           _job("reviewer / queue wait", "completed", "skipped"),
           _job("reviewer / verdict", "in_progress")]


def _run(rid: int, *, status: str, conclusion: str | None = None) -> dict:
    return {"id": rid, "event": "pull_request", "pull_requests": [{"number": 3073}], "head_branch": "b3073",
            "run_attempt": 1, "status": status, "conclusion": conclusion, "workflow_id": 7,
            "created_at": "2027-01-15T08:00:00Z", "updated_at": "2027-01-15T08:00:00Z", "head_sha": SHA}


def _pr(n: int = 3073, *, state: str = "BLOCKED", parked: bool = True, rollup: list | None = None) -> dict:
    return {"number": n, "isDraft": False, "isCrossRepository": False, "headRefName": f"b{n}",
            "headRefOid": f"{n:040d}", "autoMergeRequest": {"enabledAt": "x"}, "mergeStateStatus": state,
            "labels": [{"name": pr_sched.PARKED}] if parked else [], "statusCheckRollup": rollup or [],
            "baseRefName": "main"}


# ── the pure reads ───────────────────────────────────────────────────────────────────────────
def test_a_queued_queue_wait_is_waiting_must_fire() -> None:
    assert pr_parkwait.waiting(WAITING)
    for status in ("waiting", "pending", "requested"):
        assert pr_parkwait.waiting([_job("x / queue wait", status)])


def test_no_wait_a_skipped_one_or_a_started_one_is_not_waiting_must_not_fire() -> None:
    assert not pr_parkwait.waiting(NO_PARK)
    assert not pr_parkwait.waiting([_job("x / queue wait", "in_progress")])
    assert not pr_parkwait.waiting([_job("x / review", "queued")])   # the tail is matched exactly
    assert not pr_parkwait.held(NO_PARK) and pr_parkwait.held([_job("x / queue wait", "completed", "cancelled")])


# ── resume: cancel -> ended -> WHOLE re-run ──────────────────────────────────────────────────
def test_resume_cancels_waits_then_reruns_whole_in_that_order_must_fire() -> None:
    gh = Gh({}, seq={"repos/o/r/actions/runs/9": [{"status": "in_progress"}, {"status": "completed"}]})
    slept: list[float] = []
    assert pr_parkwait.resume("o/r", 9, gh.read, gh.write, sleep=slept.append, clock=lambda: 0.0) == ""
    assert gh.calls == ["api -X POST repos/o/r/actions/runs/9/cancel", "GET repos/o/r/actions/runs/9",
                        "GET repos/o/r/actions/runs/9", "api -X POST repos/o/r/actions/runs/9/rerun"]
    assert slept == [5]   # never `rerun-failed-jobs`: decide must admit again


def test_resume_never_reruns_a_run_that_has_not_ended_must_not_fire() -> None:
    gh = Gh({"repos/o/r/actions/runs/9": {"status": "in_progress"}})
    t = iter(range(0, 1000, 50))
    why = pr_parkwait.resume("o/r", 9, gh.read, gh.write, sleep=lambda s: None, clock=lambda: float(next(t)))
    assert "had not ended" in why and "next pass" in why
    assert not any(c.endswith("/rerun") for c in gh.calls)


def test_a_cancel_already_in_flight_is_waited_for_a_refused_one_is_an_error() -> None:
    gh = Gh({"repos/o/r/actions/runs/9": {"status": "completed"}}, fail=("cancel",))
    assert pr_parkwait.resume("o/r", 9, gh.read, gh.write, sleep=lambda s: None) == ""   # 409: completing
    gh = Gh({"repos/o/r/actions/runs/9": {"status": "completed"}}, fail=("rerun",))
    assert "re-run of parked run 9 refused" in pr_parkwait.resume("o/r", 9, gh.read, gh.write, sleep=lambda s: None)


# ── the scheduler finds it ───────────────────────────────────────────────────────────────────
def _routes(run: dict, jobs: list[dict]) -> dict[str, object]:
    rid = run["id"]
    return {f"repos/o/r/actions/runs?head_sha={SHA}": {"workflow_runs": [run]},
            f"repos/o/r/actions/runs/{rid}/jobs": {"jobs": jobs},
            f"repos/o/r/actions/runs/{rid}": {**run, "status": "completed"}}


def test_a_waiting_run_is_parked_work_must_fire() -> None:
    runs, active = pr_sched.parked_runs("o/r", _pr(), Gh(_routes(_run(9, status="queued"), WAITING)).read)
    assert active and [(r["id"], r.get("waiting"), r.get("deferred")) for r in runs] == [(9, True, True)]


def test_an_active_run_that_is_not_waiting_is_not_parked_must_not_fire() -> None:
    runs, active = pr_sched.parked_runs("o/r", _pr(), Gh(_routes(_run(9, status="in_progress"), NO_PARK)).read)
    assert active and runs == []


def test_a_cancelled_run_that_reached_queue_wait_reruns_whole_others_only_their_jobs() -> None:
    held = [*WAITING[:2], _job("reviewer / queue wait", "completed", "cancelled")]
    runs, _ = pr_sched.parked_runs("o/r", _pr(), Gh(_routes(_run(9, status="completed", conclusion="cancelled"), held)).read)
    assert runs[0].get("deferred") and not runs[0].get("waiting")
    ci = [_job("unit tests", "completed", "cancelled")]
    runs, _ = pr_sched.parked_runs("o/r", _pr(), Gh(_routes(_run(9, status="completed", conclusion="cancelled"), ci)).read)
    assert not runs[0].get("deferred")


@pytest.fixture
def labels(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, bool]]:
    got: list[tuple[int, bool]] = []
    monkeypatch.setattr(pr_sched, "_label", lambda repo, n, write, add: got.append((n, add)) or True)
    return got


def test_the_waiting_head_is_resumed_cancel_then_whole_rerun_must_fire(labels, monkeypatch) -> None:
    monkeypatch.setattr(pr_parkwait.time, "sleep", lambda s: None)
    gh = Gh(_routes(_run(9, status="queued"), WAITING))
    summary: list[str] = []
    errors = pr_sched.pass_("o/r", [_pr()], {"sealed": 1}, gh.read, gh.write, summary, preempt_after_s=180,
                            stall_s=900, behind=lambda p: False, now=NOW)
    assert errors == 0
    assert gh.writes()[-2:] == ["api -X POST repos/o/r/actions/runs/9/cancel", "api -X POST repos/o/r/actions/runs/9/rerun"]
    assert (3073, False) in labels and any("RE-RUN (queue head)" in s for s in summary)


def test_a_waiting_non_head_is_left_waiting_pending_must_not_fire(labels) -> None:
    gh = Gh({**_routes(_run(9, status="queued"), WAITING),
             "repos/o/r/actions/runs?status=queued": {"workflow_runs": [{**_run(1, status="queued"),
                                                                         "pull_requests": [{"number": 3000}]}]},
             "repos/o/r/actions/runs/1/jobs": {"jobs": [{**_job("reviewer / model review", "queued"),
                                                         "labels": ["sealed"]}]}})
    summary: list[str] = []
    pr_sched.pass_("o/r", [_pr(3000, parked=False), _pr()], {"sealed": 1}, gh.read, gh.write, summary,
                   preempt_after_s=180, stall_s=900, behind=lambda p: False, now=NOW)
    assert not any("/9/" in w for w in gh.writes()) and any("#3073: parked" in s for s in summary)


# ── a waiting park owes no verdict: the head is never held for one ───────────────────────────
def _active(jobs: list[dict]) -> Gh:
    return Gh({"repos/o/r/actions/runs?status=queued": {"workflow_runs": [_run(9, status="queued")]},
               "repos/o/r/actions/runs?status=in_progress": {"workflow_runs": []},
               "repos/o/r/actions/runs/9/jobs": {"jobs": jobs}})


def test_a_waiting_park_is_settled_and_young_must_fire() -> None:
    assert pr_sched.review_settled("o/r", "b3073", _active(WAITING).read, SHA)
    assert pr_sched.review_young("o/r", "b3073", _active(WAITING).read, NOW, 180, SHA) == (True, "")


def test_the_same_run_without_the_wait_still_owes_its_verdict_must_not_fire() -> None:
    recording = [j for j in WAITING if "queue wait" not in j["name"]] + [_job("reviewer / verdict", "queued")]
    assert not pr_sched.review_settled("o/r", "b3073", _active(recording).read, SHA)
    young, why = pr_sched.review_young("o/r", "b3073", _active(recording).read, NOW, 180, SHA)
    assert not young and "verdict is being recorded" in why


# ── a CURRENT parked PR red only from the queue's cancels is the head, not skipped ───────────
def _c(name: str, conclusion: str) -> dict:
    return {"name": name, "status": "COMPLETED", "conclusion": conclusion, "startedAt": "2027-01-15T08:00:00Z"}


REQ = ("unit tests", "review gate")


def test_a_current_parked_pr_red_only_from_cancels_is_not_blocked_must_fire() -> None:
    p = _pr(rollup=[_c("unit tests", "CANCELLED"), _c("review gate", "CANCELLED")])
    assert pr_queue.blocked([p], REQ, frozenset({3073}), "main", frozenset({3073})) == frozenset()
    assert pr_queue.head([p], pr_queue.blocked([p], REQ, frozenset({3073}), "main", frozenset({3073})))["number"] == 3073


def test_a_failure_or_no_park_label_still_blocks_must_not_fire() -> None:
    failed = _pr(rollup=[_c("unit tests", "CANCELLED"), _c("review gate", "FAILURE")])
    assert pr_queue.blocked([failed], REQ, frozenset({3073}), "main", frozenset({3073})) == frozenset({3073})
    unlabelled = _pr(parked=False, rollup=[_c("unit tests", "CANCELLED")])
    assert pr_queue.blocked([unlabelled], REQ, frozenset(), "main", frozenset()) == frozenset({3073})
    # the newest answer per name decides: a re-run that FAILED after the cancel is red
    rerun_red = _pr(rollup=[_c("unit tests", "CANCELLED"), {**_c("unit tests", "FAILURE"), "startedAt": "2027-01-15T09:00:00Z"}])
    assert pr_queue.blocked([rerun_red], REQ, frozenset({3073}), "main", frozenset({3073})) == frozenset({3073})
