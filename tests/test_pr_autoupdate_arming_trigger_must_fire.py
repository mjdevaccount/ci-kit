"""Arming auto-merge starts a queue pass -- must fire, both directions (v1.32.0).

pr-autoupdate ran on a push to main or a check workflow finishing. Arming is neither, so a newly
armed PR sat until something else moved (three consumer PRs waited for a
hand dispatch, 2026-11-14). ci-kit's own caller listens for the arm. Both jobs' guards are
EVALUATED here against each event shape, so each is proven to admit what it must and refuse what
it must:

- an arm (`pull_request: auto_merge_enabled`) runs the KICK and never the pass: that event runs
  the PR's own copy of the file, so the token job must not run there (v1.92.1);
- the kick runs for a same-repo PR only, and names no secret -- GITHUB_TOKEN, actions: write;
- a push and a dispatch run a pass; a PR's CI finishing runs one unless cancelled; main's own CI
  does not.

It was `pull_request_target` until GitHub's default Actions policy started BLOCKING that event on
public repositories (enforced 2026-12-02): every arm here ended `startup_failure`, no job ran.
"""
from __future__ import annotations

import pathlib
import re

import pytest
import yaml

WF = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows"
SELF = WF / "pr-autoupdate-self.yml"
REUSABLE = WF / "pr-autoupdate.yml"
REPO = "mjdevaccount/ci-kit"


def _on(doc: dict) -> dict:
    return doc.get("on", doc.get(True))  # PyYAML reads a bare `on` key as True


def _guard(text: str, job: str = "update") -> str:
    return " ".join(str(yaml.safe_load(text)["jobs"][job]["if"]).split())


def evaluate(expr: str, ctx: dict[str, str]) -> bool:
    """The subset of GitHub's expression language the guard uses: dotted context paths, string
    literals, == / !=, && / || and parentheses. Anything else is a test failure, not a guess."""
    py = expr.replace("&&", " and ").replace("||", " or ")

    def path(m: re.Match) -> str:
        if m.group(0) in ("and", "or"):
            return m.group(0)
        if m.group(0) not in ctx:
            raise AssertionError(f"guard reads {m.group(0)}, which this test does not model")
        return repr(ctx[m.group(0)])

    py = re.sub(r"'[^']*'|[A-Za-z_][\w.-]*", lambda m: m.group(0) if m.group(0).startswith("'")
                else path(m), py)
    return bool(eval(py, {"__builtins__": {}}))  # noqa: S307 -- the guard text, pinned in-repo


def ctx(event: str, *, run_event: str = "", conclusion: str = "", head_repo: str = "", heal_pr: str = "") -> dict:
    return {
        "inputs.heal-pr": heal_pr,
        "github.event_name": event,
        "github.repository": REPO,
        "github.event.workflow_run.event": run_event,
        "github.event.workflow_run.conclusion": conclusion,
        "github.event.pull_request.head.repo.full_name": head_repo,
    }


ARM = ctx("pull_request", head_repo=REPO)
FORK_ARM = ctx("pull_request", head_repo="someone/ci-kit")
RUNS = [
    ("a push to main", ctx("push")),
    ("a hand dispatch (and the kick's)", ctx("workflow_dispatch")),
    ("a PR's CI finished", ctx("workflow_run", run_event="pull_request", conclusion="success")),
    ("a PR's CI failed", ctx("workflow_run", run_event="pull_request", conclusion="failure")),
]
SKIPS = [
    ("an arm: the PR's own copy of the file", ARM),
    ("an arm on a FORK's PR", FORK_ARM),
    ("main's own CI finished", ctx("workflow_run", run_event="push", conclusion="success")),
    ("a superseded PR run", ctx("workflow_run", run_event="pull_request", conclusion="cancelled")),
    ("a hand heal of one PR (the `target` job feeds `heal`)", ctx("workflow_dispatch", heal_pr="7")),
]
KICK_SKIPS = [("an arm on a FORK's PR", FORK_ARM), ("a push to main", ctx("push")),
              ("a dispatch (the kick's own pass)", ctx("workflow_dispatch")),
              ("a PR's CI finished", ctx("workflow_run", run_event="pull_request", conclusion="success"))]


def _doc() -> dict:
    return yaml.safe_load(SELF.read_text(encoding="utf-8"))


def test_the_arm_is_a_pull_request_trigger_and_nothing_else():
    on = _on(_doc())
    # exactly the arm: `opened`/`synchronize` would start a kick on every PR push for nothing
    assert on["pull_request"] == {"types": ["auto_merge_enabled"]}
    # GitHub's default policy blocks it on a public repo: a startup_failure, no job (2026-12-02)
    assert "pull_request_target" not in on


@pytest.mark.parametrize(("why", "event"), RUNS, ids=[r[0] for r in RUNS])
def test_guard_admits(why: str, event: dict):
    assert evaluate(_guard(SELF.read_text(encoding="utf-8")), event), f"{why} must run a pass"


@pytest.mark.parametrize(("why", "event"), SKIPS, ids=[s[0] for s in SKIPS])
def test_guard_refuses(why: str, event: dict):
    assert not evaluate(_guard(SELF.read_text(encoding="utf-8")), event), f"{why} must not run"


def test_the_kick_runs_on_a_same_repo_arm():
    assert evaluate(_guard(SELF.read_text(encoding="utf-8"), "kick"), ARM)


@pytest.mark.parametrize(("why", "event"), KICK_SKIPS, ids=[s[0] for s in KICK_SKIPS])
def test_the_kick_runs_on_nothing_else(why: str, event: dict):
    assert not evaluate(_guard(SELF.read_text(encoding="utf-8"), "kick"), event), f"{why} must not kick"


def test_dropping_the_fork_clause_is_caught_must_fire():
    text = SELF.read_text(encoding="utf-8")
    clause = "&& github.event.pull_request.head.repo.full_name == github.repository"
    assert clause in _guard(text, "kick")
    mutant = _guard(text, "kick").replace(clause, "")
    assert evaluate(mutant, FORK_ARM), "the mutant must admit a fork, or this test proves nothing"


def test_dropping_the_pass_guard_on_an_arm_is_caught_must_fire():
    text = SELF.read_text(encoding="utf-8")
    mutant = _guard(text).replace("&& github.event_name != 'pull_request'", "")
    assert mutant != _guard(text)
    assert evaluate(mutant, ARM), "the mutant must run the pass on an arm, or this test proves nothing"


def test_the_kick_holds_github_token_only_and_dispatches_main():
    job = _doc()["jobs"]["kick"]
    assert job["permissions"] == {"actions": "write"}
    body = yaml.safe_dump(job)
    assert "secrets." not in body, "the kick runs the PR's copy of the file: it may name no secret"
    run = " ".join(s.get("run", "") for s in job["steps"])
    assert "gh workflow run pr-autoupdate-self.yml" in run and '--ref "$BASE"' in run
    assert not any(str(s.get("uses", "")).startswith("actions/checkout") for s in job["steps"])


def test_the_token_job_checks_out_no_code():
    job = yaml.safe_load(REUSABLE.read_text(encoding="utf-8"))["jobs"]["update"]
    uses = [str(s.get("uses", "")) for s in job["steps"]]
    assert not any(u.startswith("actions/checkout") for u in uses), uses
    header = REUSABLE.read_text(encoding="utf-8").split("\nname:")[0]
    assert "#     pull_request: { types: [auto_merge_enabled, synchronize] }" in header
    assert "pull_request_target: {" not in header, "the caller template must not teach the blocked trigger"
