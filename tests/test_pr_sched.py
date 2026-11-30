"""The PR scheduler (ci_kit/pr_queue.py policy + ci_kit/pr_sched.py actor) -- must fire, both directions.

ORDER AND TIMING ONLY: every predicate here moves WHEN a job runs. Nothing skips a check: a parked
review is red until it is re-run and reviewed (tests/test_review_gate_split_must_fire.py pins
that the workflow cannot read a parked or skipped review as a pass).
"""
from __future__ import annotations

import json
import subprocess

import pytest

from ci_kit import pr_admit, pr_autoupdate, pr_heal, pr_parkwait, pr_queue, pr_sched, redclass

NOW = 1_800_000_000.0
SEALED = "sealed"


def _pr(n: int, *, armed: bool = True, labels: tuple[str, ...] = (), state: str = "BLOCKED", **kw) -> dict:
    return {"number": n, "isDraft": False, "isCrossRepository": False, "headRefName": f"b{n}",
            "headRefOid": f"{n:040d}", "autoMergeRequest": {"enabledAt": "x"} if armed else None,
            "labels": [{"name": lb} for lb in labels], "mergeStateStatus": state, **kw}


def _job(pr: int, run: int, status: str, *, started: float | None = None, created: float = NOW - 60,
         attempt: int = 1, pool: str = SEALED) -> pr_queue.Job:
    return pr_queue.Job(pr, run, attempt, "model review", pool, status, created, started)


# ── policy: who is the head ───────────────────────────────────────────────────────────────────
def test_the_head_is_the_lowest_armed_member() -> None:
    prs = [_pr(3080), _pr(3073), _pr(3070, armed=False), {**_pr(3060), "isDraft": True},
           {**_pr(3050), "isCrossRepository": True}, {**_pr(3040), "headRefName": "train/x"}]
    assert pr_queue.head(prs)["number"] == 3073
    assert pr_queue.head([_pr(1, armed=False)]) is None


def test_an_unarmed_renovate_pr_is_never_the_head() -> None:
    # a major bump left open for a human must not hold the head's priority for a week
    ren = {**_pr(3000, armed=False), "headRefName": "renovate/major-x", "author": {"login": "app/renovate"}}
    assert pr_queue.head([ren, _pr(3073)])["number"] == 3073
    assert pr_queue.head([{**ren, "autoMergeRequest": {"enabledAt": "x"}}, _pr(3073)])["number"] == 3000


# ── policy: admission (the review gate's park) ────────────────────────────────────────────────
def test_admission_parks_only_a_later_pr_while_the_head_needs_the_pool() -> None:
    head = _pr(3073)
    assert pr_queue.admit(_pr(3080), head, True)[0] is True
    assert pr_queue.admit(_pr(3080), head, False)[0] is False      # work-conserving
    assert pr_queue.admit(_pr(3073), head, True)[0] is False       # the head itself
    assert pr_queue.admit(_pr(3070), head, True)[0] is False       # ahead of the head
    assert pr_queue.admit(_pr(3080), None, True)[0] is False       # no queue


def test_a_waiting_merge_train_parks_every_other_pr_must_fire() -> None:
    # a consumer's train #3423 `unit tests` (2026-11-30 20:13Z) queued behind six non-head PRs'
    # heavy jobs, each admitted "queue head #3409 needs nothing". dies to: admit ignoring the train
    head, train = _pr(3073), {**_pr(3090, armed=False), "headRefName": "train/1"}
    for me in (_pr(3080), _pr(3070)):   # a later PR, one ahead of the head in landing order
        park, why = pr_queue.admit(me, head, False, train, True)
        assert park is True and "merge train #3090" in why, me["number"]
    assert pr_queue.admit(train, head, True, train, True)[0] is False   # the train itself


def test_the_train_never_parks_the_member_head_must_not_fire() -> None:
    # reviewer 1130 F1/F3: parked for the train, the head spent its attempts and its review waited
    # while a later PR's took the review pool. dies to: dropping the is_head guard in admit
    head, train = _pr(3073), {**_pr(3090, armed=False), "headRefName": "train/1"}
    assert pr_queue.admit(_pr(3073), head, False, train, True)[0] is False


def test_a_train_with_no_demand_leaves_admission_to_the_head_must_not_fire() -> None:
    head, train = _pr(3073), {**_pr(3090, armed=False), "headRefName": "train/1"}
    assert pr_queue.admit(_pr(3080), head, False, train, False)[0] is False    # work-conserving
    assert pr_queue.admit(_pr(3080), head, True, train, False)[0] is True      # the head's rule, as before
    assert pr_queue.admit(_pr(3080), None, False, train, False)[0] is False


def test_the_train_in_flight_is_the_lowest_same_repo_train_branch() -> None:
    prs = [_pr(3073), {**_pr(3095), "headRefName": "train/2"}, {**_pr(3090), "headRefName": "train/1"},
           {**_pr(3050), "headRefName": "train/0", "isCrossRepository": True}]
    assert pr_queue.train(prs)["number"] == 3090
    assert pr_queue.train([_pr(3073)]) is None


# ── policy: preemption on a scarce pool ───────────────────────────────────────────────────────
def test_a_queued_non_head_job_yields_to_a_waiting_head_must_fire() -> None:
    s = pr_queue.schedule(3073, [_job(3073, 1, "queued"), _job(3080, 2, "queued")], {SEALED: 1}, NOW)
    assert [j.run for j, _ in s.preempt] == [2] and SEALED in s.demand


def test_a_young_holder_is_preempted_an_old_one_finishes() -> None:
    young = _job(3080, 2, "in_progress", started=NOW - 60)
    old = _job(3081, 3, "in_progress", started=NOW - 600)
    head = _job(3073, 1, "queued")
    assert [j.run for j, _ in pr_queue.schedule(3073, [head, young], {SEALED: 1}, NOW).preempt] == [2]
    assert pr_queue.schedule(3073, [head, old], {SEALED: 1}, NOW).preempt == []


def test_preemption_takes_only_what_the_head_needs() -> None:
    jobs = [_job(3073, 1, "queued"), _job(3080, 2, "in_progress", started=NOW - 30),
            _job(3081, 3, "in_progress", started=NOW - 90)]
    got = pr_queue.schedule(3073, jobs, {SEALED: 2}, NOW).preempt
    assert [j.run for j, _ in got] == [2]   # one head job, two slots full: the youngest yields
    assert pr_queue.schedule(3073, jobs, {SEALED: 3}, NOW).preempt == []  # a free slot: nothing yields


def test_never_preempted_the_head_a_main_run_or_a_run_parked_often_enough_must_not_fire() -> None:
    head = _job(3073, 1, "queued")
    for other in (_job(0, 2, "in_progress", started=NOW - 10), _job(0, 2, "queued"),
                  _job(3080, 2, "queued", attempt=4), _job(3073, 2, "in_progress", started=NOW - 10)):
        assert pr_queue.schedule(3073, [head, other], {SEALED: 1}, NOW).preempt == [], other


def test_no_head_demand_means_no_preemption_must_not_fire() -> None:
    assert pr_queue.schedule(3073, [_job(3080, 2, "queued")], {SEALED: 1}, NOW).preempt == []
    assert pr_queue.schedule(None, [_job(3080, 2, "queued")], {SEALED: 1}, NOW).preempt == []


