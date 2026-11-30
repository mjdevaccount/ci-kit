"""CI ADMISSION (v1.75.0): a CI job the PR queue holds back WAITS PENDING, never reads red -- must
fire, both directions.

The defect (trade-data, 2026-11-30 04:00Z, operator: "every trade data pr is fucked"): the
scheduler preempted a non-head PR's `unit tests` by CANCELLING its run, and `gh pr checks` prints a
cancelled job as `fail` -- `unit tests`, `lint + doc checks`, `image-pr-build` red on every PR
behind the head until the refill. Now a `queue admit` job decides first and the scarce job parks
on pr_parkwait.WAIT_LABEL (queued, no runner, pending). Pinned here:
  * the reads: a job queued on the wait label IS a waiting park; the same job on its real pool is not;
  * THE ATTEMPT RULE's resume: a CI park re-runs its FAILED jobs (finished ones kept), a review
    park still re-runs WHOLE;
  * a preempted admitted run is RE-ADMITTED (cancel -> ended -> re-run its `queue admit` job), a run
    with no admission keeps the plain cancel;
  * ci-queue-wait never scores a parked job as a runner wait (the p95 gate would go red on the
    queue working);
  * admission never parks a merge train, and says which attempt it decided for.
The GitHub behaviour these rest on was measured, not assumed: ci-kit scratch run 46361676129
(pr_parkwait's module doc).
"""
from __future__ import annotations

import pytest
import test_pr_parkwait as pw
import test_pr_sched as base

from ci_kit import pr_parkwait, pr_queue, pr_sched, queue_wait

WAIT = ["self-hosted", pr_parkwait.WAIT_LABEL]
HEAVY = ["self-hosted", "home-heavy"]


def _cjob(name: str, status: str, conclusion: str | None = None, *, labels: list[str] | None = None,
          jid: int = 0) -> dict:
    return {**pw._job(name, status, conclusion), "labels": labels or ["self-hosted", "home"], "id": jid}


# the CI run of a PR behind the head: admission deferred `unit tests`, the light jobs ran
CI_PARKED = [_cjob("queue admit", "completed", "success", jid=41),
             _cjob("lint + doc checks", "completed", "success"),
             _cjob("unit tests", "queued", labels=WAIT)]
CI_ADMITTED = [_cjob("queue admit", "completed", "success", jid=41),
               _cjob("lint + doc checks", "in_progress"),
               _cjob("unit tests", "queued", labels=HEAVY)]


# ── the reads ────────────────────────────────────────────────────────────────────────────────
def test_a_job_queued_on_the_wait_label_is_a_waiting_park_must_fire() -> None:
    assert pr_parkwait.waiting(CI_PARKED)
    assert not pr_parkwait.whole(CI_PARKED)          # a CI park re-runs its failed jobs
    assert pr_parkwait.whole(pw.WAITING)             # a review park still re-runs whole


def test_the_same_job_on_its_real_pool_or_started_is_no_park_must_not_fire() -> None:
    assert not pr_parkwait.waiting(CI_ADMITTED)
    assert not pr_parkwait.waiting([_cjob("unit tests", "in_progress", labels=WAIT)])
    # a CI park that ENDED needs no whole re-run: its re-run-failed-jobs releases it (the attempt rule)
    assert not pr_parkwait.held([_cjob("unit tests", "completed", "cancelled", labels=WAIT)])


def test_admit_job_is_the_finished_admission_only() -> None:
    assert pr_parkwait.admit_job(CI_ADMITTED) == 41
    for c in ("skipped", "failure", "cancelled"):
        assert pr_parkwait.admit_job([_cjob("queue admit", "completed", c, jid=41)]) is None
    assert pr_parkwait.admit_job([_cjob("queue admit", "in_progress", jid=41)]) is None
    assert pr_parkwait.admit_job([_cjob("unit tests", "completed", "success", jid=41)]) is None


# ── resume: a CI park re-runs its failed jobs, in order ────────────────────────────────────────
def test_resume_of_a_ci_park_cancels_waits_then_reruns_failed_jobs_must_fire() -> None:
    gh = pw.Gh({}, seq={"repos/o/r/actions/runs/9": [{"status": "in_progress"}, {"status": "completed"}]})
    assert pr_parkwait.resume("o/r", 9, gh.read, gh.write, whole=False, sleep=lambda s: None, clock=lambda: 0.0) == ""
    assert gh.writes() == ["api -X POST repos/o/r/actions/runs/9/cancel",
                           "api -X POST repos/o/r/actions/runs/9/rerun-failed-jobs"]


