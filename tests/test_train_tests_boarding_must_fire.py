"""TRAIN-TESTED CHECKS (v1.74.0): a rider boards with the checks the train proves still to come.

The defect, measured on a consumer 2026-11-30: its serial queue parks every non-head PR's scarce
`unit tests`, so no waiting PR was ever green at its head and every train-kick pass said
`0 candidate(s), fewer than 2` -- while two PRs waited with `review gate` PASSED. Each test fails
on one direction: the parked rider must board WITH `train-tests`, and a rider whose own code is
red, or whose review has not passed, must NOT board even then; the train itself still needs every
required check green before it lands.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ci_kit import train_kick
from ci_kit.merge_train import cli, policy

REQ = ("lint + doc checks", "unit tests", "review gate", "image-pr-build")
TESTED = ("unit tests",)
ROOT = Path(__file__).resolve().parents[1]


def run(name: str, conclusion: str | None = "SUCCESS", status: str = "COMPLETED") -> dict:
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion,
            "completedAt": "2026-11-30T05:40:00Z"}


def parked(n: int, unit: dict | None = None, **k) -> dict:
    """The live shape of a waiting PR (consumer #3374, 06:2xZ): review gate PASSED, light checks
    green, `unit tests` CANCELLED by the queue's preemption, labelled queue:parked, BEHIND."""
    rollup = [run("lint + doc checks"), run("review gate"), run("image-pr-build", "SKIPPED"),
              {"__typename": "StatusContext", "context": "queue/position", "state": "PENDING"}]
    if unit is not False:
        rollup.append(unit or run("unit tests", "CANCELLED"))
    base = {"number": n, "title": f"t{n}", "headRefName": f"b{n}", "headRefOid": f"{n:040x}",
            "isCrossRepository": False, "baseRefName": "main", "isDraft": False, "mergeable": "MERGEABLE",
            "autoMergeRequest": {"enabledAt": "2026-11-30T05:00:00Z"}, "labels": [{"name": "queue:parked"}],
            "statusCheckRollup": rollup, "mergeStateStatus": "BEHIND"}
    base.update(k)
    return base


# ---- the rider rule, both directions

def test_the_measured_zero_without_train_tests() -> None:
    """Off (the default): the old rule, so today's 0 candidates is reproduced, not hidden."""
    cands, no = policy.candidates([parked(3373), parked(3374)], REQ)
    assert cands == []
    assert all("unit tests" in why for _, why in no)


@pytest.mark.parametrize("unit", [
    run("unit tests", "CANCELLED"),                    # the queue's preemption
    run("unit tests", None, status="QUEUED"),          # CI admission: parked on the wait label
    run("unit tests", None, status="IN_PROGRESS"),     # running when the pass looked
    False,                                             # never reported at this head
], ids=["cancelled", "parked-queued", "running", "absent"])
def test_a_parked_rider_boards_when_the_train_proves_its_unit_tests(unit) -> None:
    cands, _ = policy.candidates([parked(3373, unit), parked(3374, unit)], REQ, tested=TESTED)
    assert [c["number"] for c in cands] == [3373, 3374]


def test_a_rider_whose_own_unit_tests_FAILED_never_boards() -> None:
    p = parked(3373, run("unit tests", "FAILURE"))
    assert "red" in policy.why_not(p, REQ, tested=TESTED)


@pytest.mark.parametrize("gate", [
    run("review gate", None, status="IN_PROGRESS"),
    run("review gate", "CANCELLED"),
    run("review gate", "FAILURE"),
], ids=["review-running", "review-cancelled", "review-failed"])
def test_train_tests_never_stands_in_for_the_review(gate) -> None:
    """The review gate must pass at the rider's own head: a train never lands an unreviewed PR."""
    p = parked(3373)
    p["statusCheckRollup"] = [c for c in p["statusCheckRollup"] if c.get("name") != "review gate"] + [gate]
    assert policy.why_not(p, REQ, tested=TESTED) != ""


def test_a_light_check_still_pending_keeps_the_rider_out() -> None:
    """Only the NAMED checks may be pending: lint still running is not the train's to prove."""
    p = parked(3373)
    p["statusCheckRollup"] = [c for c in p["statusCheckRollup"] if c.get("name") != "lint + doc checks"]
    p["statusCheckRollup"].append(run("lint + doc checks", None, status="IN_PROGRESS"))
    assert "lint + doc checks" in policy.why_not(p, REQ, tested=TESTED)


def test_every_other_bar_still_holds_with_train_tests() -> None:
    for p, want in [(parked(1, autoMergeRequest=None), "armed"), (parked(2, mergeable="CONFLICTING"), "conflicts"),
                    (parked(3, isDraft=True), "draft"), (parked(4, isCrossRepository=True), "fork")]:
        assert want in policy.why_not(p, REQ, tested=TESTED)


# ---- the train still needs EVERY required check green to land

@pytest.mark.parametrize("unit", [run("unit tests", "CANCELLED"), run("unit tests", None, status="QUEUED"), False])
def test_the_train_itself_is_never_green_without_its_own_unit_tests(unit) -> None:
    train = parked(9000, unit, headRefName="train/1", labels=[])
    ph, names = policy.phase(train, "a" * 40, "a" * 40, 1.0, 90, REQ)
    assert ph == "pending" and "unit tests" in names
    green = parked(9000, run("unit tests"), headRefName="train/1", labels=[])
    assert policy.phase(green, "a" * 40, "a" * 40, 1.0, 90, REQ)[0] == "green"


# ---- a train-tested name nothing requires would be proven by nothing: refused

def test_bad_tested_refuses_an_unrequired_name_and_the_queue_status() -> None:
    assert policy.bad_tested(TESTED, REQ) == ""
    assert policy.bad_tested(("unit test",), REQ)                     # a typo
    assert policy.bad_tested(("queue/position",), ())
    assert "needs required-checks" in policy.bad_tested(("anything",), ())   # 944 F1: absent reads green
    assert policy.bad_tested(REQ, REQ)            # 944 F4: nothing left to ask at the rider's own head
    assert policy.bad_tested(("unit tests", "review gate"), REQ) == ""
    # 945 #4: the queue hold is never read, so it cannot be the one check left at a rider's head
    assert "covers every required check" in policy.bad_tested(("unit tests",), ("unit tests", "queue/position"))
    assert policy.tested_from(" unit tests , ,x ") == ("unit tests", "x")
    assert policy.tested_from(None) == ()


def test_the_train_refuses_a_bad_train_tests(monkeypatch) -> None:
    monkeypatch.setenv(policy.TESTS_ENV, "unit test")
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", ",".join(REQ))
    with pytest.raises(SystemExit) as e:
        cli.main(["--repo", "o/r", "--dry-run"])
    assert e.value.code == 2


def test_pr_autoupdate_keeps_the_queue_and_drops_only_the_kick_on_a_bad_train_tests(monkeypatch, capsys) -> None:
    """945 #3: a typo in a train-only input must not stop the scheduler, hold and heal for the repo:
    the pass RUNS with the kick off (no train workflow, no train-tests) and ends RED naming it."""
    from ci_kit import pr_autoupdate
    seen: list = []
    monkeypatch.setenv(policy.TESTS_ENV, "unit test")
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", ",".join(REQ))
    monkeypatch.setenv("CI_KIT_TRAIN_WORKFLOW", "merge-train.yml")
    for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(pr_autoupdate, "run", lambda repo, summary, relock, opts, *a: seen.append(opts) or 0)
    assert pr_autoupdate.main(["--repo", "o/r"]) == 1
    assert seen and seen[0].train_workflow == "" and seen[0].train_tests == ()
    out = capsys.readouterr().out
    assert "::error::train-tests refused" in out and "NOT KICKED" in out


# ---- the wake decision sees the same candidates

def test_train_kick_wakes_on_parked_riders_only_with_train_tests() -> None:
    prs = [parked(3373), parked(3374)]
    assert not train_kick.decide(prs, REQ, "main", [])[0]
    go, why = train_kick.decide(prs, REQ, "main", [], tested=TESTED)
    assert go and "#3373, #3374" in why


def test_every_kick_decision_prints_the_train_tests_it_used() -> None:
    """F7: pr-autoupdate's copy of train-tests is printed on every decision, so a drift from
    merge-train.yml's copy (a wake that then finds 0 candidates) is readable in the run log."""
    for tested, shown in ((TESTED, "[train-tests: unit tests]"), ((), "[train-tests: off]")):
        summary: list[str] = []
        gh = lambda *a, **k: type("D", (), {"returncode": 0, "stdout": '{"workflow_runs": []}', "stderr": ""})()  # noqa: E731
        assert train_kick.kick("o/r", "merge-train.yml", [parked(1)], REQ, "main", gh, summary, 2, tested) == 0
        assert any(shown in s for s in summary), summary


# ---- both reusable workflows pass the input through

@pytest.mark.parametrize("wf", ["merge-train.yml", "pr-autoupdate.yml"])
def test_workflows_wire_train_tests_to_the_env(wf: str) -> None:
    text = (ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    on = doc.get("on", doc.get(True))
    assert on["workflow_call"]["inputs"]["train-tests"]["default"] == ""
    assert f"{policy.TESTS_ENV}: ${{{{ inputs.train-tests }}}}" in text


# ---- 944 F6: the train must RUN a train-tested check -- SKIPPED / NEUTRAL there is no proof

def _train(unit: dict) -> dict:
    return parked(9000, unit, headRefName="train/1", labels=[])


@pytest.mark.parametrize("concl", ["SKIPPED", "NEUTRAL"])
def test_a_skipped_train_tested_check_on_the_train_is_red_not_green(concl: str) -> None:
    ph, names = policy.phase(_train(run("unit tests", concl)), "a" * 40, "a" * 40, 1.0, 90, REQ, TESTED)
    assert (ph, names) == ("unproven", ["unit tests"])  # never "red": red bisects and ejects (945 #1)
    # without train-tests the old rule stands: a skip is a pass (no rider boarded without it)
    assert policy.phase(_train(run("unit tests", concl)), "a" * 40, "a" * 40, 1.0, 90, REQ)[0] == "green"
    assert policy.phase(_train(run("unit tests")), "a" * 40, "a" * 40, 1.0, 90, REQ, TESTED)[0] == "green"


def test_unproven_needs_success_on_every_report_of_the_name() -> None:
    rollup = [run("unit tests"), run("unit tests", "SKIPPED")]
    assert policy.unproven(rollup, TESTED) == ["unit tests"]
    assert policy.unproven([run("unit tests")], TESTED) == []
    assert policy.unproven([], TESTED) == ["unit tests"]


# ---- 944 F2: a VALID train-tests reaches the pass through both entry points

def test_cli_main_forwards_a_valid_train_tests(monkeypatch) -> None:
    seen: list = []
    monkeypatch.setenv(policy.TESTS_ENV, " unit tests ")
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", ",".join(REQ))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(cli, "run", lambda o, p: seen.append(o) or 0)
    assert cli.main(["--repo", "o/r", "--dry-run"]) == 0
    assert seen[0].tested == TESTED and seen[0].required == REQ


def test_pr_autoupdate_main_forwards_a_valid_train_tests(monkeypatch) -> None:
    from ci_kit import pr_autoupdate
    seen: list = []
    monkeypatch.setenv(policy.TESTS_ENV, "unit tests")
    monkeypatch.setenv("CI_KIT_REQUIRED_CHECKS", ",".join(REQ))
    for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(pr_autoupdate, "run", lambda repo, summary, relock, opts, *a: seen.append(opts) or 0)
    assert pr_autoupdate.main(["--repo", "o/r"]) == 0
    assert seen[0].train_tests == TESTED


# ---- 944 F5: the scheduler never refills a RIDER's parked run (the train runs it)

def test_refill_leaves_a_riders_parked_run_parked(monkeypatch) -> None:
    from ci_kit import pr_sched
    from ci_kit.merge_train import RIDING
    looked: list = []
    monkeypatch.setattr(pr_sched, "parked_runs", lambda repo, p, read: looked.append(p["number"]) or ([], False))
    monkeypatch.setattr(pr_sched, "_label", lambda *a: None)
    rider = parked(3373, labels=[{"name": pr_sched.PARKED}, {"name": RIDING}])
    other = parked(3374, labels=[{"name": pr_sched.PARKED}])
    train = parked(9000, headRefName="train/1", labels=[])
    r = pr_sched.Refill(parked=set(), updated=set(), room=True, now=0.0, starve_s=3600)
    summary: list[str] = []
    pr_sched._refill("o/r", [rider, other, train], 3373, r, None, None, summary, lambda p: False)
    assert 3373 not in looked and 3374 in looked
    assert any("#3373" in s and "merge train" in s for s in summary)
    # 945 #5: a STRAY label (no train open) must not strand the PR's parked runs
    looked.clear()
    pr_sched._refill("o/r", [rider, other], 3373, r, None, None, [], lambda p: False)
    assert 3373 in looked