def test_a_starved_head_is_named() -> None:
    jobs = [_job(3073, 1, "queued", created=NOW - 1000), _job(3080, 2, "in_progress", started=NOW - 900)]
    s = pr_queue.schedule(3073, jobs, {SEALED: 1}, NOW, stall_s=900)
    assert s.stalled and "#3080" in s.stalled[0]
    assert pr_queue.schedule(3073, jobs, {SEALED: 1}, NOW, stall_s=1200).stalled == []


# ── redclass + pr_heal: a parked run is neither judgment nor a machinery rerun ───────────────
DEFERRED = {"name": "reviewer / review deferred", "conclusion": "failure",
            "steps": [{"name": "Parked by the PR queue (not a failure of this PR)", "conclusion": "failure"}]}
VERDICT = {"name": "reviewer / verdict", "conclusion": "failure",
           "steps": [{"name": "Run re-actors/alls-green@b5b5b37504aa4183270bd3d855c52a67f212be35", "conclusion": "failure"}]}


def test_review_deferred_is_parked_and_its_aggregate_a_consequence_must_fire() -> None:
    assert redclass.job_class(DEFERRED)[0] == redclass.PARKED
    classes = [(j["name"], *redclass.job_class(j)) for j in (DEFERRED, VERDICT)]
    assert redclass.run_class(classes)[0] == redclass.PARKED


def test_a_failing_step_named_like_it_elsewhere_is_still_judgment_must_not_fire() -> None:
    assert redclass.job_class({**DEFERRED, "name": "unit tests"})[0] == redclass.JUDGMENT
    lint = ("lint", redclass.JUDGMENT, "step failed: ruff")
    assert redclass.run_class([lint, ("reviewer / review deferred", *redclass.job_class(DEFERRED))])[0] == redclass.JUDGMENT


def test_pr_heal_gives_an_unlabelled_parked_pr_back_to_the_scheduler() -> None:
    v = pr_heal.Verdict(3080, "a" * 40, [pr_heal.Red(["review gate"], 9, 1, redclass.PARKED, "parked", "u")])
    assert v.kind == redclass.PARKED
    assert pr_heal.decide(v, [], behind=False, limit=2)[0] == "park"
    assert pr_heal.decide(v, [], behind=True, limit=2)[0] == "update"
    assert pr_heal.machinery({3080: (v, [], {})}) == frozenset({3080})


def test_pr_heal_never_assesses_a_labelled_parked_pr() -> None:
    p = {**_pr(3080, labels=(pr_heal.PARKED,)),
         "statusCheckRollup": [{"name": "review gate", "status": "COMPLETED", "conclusion": "FAILURE"}]}
    out, errors = pr_heal.assess_armed("o/r", [p], ("review gate",), 2, None, None, [])
    assert out == {} and errors == 0


# ── the actor, on a fake GitHub ───────────────────────────────────────────────────────────────
class Gh:
    """Routes `gh api <path>` to canned JSON; records every write."""

    def __init__(self, routes: dict[str, object], fail: tuple[str, ...] = ()) -> None:
        self.routes, self.fail, self.writes = routes, fail, []

    def read(self, *args: str) -> subprocess.CompletedProcess:
        path = next(a for a in args if a.startswith("repos/"))
        for key, val in self.routes.items():
            if path.startswith(key):
                return subprocess.CompletedProcess(args, 0, json.dumps(val), "")
        return subprocess.CompletedProcess(args, 0, json.dumps({"workflow_runs": [], "jobs": []}), "")

    def write(self, *args: str, **_: object) -> subprocess.CompletedProcess:
        self.writes.append(" ".join(args))
        bad = any(f in " ".join(args) for f in self.fail)
        return subprocess.CompletedProcess(args, 1 if bad else 0, "", "HTTP 403: Resource not accessible" if bad else "")


def _iso(t: float) -> str:
    import datetime as dt
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(rid: int, pr: int, *, status: str = "in_progress", conclusion: str | None = None, wf: int = 7) -> dict:
    return {"id": rid, "event": "pull_request", "pull_requests": [{"number": pr}], "head_branch": f"b{pr}",
            "run_attempt": 1, "status": status, "conclusion": conclusion, "workflow_id": wf,
            "created_at": _iso(NOW - 100), "head_sha": f"{pr:040d}"}


def _rjob(name: str, status: str, *, started: float | None = None, labels: tuple[str, ...] = (SEALED,),
          conclusion: str | None = None) -> dict:
    return {"name": name, "status": status, "labels": list(labels), "created_at": _iso(NOW - 120),
            "started_at": _iso(started) if started else None, "conclusion": conclusion}


@pytest.fixture
def labels(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, bool]]:
    got: list[tuple[int, bool]] = []

    def fake(repo: str, n: int, write, add: bool) -> bool:
        got.append((n, add))
        return n != 9666
    monkeypatch.setattr(pr_sched, "_label", fake)
    return got


def _pass(gh: Gh, prs: list[dict], **kw) -> tuple[int, list[str]]:
    summary: list[str] = []
    errors = pr_sched.pass_("o/r", prs, {SEALED: 1}, gh.read, gh.write, summary, preempt_after_s=180, stall_s=900,
                            behind=lambda p: p.get("mergeStateStatus") == "BEHIND", now=NOW, **kw)
    return errors, summary


def _pools(holder: int, holder_started: float) -> dict[str, object]:
    return {"repos/o/r/actions/runs?status=queued": {"workflow_runs": [_run(1, 3073, status="queued")]},
            "repos/o/r/actions/runs?status=in_progress": {"workflow_runs": [_run(2, holder)]},
            "repos/o/r/actions/runs/1/jobs": {"jobs": [_rjob("reviewer / model review", "queued")]},
            "repos/o/r/actions/runs/2/jobs": {"jobs": [_rjob("reviewer / model review", "in_progress",
                                                             started=holder_started)]}}


def test_the_pass_parks_a_young_holder_labelling_before_cancelling_must_fire(labels) -> None:
    gh = Gh(_pools(3080, NOW - 60))
    errors, summary = _pass(gh, [_pr(3073), _pr(3080)])
    assert labels == [(3080, True)]
    assert [w for w in gh.writes if not w.startswith("label create")] == ["api -X POST repos/o/r/actions/runs/2/cancel"]
    assert errors == 0 and any("PARKED run 2" in s for s in summary) and any("head #3073" in s for s in summary)


def test_an_old_holder_is_left_to_finish_must_not_fire(labels) -> None:
    gh = Gh(_pools(3080, NOW - 600))
    errors, _ = _pass(gh, [_pr(3073), _pr(3080)])
    assert errors == 0 and labels == [] and not any("cancel" in w for w in gh.writes)


def test_no_label_no_cancel_so_nothing_is_stranded(labels) -> None:
    gh = Gh(_pools(9666, NOW - 60))
    errors, _ = _pass(gh, [_pr(3073), _pr(9666)])
    assert errors == 1 and not any("cancel" in w for w in gh.writes)


def test_a_refused_cancel_is_an_error_naming_the_grant(labels) -> None:
    gh = Gh(_pools(3080, NOW - 60), fail=("cancel",))
    errors, summary = _pass(gh, [_pr(3073), _pr(3080)])
    assert errors == 1 and any("Actions: Read and write" in s for s in summary)