def test_the_scheduler_resumes_a_waiting_ci_head_by_its_failed_jobs_must_fire(monkeypatch) -> None:
    monkeypatch.setattr(pr_parkwait.time, "sleep", lambda s: None)
    gh = pw.Gh(pw._routes(pw._run(9, status="queued"), CI_PARKED))
    runs, active = pr_sched.parked_runs("o/r", pw._pr(), gh.read)
    assert active and [(r["id"], r["waiting"], r["whole"]) for r in runs] == [(9, True, False)]
    assert pr_sched.rerun("o/r", runs[0], gh.write, gh.read) == ""
    assert gh.writes()[-1] == "api -X POST repos/o/r/actions/runs/9/rerun-failed-jobs"


# ── readmit: a preempted admitted run decides again ────────────────────────────────────────────
def test_readmit_cancels_waits_then_reruns_only_the_admission_job_must_fire() -> None:
    gh = pw.Gh({}, seq={"repos/o/r/actions/runs/2": [{"status": "in_progress"}, {"status": "completed"}]})
    assert pr_parkwait.readmit("o/r", 2, 41, gh.read, gh.write, sleep=lambda s: None, clock=lambda: 0.0) == ""
    assert gh.writes() == ["api -X POST repos/o/r/actions/runs/2/cancel", "api -X POST repos/o/r/actions/jobs/41/rerun"]


def test_readmit_never_reruns_a_run_that_has_not_ended_and_names_a_refusal_must_not_fire() -> None:
    gh = pw.Gh({"repos/o/r/actions/runs/2": {"status": "in_progress"}})
    t = iter(range(0, 1000, 50))
    why = pr_parkwait.readmit("o/r", 2, 41, gh.read, gh.write, sleep=lambda s: None, clock=lambda: float(next(t)))
    assert "had not ended" in why and "plain preemption" in why and not any("/rerun" in c for c in gh.calls)
    gh = pw.Gh({"repos/o/r/actions/runs/2": {"status": "completed"}}, fail=("jobs/41/rerun",))
    assert "re-admission of run 2 (job 41) refused" in pr_parkwait.readmit("o/r", 2, 41, gh.read, gh.write)


def _ci_pools(holder_jobs: list[dict], head: str = f"{3080:040d}") -> dict[str, object]:
    """Head #3073's `unit tests` queued on home-heavy; #3080's run 2 is the young holder."""
    heavy = {**base._rjob("unit tests", "queued", labels=tuple(HEAVY))}
    return {"repos/o/r/actions/runs?status=queued": {"workflow_runs": [base._run(1, 3073, status="queued")]},
            "repos/o/r/actions/runs?status=in_progress": {"workflow_runs": [base._run(2, 3080)]},
            "repos/o/r/actions/runs/1/jobs": {"jobs": [heavy]},
            "repos/o/r/actions/runs/2/jobs": {"jobs": holder_jobs},
            "repos/o/r/actions/runs/2": {"status": "completed", "head_sha": head}}


def _heavy_pass(gh: base.Gh) -> tuple[int, list[str]]:
    summary: list[str] = []
    errors = pr_sched.pass_("o/r", [base._pr(3073), base._pr(3080)], {"home-heavy": 1}, gh.read, gh.write, summary,
                            preempt_after_s=180, stall_s=900, behind=lambda p: False, now=base.NOW)
    return errors, summary


def test_a_preempted_admitted_run_is_readmitted_not_left_red_must_fire(labels, monkeypatch) -> None:
    monkeypatch.setattr(pr_parkwait.time, "sleep", lambda s: None)
    holder = [{**_cjob("queue admit", "completed", "success", jid=41)},
              base._rjob("unit tests", "in_progress", started=base.NOW - 60, labels=tuple(HEAVY))]
    gh = base.Gh(_ci_pools(holder))
    errors, summary = _heavy_pass(gh)
    writes = [w for w in gh.writes if not w.startswith("label ")]
    assert writes == ["api -X POST repos/o/r/actions/runs/2/cancel", "api -X POST repos/o/r/actions/jobs/41/rerun"]
    assert errors == 0 and any("re-admitted, waits pending" in s for s in summary) and (3080, True) in labels


def test_a_run_with_no_admission_keeps_the_plain_cancel_must_not_fire(labels) -> None:
    gh = base.Gh(_ci_pools([base._rjob("unit tests", "in_progress", started=base.NOW - 60, labels=tuple(HEAVY))]))
    errors, summary = _heavy_pass(gh)
    assert [w for w in gh.writes if not w.startswith("label ")] == ["api -X POST repos/o/r/actions/runs/2/cancel"]
    assert errors == 0 and not any("re-admitted" in s for s in summary)


