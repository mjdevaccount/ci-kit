"""`required-checks` / `train-tests` parsing: a comma inside `( )` is part of a check name.

GitHub names a matrix job `pytest (ubuntu-latest, 3.12)`. A plain split(",") cut it into
`pytest (ubuntu-latest` and `3.12)`, two names no check ever matches, so a consumer with matrix
jobs could not list them at all (v1.79.1)."""
from __future__ import annotations

from ci_kit import pr_queue
from ci_kit.merge_train import policy


def test_a_matrix_name_survives_whole() -> None:
    raw = "lint,pytest (ubuntu-latest, 3.12),pytest (windows-latest, 3.13),gitleaks (secret scan) / scan"
    assert pr_queue.check_names(raw) == (
        "lint", "pytest (ubuntu-latest, 3.12)", "pytest (windows-latest, 3.13)", "gitleaks (secret scan) / scan")


def test_plain_names_and_blanks_unchanged() -> None:
    assert pr_queue.check_names(" test , review gate,, ") == ("test", "review gate")
    assert pr_queue.check_names("") == ()
    assert pr_queue.check_names(None) == ()


def test_train_tests_parse_the_same_way() -> None:
    assert policy.tested_from("unit tests,pytest (ubuntu-latest, 3.12)") == ("unit tests", "pytest (ubuntu-latest, 3.12)")


def test_a_matrix_required_check_reads_pending_until_it_reports() -> None:
    """The point of the fix: the queue must SEE the matrix check. Split wrongly, the name matched no
    check and a PR whose matrix leg was still running read green."""
    required = pr_queue.check_names("lint,pytest (ubuntu-latest, 3.12)")
    rollup = [{"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
              {"__typename": "CheckRun", "name": "pytest (ubuntu-latest, 3.12)", "status": "IN_PROGRESS",
               "conclusion": None}]
    assert pr_queue.check_state(rollup, required) != "green"
    rollup[1].update(status="COMPLETED", conclusion="SUCCESS")
    assert pr_queue.check_state(rollup, required) == "green"