def _parked_routes(pr: int, *, deferred: bool) -> dict[str, object]:
    run = _run(50 + pr, pr, status="completed", conclusion="failure" if deferred else "cancelled")
    return {f"repos/o/r/actions/runs?head_sha={pr:040d}": {"workflow_runs": [run]},
            f"repos/o/r/actions/runs/{50 + pr}/jobs": {"jobs": [
                _rjob("reviewer / review deferred", "completed", conclusion="failure", labels=())]}}


def test_the_parked_head_is_rerun_at_once_a_deferred_review_whole(labels) -> None:
    gh = Gh(_parked_routes(3073, deferred=True))
    errors, summary = _pass(gh, [_pr(3073, labels=(pr_sched.PARKED,), state="BLOCKED")])
    assert errors == 0
    assert "api -X POST repos/o/r/actions/runs/3123/rerun" in gh.writes
    assert labels == [(3073, False)] and any("RE-RUN (queue head)" in s for s in summary)


def test_a_cancelled_run_reruns_only_its_failed_jobs(labels) -> None:
    gh = Gh(_parked_routes(3073, deferred=False))
    _pass(gh, [_pr(3073, labels=(pr_sched.PARKED,))])
    assert "api -X POST repos/o/r/actions/runs/3123/rerun-failed-jobs" in gh.writes


def test_non_heads_refill_one_per_pass_in_landing_order(labels) -> None:
    routes = {**_parked_routes(3080, deferred=True), **_parked_routes(3081, deferred=True)}
    gh = Gh(routes)
    _pass(gh, [_pr(3073), _pr(3081, labels=(pr_sched.PARKED,)), _pr(3080, labels=(pr_sched.PARKED,))])
    reruns = [w for w in gh.writes if w.endswith("/rerun")]
    assert reruns == ["api -X POST repos/o/r/actions/runs/3130/rerun"]


def test_a_non_head_waits_while_the_head_needs_the_pool_must_not_fire(labels) -> None:
    routes = {**_pools(0, NOW - 600), **_parked_routes(3080, deferred=True)}
    gh = Gh(routes)
    _, summary = _pass(gh, [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))])
    assert not any(w.endswith("/rerun") for w in gh.writes)
    assert any("waits for a free pool" in s for s in summary)


def test_a_parked_head_behind_main_is_left_to_the_update(labels) -> None:
    gh = Gh(_parked_routes(3073, deferred=True))
    _, summary = _pass(gh, [_pr(3073, labels=(pr_sched.PARKED,), state="BEHIND")])
    assert not any("rerun" in w for w in gh.writes) and any("queue's update" in s for s in summary)


def test_an_updated_pr_is_not_rerun_its_push_is_the_fresh_run(labels) -> None:
    gh = Gh(_parked_routes(3073, deferred=True))
    _pass(gh, [_pr(3073, labels=(pr_sched.PARKED,))], updated=frozenset({3073}))
    assert not any("rerun" in w for w in gh.writes)


def test_a_stale_label_is_removed(labels) -> None:
    gh = Gh({})   # nothing parked, nothing active at its head (a new push replaced the parked run)
    _pass(gh, [_pr(3080, labels=(pr_sched.PARKED,))])
    assert labels == [(3080, False)]


def test_the_label_stays_while_a_run_at_its_head_is_active_must_not_fire(labels) -> None:
    # that run may be the admission about to end parked: dropping the label now would strand it
    run = _run(77, 3080, status="in_progress")
    gh = Gh({f"repos/o/r/actions/runs?head_sha={3080:040d}": {"workflow_runs": [run]}})
    _pass(gh, [_pr(3080, labels=(pr_sched.PARKED,))])
    assert labels == []


def test_an_updated_pr_loses_the_label_at_once(labels) -> None:
    gh = Gh(_parked_routes(3080, deferred=True))
    _pass(gh, [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))], updated=frozenset({3080}))
    assert labels == [(3080, False)] and not any("rerun" in w for w in gh.writes)


def _starving(age_s: float) -> dict[str, object]:
    routes = {**_pools(0, NOW - 600), **_parked_routes(3080, deferred=True)}
    routes[f"repos/o/r/actions/runs?head_sha={3080:040d}"]["workflow_runs"][0]["updated_at"] = _iso(NOW - age_s)
    return routes


class _Pages(list):
    """Titles page() was asked to send; `result` is what ci_kit.ntfy.page returns (set per test)."""
    result = "published (200)"


@pytest.fixture
def pages(monkeypatch: pytest.MonkeyPatch) -> _Pages:
    sent = _Pages()
    monkeypatch.setattr(pr_sched, "page", lambda title, body, click: sent.append(title) or sent.result)
    monkeypatch.setattr(pr_sched, "recent", lambda title: False)
    return sent


def test_a_starved_park_pages_once_per_head_and_the_run_stays_green_must_fire(labels, pages) -> None:
    # one standing park used to turn every pass red
    bodies: list[str] = []
    gh = Gh(_starving(3600))
    prs = [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))]
    errors, summary = _pass(gh, prs, comments=lambda r, n: bodies)
    assert errors == 0 and len(pages) == 1 and "#3080 parked" in pages[0]
    assert any(s.startswith("PARKED STARVED: #3080") and "page published" in s for s in summary)
    marker = next(w for w in gh.writes if w.startswith("pr comment 3080"))
    assert pr_sched.STARVED.format(sha=f"{3080:040d}") in marker
    bodies.append(marker)                                               # the next pass reads it back
    for _ in range(3):
        errors, summary = _pass(Gh(_starving(3600)), prs, comments=lambda r, n: bodies)
        assert errors == 0 and len(pages) == 1                          # no second page for this head
        assert any(s.startswith("PARKED STARVED: #3080") and "paged already for this head" in s for s in summary)


def test_a_new_head_of_a_starved_pr_pages_again_and_a_young_park_never_must_not_fire(labels, pages) -> None:
    old = pr_sched.STARVED.format(sha="c" * 40)
    _, summary = _pass(Gh(_starving(3600)), [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))],
                       comments=lambda r, n: [old])
    assert len(pages) == 1                                              # a marker at an OLD head is not this one's
    errors, summary = _pass(Gh(_starving(600)), [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))],
                            comments=lambda r, n: [])
    assert errors == 0 and len(pages) == 1 and not any(s.startswith("PARKED STARVED") for s in summary)


def test_an_unreadable_or_refused_marker_falls_back_to_ntfy_dedup(labels, pages, monkeypatch) -> None:
    def broken(r: str, n: int) -> list[str]:
        raise subprocess.CalledProcessError(1, "gh")
    monkeypatch.setattr(pr_sched, "recent", lambda title: True)       # paged in the last 6h
    errors, summary = _pass(Gh(_starving(3600)), [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))], comments=broken)
    assert errors == 0 and pages == [] and any("paged already (ntfy, last 6h)" in s for s in summary)


def test_a_real_pass_failure_still_turns_the_run_red_beside_a_starved_park_must_fire(labels, pages) -> None:
    # the run is red only when the pass itself failed: here the re-run of the parked HEAD is refused
    routes = {**_starving(3600), **_parked_routes(3073, deferred=True)}
    gh = Gh(routes, fail=("rerun",))
    errors, summary = _pass(gh, [_pr(3073, labels=(pr_sched.PARKED,)), _pr(3080, labels=(pr_sched.PARKED,))],
                            comments=lambda r, n: [])
    assert errors == 1 and any("parked re-run REFUSED" in s for s in summary)