def test_a_refused_readmission_is_a_red_pass_never_silent(labels, monkeypatch) -> None:
    monkeypatch.setattr(pr_parkwait.time, "sleep", lambda s: None)
    holder = [_cjob("queue admit", "completed", "success", jid=41),
              base._rjob("unit tests", "in_progress", started=base.NOW - 60, labels=tuple(HEAVY))]
    gh = base.Gh(_ci_pools(holder), fail=("jobs/41/rerun",))
    errors, summary = _heavy_pass(gh)
    assert errors == 1 and any("re-admission FAILED" in s for s in summary)


labels = base.labels  # the fixture: _label recorded, never sent


# ── ci-queue-wait: a park is not a runner wait ────────────────────────────────────────────────
def _qjob(labels: list[str]) -> dict:
    return {"name": "unit tests", "labels": labels, "status": "completed", "conclusion": "cancelled",
            "created_at": "2026-11-30T04:00:00Z", "started_at": "2026-11-30T04:00:00Z",
            "completed_at": "2026-11-30T04:40:00Z", "runner_name": ""}


def test_a_parked_job_is_no_queue_wait_must_not_fire() -> None:
    run = {"run_started_at": "2026-11-30T04:00:00Z", "created_at": "2026-11-30T04:00:00Z"}
    assert queue_wait.job_waits([_qjob(WAIT)]) == []
    assert queue_wait.wait_s(run, [_qjob(WAIT)]) is None


def test_the_same_job_cancelled_while_queued_on_a_real_pool_is_still_a_censored_wait_must_fire() -> None:
    run = {"run_started_at": "2026-11-30T04:00:00Z", "created_at": "2026-11-30T04:00:00Z"}
    assert queue_wait.job_waits([_qjob(HEAVY)]) == [(2400.0, True)]
    assert queue_wait.wait_s(run, [_qjob(HEAVY)]) == (2400.0, True)


# ── admission: never a train, and the attempt it decided for ────────────────────────────────────
def test_admission_never_parks_a_merge_train_must_not_fire() -> None:
    head = base._pr(3073)
    assert pr_queue.admit(base._pr(3080), head, True)[0]                           # a later PR: parked
    defer, why = pr_queue.admit({**base._pr(3099), "headRefName": "train/3099"}, head, True)
    assert not defer and "merge train" in why


def test_admission_writes_the_attempt_it_decided_for_must_fire(monkeypatch, tmp_path) -> None:
    got = base._admit(monkeypatch, tmp_path, [base._pr(3073), base._pr(3080)], argv=("--attempt", "2"))
    assert got["defer"] == "true" and got["attempt"] == "2"
    got = base._admit(monkeypatch, tmp_path, [base._pr(3073), base._pr(3080)])
    assert got["attempt"] == "1"


# ── reviewer 943: F1 (a cancel that caught a light job) and F3 (a superseded run) ─────────────────
def test_collateral_names_only_cancelled_jobs_outside_admission_and_the_parked_job() -> None:
    jobs = [_cjob("queue admit", "completed", "success", jid=41), _cjob("unit tests", "completed", "cancelled"),
            _cjob("lint + doc checks", "completed", "cancelled"), _cjob("image-pr-build", "completed", "success")]
    assert pr_parkwait.collateral(jobs, "unit tests") == ["lint + doc checks"]
    assert pr_parkwait.collateral(jobs[:2] + jobs[3:], "unit tests") == []


def test_a_cancel_that_caught_a_light_job_reruns_the_run_whole_must_fire(labels, monkeypatch) -> None:
    """Re-running only `queue admit` would leave `lint + doc checks` cancelled = `fail` in gh pr checks."""
    monkeypatch.setattr(pr_parkwait.time, "sleep", lambda s: None)
    holder = [_cjob("queue admit", "completed", "success", jid=41),
              _cjob("lint + doc checks", "completed", "cancelled"),
              base._rjob("unit tests", "in_progress", started=base.NOW - 60, labels=tuple(HEAVY))]
    gh = base.Gh(_ci_pools(holder))
    errors, summary = _heavy_pass(gh)
    writes = [w for w in gh.writes if not w.startswith("label ")]
    assert writes == ["api -X POST repos/o/r/actions/runs/2/cancel", "api -X POST repos/o/r/actions/runs/2/rerun"]
    assert errors == 0 and any("re-admitted, waits pending" in s for s in summary)


def test_a_superseded_run_is_never_readmitted_only_cancelled_must_not_fire(labels) -> None:
    """Re-running a run at an OLD head would start in the PR's concurrency group and cancel its new run."""
    holder = [_cjob("queue admit", "completed", "success", jid=41),
              base._rjob("unit tests", "in_progress", started=base.NOW - 60, labels=tuple(HEAVY))]
    for head in ("f" * 40, ""):
        gh = base.Gh(_ci_pools(holder, head=head))
        errors, summary = _heavy_pass(gh)
        assert [w for w in gh.writes if not w.startswith("label ")] == ["api -X POST repos/o/r/actions/runs/2/cancel"]
        assert errors == 0 and not any("re-admitted" in s for s in summary)