def test_a_refused_head_rerun_drops_its_park_label_so_the_queue_moves_must_fire(labels, pages) -> None:
    # v1.72.0: pr_queue.blocked lets a CURRENT parked PR be the head because this pass re-runs it.
    # Refused, it would be the head every pass (main frozen): the label goes, the next pass skips it
    routes = {**_starving(3600), **_parked_routes(3073, deferred=False)}
    errors, summary = _pass(Gh(routes, fail=("rerun",)), [_pr(3073, labels=(pr_sched.PARKED,)),
                                                          _pr(3080, labels=(pr_sched.PARKED,))], comments=lambda r, n: [])
    assert errors == 1 and (3073, False) in labels
    assert any("#3073: head re-run refused" in s for s in summary)
    assert (3080, False) not in labels  # a waiting non-head keeps its park: it was never re-run


def test_a_refused_head_rerun_of_a_parked_REVIEW_keeps_its_label_must_not_fire(labels, pages) -> None:
    # a deferred / waiting / held review park unlabelled would be re-run failed-jobs-only by pr_heal
    # and `queue wait` would wait forever: it keeps the label, and the next pass re-runs it whole
    routes = {**_starving(3600), **_parked_routes(3073, deferred=True)}
    errors, summary = _pass(Gh(routes, fail=("rerun",)), [_pr(3073, labels=(pr_sched.PARKED,))], comments=lambda r, n: [])
    assert errors == 1 and (3073, False) not in labels
    assert not any("head re-run refused" in s for s in summary)


def test_a_head_rerun_that_lands_keeps_the_old_path_must_not_fire(labels, pages) -> None:
    routes = {**_starving(3600), **_parked_routes(3073, deferred=True)}
    errors, summary = _pass(Gh(routes), [_pr(3073, labels=(pr_sched.PARKED,))], comments=lambda r, n: [])
    assert errors == 0 and not any("head re-run refused" in s for s in summary)


def test_only_the_next_parked_pr_can_starve_the_rest_wait_their_turn_must_not_fire(labels) -> None:
    routes = {**_pools(0, NOW - 600), **_parked_routes(3080, deferred=True), **_parked_routes(3081, deferred=True)}
    routes[f"repos/o/r/actions/runs?head_sha={3081:040d}"]["workflow_runs"][0]["updated_at"] = _iso(NOW - 3600)
    errors, summary = _pass(Gh(routes), [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,)), _pr(3081, labels=(pr_sched.PARKED,))])
    assert errors == 0 and not any(s.startswith("PARKED STARVED") for s in summary)


def test_a_forks_run_is_never_attributed_to_our_branch_of_the_same_name() -> None:
    run = {**_run(5, 3080), "pull_requests": [], "head_repository": {"full_name": "someone/r"}}
    assert pr_sched.pr_of(run, {"b3080": 3080}, "o/r") == 0
    assert pr_sched.pr_of({**run, "head_repository": {"full_name": "o/r"}}, {"b3080": 3080}, "o/r") == 3080


def test_a_train_job_is_never_preempted(labels) -> None:
    train = {**_pr(3090, armed=False), "headRefName": "train/1"}
    routes = _pools(3090, NOW - 30)
    routes["repos/o/r/actions/runs?status=in_progress"]["workflow_runs"][0]["head_branch"] = "train/1"
    gh = Gh(routes)
    _pass(gh, [_pr(3073), train])
    assert not any("cancel" in w for w in gh.writes) and labels == []


def _train_waits(holder: int) -> dict[str, object]:
    """Train #3090 (train/1) has a job QUEUED on the pool; PR `holder` holds it, started 60s ago."""
    routes = _pools(holder, NOW - 60)
    routes["repos/o/r/actions/runs?status=queued"]["workflow_runs"][0].update(
        head_branch="train/1", pull_requests=[], head_sha=f"{3090:040d}")
    return routes


def test_a_merge_train_waiting_on_a_pool_preempts_a_young_non_head_must_fire(labels) -> None:
    # the member head #3073 has no job anywhere, so before v1.79.0 nothing yielded to the train.
    # dies to: pass_ scheduling only the member head
    train = {**_pr(3090, armed=False), "headRefName": "train/1"}
    gh = Gh(_train_waits(3080))
    errors, summary = _pass(gh, [_pr(3073), _pr(3080), train])
    assert labels == [(3080, True)] and "api -X POST repos/o/r/actions/runs/2/cancel" in gh.writes
    assert errors == 0 and any("merge train #3090 waiting on sealed" in x for x in summary)


def test_a_merge_train_with_nothing_queued_preempts_nothing_must_not_fire(labels) -> None:
    train = {**_pr(3090, armed=False), "headRefName": "train/1"}
    routes = _pools(3080, NOW - 60)
    routes["repos/o/r/actions/runs?status=queued"] = {"workflow_runs": []}
    gh = Gh(routes)
    _pass(gh, [_pr(3073), _pr(3080), train])
    assert labels == [] and not any("cancel" in w for w in gh.writes)


def test_the_parked_head_reruns_at_once_while_the_train_waits_must_fire(labels) -> None:
    # reviewer 1130 F1 (reproduced): the head was held while the train waited on ANY pool, and a later
    # PR's review took the free review pool first. dies to: a head hold on train demand in _refill
    train = {**_pr(3090, armed=False), "headRefName": "train/1"}
    head = _pr(3073, labels=(pr_sched.PARKED,))
    gh = Gh({**_train_waits(0), **_parked_routes(3073, deferred=True)})
    _pass(gh, [head, train])
    assert "api -X POST repos/o/r/actions/runs/3123/rerun" in gh.writes


def test_the_member_heads_young_job_is_never_preempted_for_the_train_must_not_fire(labels) -> None:
    # reviewer 1130 F3/F4: preempting the head spent its MAX_ATTEMPT budget, and counting it as a
    # holder turned a normal train+head overlap red. dies to: the head's jobs left preemptible in ts
    train = {**_pr(3090, armed=False), "headRefName": "train/1"}
    gh = Gh(_train_waits(3073))
    errors, summary = _pass(gh, [_pr(3073), train])
    assert labels == [] and not any("cancel" in w for w in gh.writes)
    assert errors == 0 and not any(x.startswith("HEAD STARVED") for x in summary)


def test_admission_counts_any_open_trains_demand_like_the_pass_must_fire(monkeypatch, tmp_path) -> None:
    # reviewer 1130 F5: a stale lower train left open beside a live higher one. Admission read only
    # the lowest, the pass mapped every train onto it: one admitted what the other preempted
    stale, live = ({**_pr(n, armed=False), "headRefName": f"train/{n}"} for n in (3085, 3090))
    got = _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080), stale, live], demand_of={3090: True})
    assert got["defer"] == "true" and "merge train #3090" in got["why"]


# ── out-of-queue merges ───────────────────────────────────────────────────────────────────────
def _oq(merged: list[int], *, behind_by: int = 0, head: int = 3073, ref: str = "b", login: str = "agent",
        armed: bool = False) -> str:
    gh = Gh({"repos/o/r/commits/sha1/pulls": [{"number": n, "merged_at": "x", "head": {"ref": f"{ref}{n}"},
                                                "user": {"login": login},
                                                "auto_merge": {"merge_method": "squash"} if armed else None}
                                               for n in merged],
             "repos/o/r/compare/": {"behind_by": behind_by}})
    return pr_sched.out_of_queue("o/r", [_pr(head), _pr(3090)], "b" * 40, "sha1", gh.read)


def test_a_later_pr_merged_past_an_in_flight_head_pages_must_fire() -> None:
    assert "#3080" in _oq([3080])


def test_an_unarmed_renovate_merge_pages_whatever_its_number_td3072_must_fire() -> None:
    # #3072 (Renovate merging ITSELF, never armed) landed past head #3073, 03:53Z 11-14; so does a
    # CLEAN Renovate PR an outside reconciler lands unarmed. dies to: dropping the unarmed-Renovate clause
    assert "#3072" in _oq([3072], ref="renovate/x-")
    assert "#3072" in _oq([3072], login="renovate[bot]")


def test_an_armed_renovate_merge_was_the_head_itself_must_not_fire() -> None:
    # since v1.32.0 ci_kit/pr_renovate.py arms Renovate's automerge PRs and they land as queue members:
    # paging every Renovate merge would page the head's own landing. dies to: ignoring `auto_merge`
    assert _oq([3072], ref="renovate/x-", login="renovate[bot]", armed=True) == ""
    assert "#3080" in _oq([3080], ref="renovate/x-", armed=True)   # past the head: still out of turn


def test_the_heads_own_landing_a_train_or_a_stale_head_does_not_page_must_not_fire() -> None:
    assert _oq([3072]) == ""             # an armed lower PR was the head itself (closed now)
    assert _oq([3080], ref="train/") == ""    # a train landing IS the queue
    assert _oq([3080], behind_by=3) == ""   # the head was not in flight against the old main



def test_a_skipped_red_head_hands_the_watch_to_the_pr_that_can_land_must_fire() -> None:
    # #3073 red (skipped by the hold): #3080 is the head in flight, and #3085 landing past it pages
    gh = Gh({"repos/o/r/commits/sha1/pulls": [{"number": 3085, "merged_at": "x", "head": {"ref": "b3085"},
                                                "user": {"login": "agent"}}],
             "repos/o/r/compare/": {"behind_by": 0}})
    prs = [_pr(3073), _pr(3080), _pr(3085)]
    assert "#3085" in pr_sched.out_of_queue("o/r", prs, "b" * 40, "sha1", gh.read, frozenset({3073}))
    assert pr_queue.head(prs, frozenset({3073}))["number"] == 3080


def test_a_head_red_only_by_cancelled_runs_was_never_in_flight_must_not_fire() -> None:
    # 2nd review, finding 1 (repeat): parked #3079 (cancelled runs) skipped while current; #3084 held
    # success and merged; the push pass sees #3079 BEHIND and the head -- the hold allowed that merge
    gh = Gh({"repos/o/r/commits/sha1/pulls": [{"number": 3084, "merged_at": "x", "head": {"ref": "b3084"},
                                                "user": {"login": "agent"}}],
             "repos/o/r/compare/": {"behind_by": 0}})
    cancelled = [{"__typename": "CheckRun", "name": "model review", "status": "COMPLETED", "conclusion": "CANCELLED"}]
    prs = [_pr(3079, statusCheckRollup=cancelled, labels=(pr_sched.PARKED,))]
    assert pr_sched.out_of_queue("o/r", prs, "b" * 40, "sha1", gh.read) == ""

# ── the review gate's admission CLI ───────────────────────────────────────────────────────────
def _admit(monkeypatch: pytest.MonkeyPatch, tmp_path, prs: list[dict], *, edit_rc: int = 0, demand: bool = True,
           argv: tuple[str, ...] = (), label: str | None = "PR queue: parked", pool: str = SEALED,
           seen: list[str] | None = None, demand_of: dict[int, bool] | None = None) -> dict[str, str]:
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    def run(cmd, **_):
        if cmd[:3] == ["gh", "pr", "list"]:  # no rollup: the review gate's token cannot read check runs
            assert "statusCheckRollup" not in " ".join(cmd)
            rows = [{**p, "baseRefName": p.get("baseRefName", "main")} for p in prs]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(rows), "")
        if cmd[:3] == ["gh", "api", "repos/o/r"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"default_branch": "main"}), "")
        if cmd[:3] == ["gh", "pr", "edit"]:
            return subprocess.CompletedProcess(cmd, edit_rc, "", "no such label")
        if cmd[:3] == ["gh", "label", "list"]:
            got = [] if label is None else [{"name": pr_sched.PARKED, "description": label}]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(got), "")
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(pr_admit.subprocess, "run", run)
    def hd(_r, h, p, *_):
        if seen is not None:
            seen.append(p)
        return demand if demand_of is None else demand_of.get(int(h["number"]), False)
    monkeypatch.setattr(pr_admit, "head_demand", hd)
    pr_admit.admit_main(["--repo", "o/r", "--pr", "3080", "--pool", pool, *argv])
    return dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())


def test_admission_parks_a_later_pr_and_labels_it_must_fire(monkeypatch, tmp_path) -> None:
    got = _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080)])
    assert got["defer"] == "true" and got["head"] == "3073"


def test_admission_parks_for_a_waiting_merge_train_must_fire(monkeypatch, tmp_path) -> None:
    # the live shape: head #3073 needs nothing (it rides), train #3090 waits on the pool
    train = {**_pr(3090, armed=False), "headRefName": "train/1"}
    got = _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080), train], demand_of={3090: True})
    assert got["defer"] == "true" and "merge train #3090" in got["why"]
    got = _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080), train], demand_of={})
    assert got["defer"] == "false" and "work-conserving" in got["why"]


def test_admission_reads_a_json_label_list_pool_by_its_last_label_must_fire(monkeypatch, tmp_path) -> None:
    # a runs-on list (v1.40.0): the scheduler's pool is its LAST label, never the raw JSON text
    for pool in ('["self-hosted","sealed"]', '"sealed"', SEALED):
        seen: list[str] = []
        got = _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080)], pool=pool, seen=seen)
        assert seen == [SEALED] and got["defer"] == "true", (pool, seen)


@pytest.mark.parametrize("pool", ["[not json", "[]", '["self-hosted", 7]', '{"group": "g"}', '"two words"', "'sealed'"])
def test_admission_refuses_a_pool_that_names_no_label_must_fire(monkeypatch, tmp_path, capsys, pool: str) -> None:
    # F4: never read as '' ("not scarce", silently admitted) nor as quoted text no runner carries.
    # exit 2 before any look; the workflow's `|| printf defer=false` fallback then runs the review
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    def run(*a, **k):
        raise AssertionError("looked although the pool was refused")
    monkeypatch.setattr(pr_admit.subprocess, "run", run)
    assert pr_admit.admit_main(["--repo", "o/r", "--pr", "3080", "--pool", pool]) == 2
    err = capsys.readouterr().out.strip().splitlines()
    assert len(err) == 1 and err[0].startswith("::error title=pr-admit::--pool "), err
    assert not out.exists()


@pytest.mark.parametrize(("raw", "want"), [
    ("", ""), ("  ", ""), ("home-sealed", "home-sealed"), (" sealed ", "sealed"), ('"sealed"', "sealed"),
    ('["self-hosted","home-sealed"]', "home-sealed"), ('["sealed"]', "sealed"), ('[" sealed "]', "sealed"),
])
def test_pool_label(raw: str, want: str) -> None:
    assert pr_admit.pool_label(raw) == want


@pytest.mark.parametrize("raw", [
    "[not json", "[]", '[""]', '["self-hosted", 7]', '["self-hosted", null]', '["a", ["b"]]', '{"a": 1}',
    '"unterminated', '""', '"two words"', "'sealed'", "two words", "sealed,heavy", '"[\\"x\\"]"', "[7]",
])
def test_pool_label_refuses_what_names_no_label_must_fire(raw: str) -> None:
    with pytest.raises(pr_admit.PoolError, match="--pool"):
        pr_admit.pool_label(raw)