# ── a preempted REVIEW park re-runs whole at once, pool or no pool (reviewer 947 design) ──────────
def _held_review(pr: int, *, attempt: int = 1, waiting: bool = False, updated: float | None = None) -> dict:
    """#pr's review run, preempted before `queue wait` was skipped (cancelled) -- `review gate` RED.
    `waiting`: instead the re-run already deferred and waits, queued in `queue wait` (pending)."""
    run = {**base._run(50 + pr, pr, status="in_progress" if waiting else "completed",
                       conclusion=None if waiting else "cancelled"), "run_attempt": attempt}
    if updated is not None:
        run["updated_at"] = base._iso(updated)
    wait = base._rjob("reviewer / queue wait", "queued", labels=()) if waiting else \
        base._rjob("reviewer / queue wait", "completed", conclusion="cancelled", labels=())
    return {f"repos/o/r/actions/runs?head_sha={pr:040d}": {"workflow_runs": [run]},
            f"repos/o/r/actions/runs/{50 + pr}/jobs": {"jobs": [
                base._rjob("reviewer / model review", "completed", conclusion="cancelled"), wait]}}


def _busy(routes: dict[str, object]) -> base.Gh:
    """The head #3073 still needs the sealed pool: no room for a non-head's refill."""
    return base.Gh({**base._pools(0, base.NOW - 600), **routes})


def test_a_preempted_review_park_reruns_whole_while_the_pool_is_busy_must_fire(labels) -> None:
    gh = _busy(_held_review(3080))
    errors, summary = base._pass(gh, [base._pr(3073), base._pr(3080, labels=(pr_sched.PARKED,))])
    assert "api -X POST repos/o/r/actions/runs/3130/rerun" in gh.writes
    assert errors == 0 and any("re-run whole to wait pending" in s for s in summary)
    assert (3080, False) not in labels  # still parked: the re-run defers, the refill releases it later


@pytest.mark.parametrize("kw", [{"attempt": pr_sched.MAX_ATTEMPT - 1}, {"waiting": True}],
                         ids=["last-parkable-attempt", "already-waiting-pending"])
def test_a_review_park_past_its_budget_or_still_ending_waits_for_room_must_not_fire(labels, kw) -> None:
    """At attempt 3 a re-run is attempt 4, which admission never parks: it would race the head for the
    runner it just freed (reviewer 947 F3). A run already waiting pending is no red to fix: it waits
    for room like any park (its resume would spend an attempt for nothing)."""
    gh = _busy(_held_review(3080, **kw))
    _, summary = base._pass(gh, [base._pr(3073), base._pr(3080, labels=(pr_sched.PARKED,))])
    assert not any(w.endswith("/rerun") for w in gh.writes)
    assert not any("cancel" in w for w in gh.writes) and any("waits for a free pool" in s for s in summary)


def test_a_reparked_next_in_line_still_shields_the_prs_behind_it_from_starving_must_not_fire(labels) -> None:
    """Only the NEXT parked PR can starve; re-parking it this pass does not hand that role to #3081."""
    routes = {**_held_review(3080), **_held_review(3081, waiting=True, updated=base.NOW - 3600)}
    _, summary = base._pass(_busy(routes), [base._pr(3073), base._pr(3080, labels=(pr_sched.PARKED,)),
                                            base._pr(3081, labels=(pr_sched.PARKED,))])
    assert any("#3080: preempted review re-run whole" in s for s in summary)
    assert not any(s.startswith("PARKED STARVED") for s in summary)


def test_a_plain_ci_cancel_is_no_review_park_must_not_fire(labels) -> None:
    gh = _busy(base._parked_routes(3080, deferred=False))
    _, summary = base._pass(gh, [base._pr(3073), base._pr(3080, labels=(pr_sched.PARKED,))])
    assert not any("/rerun" in w for w in gh.writes) and any("waits for a free pool" in s for s in summary)


def test_a_refused_repark_is_a_red_pass_and_keeps_the_label(labels) -> None:
    gh = base.Gh({**base._pools(0, base.NOW - 600), **_held_review(3080)}, fail=("3130/rerun",))
    errors, summary = base._pass(gh, [base._pr(3073), base._pr(3080, labels=(pr_sched.PARKED,))])
    assert errors == 1 and any("REFUSED" in s for s in summary) and (3080, False) not in labels