def test_admission_skips_a_conflicting_or_stacked_lowest_pr_like_the_hold_must_fire(monkeypatch, tmp_path) -> None:
    for low in (_pr(3070, state="DIRTY"), _pr(3070, state="UNKNOWN", mergeable="CONFLICTING"), _pr(3070, baseRefName="b1")):
        got = _admit(monkeypatch, tmp_path, [low, _pr(3073), _pr(3080)])
        assert got["head"] == "3073"


def test_admission_runs_when_it_cannot_label_or_cannot_look_or_was_parked_enough_must_not_fire(monkeypatch, tmp_path) -> None:
    assert _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080)], edit_rc=1)["defer"] == "false"
    assert _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080)], argv=("--attempt", "4"))["defer"] == "false"
    assert _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080)], demand=False)["defer"] == "false"


def test_admission_parks_nothing_while_the_scheduler_is_off_must_not_fire(monkeypatch, tmp_path) -> None:
    # a label made while the push token could re-run, then the grant was lost (a rotated PAT)
    off = _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080)], label=pr_sched.PARKED_OFF)
    assert off["defer"] == "false" and "off" in off["why"]
    assert _admit(monkeypatch, tmp_path, [_pr(3073), _pr(3080)], label=None)["defer"] == "false"

    def boom(*a, **k):
        raise subprocess.CalledProcessError(1, "gh")
    monkeypatch.setattr(pr_admit.subprocess, "run", boom)
    pr_admit.admit_main(["--repo", "o/r", "--pr", "3080", "--pool", SEALED])
    assert (tmp_path / "out").read_text(encoding="utf-8").splitlines()[-3] == "defer=false"


def test_capacity_parses_or_refuses() -> None:
    assert pr_sched.capacity_of("") == {}
    assert pr_sched.capacity_of('{"sealed": 1, "heavy": 1}') == {"sealed": 1, "heavy": 1}
    for bad in ('["sealed"]', '{"sealed": 0}', '{"sealed": "1"}', "nope"):
        with pytest.raises(ValueError):
            pr_sched.capacity_of(bad)


# ── pr_autoupdate: the head is updated the moment its verdict is recorded ─────────────────────
def _head_first(monkeypatch: pytest.MonkeyPatch, head: dict, *, settled: bool = True, scarce: bool = True,
                why: str = "behind, checks still running (an update would cancel them)") -> tuple[int | None, pr_queue.Plan]:
    import ci_kit.pr_autoupdate as upd
    monkeypatch.setattr(pr_sched, "review_settled", lambda *a: settled)
    other = _pr(3080, state="BEHIND")
    q = pr_queue.Plan(update=[other], held=[(head, why)])
    opts = upd.Options(scarce=((SEALED, 1),) if scarce else ())
    return upd._head_first("o/r", [head, other], q, opts, []), q


def test_a_behind_head_with_its_verdict_recorded_is_updated_first_must_fire(monkeypatch) -> None:
    n, q = _head_first(monkeypatch, _pr(3073, state="BEHIND"))
    assert n == 3073 and q.update[0]["number"] == 3073 and q.held == []


def test_the_head_waits_for_a_verdict_its_own_red_or_the_switch_must_not_fire(monkeypatch) -> None:
    assert _head_first(monkeypatch, _pr(3073, state="BEHIND"), settled=False)[0] is None
    assert _head_first(monkeypatch, _pr(3073, state="BEHIND"), scarce=False)[0] is None
    assert _head_first(monkeypatch, _pr(3073, state="BEHIND"),
                       why="behind, a check is failing on its head (the author's fix re-queues it)")[0] is None
    assert _head_first(monkeypatch, _pr(3073, state="BLOCKED"))[0] is None   # current: nothing to update


def test_replay_td3078_head_behind_with_unit_running_on_the_stale_base_is_updated_now_must_fire(monkeypatch) -> None:
    # #3078, 05:26Z 11-14: queue head, review verdict RECORDED, BEHIND main (its author pushed a
    # fix on a base missing #3077) while `unit tests` ran on that stale head -- a result worthless for
    # merging. The serial queue held it ("checks still running") until unit finished, then updated,
    # then ran unit again; the coordinator queue-jumped it by hand. The head goes first, NOW.
    import ci_kit.pr_autoupdate as upd
    rollup = [{"name": "unit tests", "status": "IN_PROGRESS", "conclusion": None},
              {"name": "review gate", "status": "COMPLETED", "conclusion": "SUCCESS"}]
    head = {**_pr(3078, state="BEHIND"), "statusCheckRollup": rollup}
    later = {**_pr(3080, state="BEHIND"), "statusCheckRollup": [{"name": "unit tests", "status": "COMPLETED",
                                                                   "conclusion": "SUCCESS"}]}
    q = pr_queue.plan([head, later], 1, ("unit tests", "review gate"))
    assert any(p is head and "running" in why for p, why in q.held)   # the old rule: wait for unit
    review_run = {**_run(9, 3078, status="in_progress"), "head_branch": "b3078"}
    gh = Gh({"repos/o/r/actions/runs?status=queued": {"workflow_runs": []},
             "repos/o/r/actions/runs?status=in_progress": {"workflow_runs": [review_run]},
             "repos/o/r/actions/runs/9/jobs": {"jobs": [_rjob("reviewer / review", "completed", labels=()),
                                                         _rjob("reviewer / record verdict", "completed", labels=())]}})
    monkeypatch.setattr(upd, "_gh_read", gh.read)
    summary: list[str] = []
    n = upd._head_first("o/r", [head, later], q, upd.Options(scarce=((SEALED, 1),)), summary)
    assert n == 3078 and q.update[0] is head and not any(p is head for p, _ in q.held)
    assert any("updated first" in s for s in summary)


def test_replay_td3078_but_the_verdict_still_owed_waits_must_not_fire(monkeypatch) -> None:
    import ci_kit.pr_autoupdate as upd
    head = {**_pr(3078, state="BEHIND"), "statusCheckRollup": [{"name": "review gate", "status": "IN_PROGRESS"}]}
    q = pr_queue.plan([head], 1, ("review gate",))
    review_run = {**_run(9, 3078, status="in_progress"), "head_branch": "b3078"}
    gh = Gh({"repos/o/r/actions/runs?status=in_progress": {"workflow_runs": [review_run]},
             "repos/o/r/actions/runs/9/jobs": {"jobs": [_rjob("reviewer / review", "completed", labels=()),
                                                         _rjob("reviewer / model review", "in_progress")]}})
    monkeypatch.setattr(upd, "_gh_read", gh.read)
    assert upd._head_first("o/r", [head], q, upd.Options(scarce=((SEALED, 1),)), []) is None


def test_a_token_without_actions_write_parks_nothing_and_creates_no_label_must_fire(labels) -> None:
    # PR_UPDATE_TOKEN's documented grant is Actions: READ; a park it cannot re-run strands the PR
    routes = {**_pools(3080, NOW - 30), "repos/o/r/actions/runs?status=completed": {"workflow_runs": [{"id": 5}]}}
    gh = Gh(routes, fail=("runs/5/cancel",))
    errors, summary = _pass(gh, [_pr(3073), _pr(3080)])
    assert errors >= 1 and any(s.startswith("SCHEDULER OFF") for s in summary)
    assert not any(w.startswith("label create") for w in gh.writes)       # admission cannot add it
    assert [w for w in gh.writes if "cancel" in w] == ["api -X POST repos/o/r/actions/runs/5/cancel"]
    assert labels == []
    assert f"label edit {pr_sched.PARKED} -R o/r --description {pr_sched.PARKED_OFF}" in gh.writes


def test_the_probe_with_the_grant_is_a_no_op_409_and_the_pass_parks_must_not_fire(labels) -> None:
    routes = {**_pools(3080, NOW - 30), "repos/o/r/actions/runs?status=completed": {"workflow_runs": [{"id": 5}]}}
    gh = Gh(routes)
    gh.write = _conflict_on(gh.write, "runs/5/cancel")
    errors, summary = _pass(gh, [_pr(3073), _pr(3080)])
    assert errors == 0 and not any(s.startswith("SCHEDULER OFF") for s in summary)
    assert "api -X POST repos/o/r/actions/runs/2/cancel" in gh.writes and labels == [(3080, True)]


def _conflict_on(write, path: str):
    def w(*args: str, **kw: object) -> subprocess.CompletedProcess:
        got = write(*args, **kw)
        if path in " ".join(args):
            return subprocess.CompletedProcess(args, 1, "", "HTTP 409: Cannot cancel a workflow run that is completed.")
        return got
    return w


# ── v1.35.0: `review deferred` and `record verdict` are STEPS of the gate's `verdict` job ────
STEP_PARK = {"name": "reviewer / verdict", "conclusion": "failure",
             "steps": [{"name": "Run re-actors/alls-green@b5b5b37504aa4183270bd3d855c52a67f212be35", "conclusion": "success"},
                       {"name": "review deferred", "conclusion": "failure"},
                       {"name": "The review's own verdict", "conclusion": "skipped"}]}


def test_a_park_as_the_verdict_jobs_step_is_parked_must_fire() -> None:
    assert redclass.job_class(STEP_PARK)[0] == redclass.PARKED
    assert pr_sched._deferred(STEP_PARK) and pr_sched._deferred(DEFERRED)        # both shapes, old runs too


def test_a_verdict_job_red_on_anything_besides_the_park_is_judgment_must_not_fire() -> None:
    both = {**STEP_PARK, "steps": [*STEP_PARK["steps"], {"name": "Comment on the PR", "conclusion": "failure"}]}
    assert redclass.job_class(both)[0] == redclass.JUDGMENT
    red = {**STEP_PARK, "steps": [{"name": "The review's own verdict", "conclusion": "failure"}]}
    assert redclass.job_class(red)[0] != redclass.PARKED and not pr_sched._deferred(red)
    assert not pr_sched._deferred({**STEP_PARK, "conclusion": "success"})


def test_a_skipped_deferred_step_in_a_red_verdict_job_is_not_a_park_must_not_fire() -> None:
    # the step NAME is present but did not fail: the job is red for its own verdict, not parked
    skipped = {**STEP_PARK, "steps": [{"name": "review deferred", "conclusion": "skipped"},
                                      {"name": "The review's own verdict", "conclusion": "failure"}]}
    assert not pr_sched._deferred(skipped)
    assert redclass.job_class(skipped)[0] == redclass.JUDGMENT


def test_a_failed_best_effort_upload_beside_the_park_stays_parked_must_fire() -> None:
    # continue-on-error upload listed as `failure` by the jobs API: still the queue's park, not JUDGMENT
    up = {**STEP_PARK, "steps": [{"name": "upload the verdict record", "conclusion": "failure"},
                                 *STEP_PARK["steps"]]}
    assert redclass.job_class(up)[0] == redclass.PARKED and pr_sched._deferred(up)
    alone = {**STEP_PARK, "steps": [{"name": "upload the verdict record", "conclusion": "failure"}]}
    assert redclass.job_class(alone)[0] != redclass.PARKED and not pr_sched._deferred(alone)


def test_the_parked_run_is_found_by_its_step(labels) -> None:
    run = _run(50 + 3073, 3073, status="completed", conclusion="failure")
    gh = Gh({f"repos/o/r/actions/runs?head_sha={3073:040d}": {"workflow_runs": [run]},
             f"repos/o/r/actions/runs/{50 + 3073}/jobs": {"jobs": [{**STEP_PARK, "status": "completed"}]}})
    errors, _ = _pass(gh, [_pr(3073, labels=(pr_sched.PARKED,))])
    assert errors == 0 and f"api -X POST repos/o/r/actions/runs/{50 + 3073}/rerun" in gh.writes


@pytest.mark.parametrize("verdict,settled", [("completed", True), ("in_progress", False), ("queued", False)])
def test_the_review_is_settled_when_its_verdict_job_is(verdict: str, settled: bool) -> None:
    review_run = {**_run(9, 3078, status="in_progress"), "head_branch": "b3078"}
    gh = Gh({"repos/o/r/actions/runs?status=queued": {"workflow_runs": []},
             "repos/o/r/actions/runs?status=in_progress": {"workflow_runs": [review_run]},
             "repos/o/r/actions/runs/9/jobs": {"jobs": [_rjob("reviewer / review", "completed", labels=()),
                                                         _rjob("reviewer / verdict", verdict, labels=())]}})
    assert pr_sched.review_settled("o/r", "b3078", gh.read) is settled


@pytest.mark.parametrize("result", ["NTFY_URL unset: NOT pushed", "push FAILED: <urlopen error refused>"])
def test_an_undelivered_starved_page_is_red_and_writes_no_marker_must_fire(labels, pages, result) -> None:
    # a verdict computed is not a verdict delivered: no page, no marker -- the run is red, as before v1.35.0
    pages.result = result
    gh = Gh(_starving(3600))
    errors, summary = _pass(gh, [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))], comments=lambda r, n: [])
    assert errors == 1 and len(pages) == 1
    assert not any(w.startswith("pr comment 3080") for w in gh.writes)
    assert any(s.startswith("PARKED STARVED: #3080") and "page NOT delivered" in s for s in summary)
    # and the next pass tries again (nothing says "paged already")
    errors, _ = _pass(Gh(_starving(3600)), [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))], comments=lambda r, n: [])
    assert errors == 1 and len(pages) == 2


def test_a_published_page_whose_marker_is_refused_falls_back_to_ntfy_recent_must_not_fire(
        labels, pages, monkeypatch) -> None:
    gh = Gh(_starving(3600), fail=("pr comment",))
    errors, summary = _pass(gh, [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))], comments=lambda r, n: [])
    assert errors == 0 and len(pages) == 1 and any("marker refused" in s for s in summary)
    monkeypatch.setattr(pr_sched, "recent", lambda title: title == pages[0])   # ntfy now holds that title
    errors, summary = _pass(Gh(_starving(3600), fail=("pr comment",)), [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,))],
                            comments=lambda r, n: [])
    assert errors == 0 and len(pages) == 1 and any("paged already (ntfy, last 6h)" in s for s in summary)


def test_a_parked_pr_red_outside_its_parked_runs_refills_last_must_fire(labels) -> None:
    # A consumer's #3268 (2026-11-28): lint red on a missing script, lowest number, took each pass's one
    # refill while #3275 (its fix) sat parked. dies to: refilling in bare landing order
    routes = {**_parked_routes(3080, deferred=True), **_parked_routes(3081, deferred=True)}
    red = [{"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"}]
    gh = Gh(routes)
    _, summary = _pass(gh, [_pr(3073), {**_pr(3080, labels=(pr_sched.PARKED,)), "statusCheckRollup": red},
                            _pr(3081, labels=(pr_sched.PARKED,))])
    assert [w for w in gh.writes if w.endswith("/rerun")] == ["api -X POST repos/o/r/actions/runs/3131/rerun"]
    assert any(s.startswith("#3080: parked") and "red outside its parked run(s): lint" in s for s in summary), summary


def test_a_red_that_is_the_parks_own_job_keeps_landing_order_must_not_fire(labels) -> None:
    # the parked run's own failed job (review deferred) or a CANCELLED check is the park, not a red
    routes = {**_parked_routes(3080, deferred=True), **_parked_routes(3081, deferred=True)}
    own = [{"__typename": "CheckRun", "name": "reviewer / review deferred", "status": "COMPLETED", "conclusion": "FAILURE"},
           {"__typename": "CheckRun", "name": "unit tests", "status": "COMPLETED", "conclusion": "CANCELLED"}]
    gh = Gh(routes)
    _pass(gh, [_pr(3073), {**_pr(3080, labels=(pr_sched.PARKED,)), "statusCheckRollup": own},
               _pr(3081, labels=(pr_sched.PARKED,))])
    assert [w for w in gh.writes if w.endswith("/rerun")] == ["api -X POST repos/o/r/actions/runs/3130/rerun"]


def test_a_label_that_cannot_be_created_names_why_must_fire(labels, capsys: pytest.CaptureFixture[str]) -> None:
    # 2026-11-28 trade-data run 46175161526: "could not create the `queue:parked` label" with the cause
    # dropped, so the one red in 40 runs could not be examined. The write's own words ride the error.
    gh = Gh({}, fail=("label create",))
    errors, _ = _pass(gh, [_pr(3073)])
    out = capsys.readouterr().out
    assert errors == 1
    assert "could not create the `queue:parked` label (HTTP 403: Resource not accessible)" in out


def test_ensure_label_is_quiet_when_the_label_exists_must_not_fire() -> None:
    assert pr_sched.ensure_label("o/r", Gh({}).write) == ""


# ── per-pool room for a review park (v1.79.0) ──────────────────────────────────────────────────
HEAVY = "heavy"


def _heavy_busy_review_parked(*, sealed_queued: bool = False, ci_park_too: bool = False) -> dict[str, object]:
    """Head #3073 needs nothing; #3081's unit job QUEUED on heavy (admitted, work-conserving); #3080
    parked with a deferred REVIEW run (and, `ci_park_too`, a CI run waiting on the wait label)."""
    queued = [_run(1, 3081, status="queued")] + ([_run(4, 3082, status="queued")] if sealed_queued else [])
    routes: dict[str, object] = {
        "repos/o/r/actions/runs?status=queued": {"workflow_runs": queued},
        "repos/o/r/actions/runs/1/jobs": {"jobs": [_rjob("unit tests", "queued", labels=(HEAVY,))]},
        "repos/o/r/actions/runs/4/jobs": {"jobs": [_rjob("reviewer / model review", "queued")]},
        **_parked_routes(3080, deferred=True)}
    if ci_park_too:
        ci = {**_run(60, 3080, status="queued", wf=8)}
        routes[f"repos/o/r/actions/runs?head_sha={3080:040d}"]["workflow_runs"].append(ci)
        routes["repos/o/r/actions/runs/60/jobs"] = {"jobs": [_rjob("unit tests", "queued", labels=(pr_parkwait.WAIT_LABEL,))]}
    return routes


def _pass2(gh: Gh, prs: list[dict], review_pool: str) -> list[str]:
    summary: list[str] = []
    pr_sched.pass_("o/r", prs, {SEALED: 1, HEAVY: 1}, gh.read, gh.write, summary, preempt_after_s=180, stall_s=900,
                   behind=lambda p: p.get("mergeStateStatus") == "BEHIND", now=NOW, review_pool=review_pool)
    return summary


def test_a_parked_review_refills_when_the_review_pool_is_free_though_heavy_is_busy_must_fire(labels) -> None:
    # a consumer 2026-11-30 19:36-20:11Z: heavy never empty, so every BEHIND PR's review stayed parked
    # ("waits for a free pool") and the merge train saw 1 candidate. dies to: refill on global room only
    prs = [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,)), _pr(3081)]
    gh = Gh(_heavy_busy_review_parked())
    summary = _pass2(gh, prs, SEALED)
    assert "api -X POST repos/o/r/actions/runs/3130/rerun" in gh.writes
    assert labels == [(3080, False)] and any("review pool free" in x for x in summary)


def test_a_parked_review_waits_with_no_review_pool_or_a_busy_one_must_not_fire(labels) -> None:
    prs = [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,)), _pr(3081)]
    for routes, pool in ((_heavy_busy_review_parked(), ""), (_heavy_busy_review_parked(sealed_queued=True), SEALED)):
        gh = Gh(routes)
        summary = _pass2(gh, prs, pool)
        assert not any("rerun" in w for w in gh.writes), pool
        assert any("waits for a free pool" in x for x in summary), pool


def test_only_the_review_park_refills_and_the_label_stays_for_the_ci_park_must_fire(labels) -> None:
    prs = [_pr(3073), _pr(3080, labels=(pr_sched.PARKED,)), _pr(3081)]
    gh = Gh(_heavy_busy_review_parked(ci_park_too=True))
    summary = _pass2(gh, prs, SEALED)
    assert [w for w in gh.writes if "rerun" in w] == ["api -X POST repos/o/r/actions/runs/3130/rerun"]
    assert (3080, False) not in labels and any("1 other parked run(s) wait" in x for x in summary)


def test_a_review_pool_that_is_no_scarce_pool_is_refused_must_fire(monkeypatch) -> None:
    monkeypatch.setenv("CI_KIT_REVIEW_POOL", "home-seald")
    with pytest.raises(SystemExit) as e:
        pr_autoupdate.main(["--repo", "o/r", "--scarce-pools", '{"home-sealed": 1}'])
    assert e.value.code == 2


def test_an_unset_review_pool_beside_a_scheduler_says_so_must_fire(monkeypatch, capsys) -> None:
    # reviewer 1130 F2: unset, review_room is always False and nothing said the fix was off
    import argparse
    monkeypatch.delenv("CI_KIT_REVIEW_POOL", raising=False)
    assert pr_autoupdate._review_pool((("home-sealed", 1),), argparse.ArgumentParser(), "review-gate.yml") == ""
    assert "::notice::review-pool is unset" in capsys.readouterr().out
    assert pr_autoupdate._review_pool((), argparse.ArgumentParser(), "review-gate.yml") == ""
    assert capsys.readouterr().out == ""   # no scheduler: nothing to say


def test_a_set_review_pool_with_the_scheduler_off_is_ignored_must_not_fire(monkeypatch) -> None:
    # re-review 1130 A: emptying scarce-pools (the off-switch) with review-pool still set exited 2 and
    # stopped the whole updater. dies to: validating the pool against an empty scarce set
    import argparse
    monkeypatch.setenv("CI_KIT_REVIEW_POOL", "home-sealed")
    assert pr_autoupdate._review_pool((), argparse.ArgumentParser(), "review-gate.yml") == ""
