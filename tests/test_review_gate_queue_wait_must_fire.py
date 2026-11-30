"""A parked review WAITS PENDING in `queue wait` (v1.69.0) and can never pass -- must fire, both ways.

THE CASE (trade-data, 2026-11-30 04:00Z): every PR behind the queue head showed `reviewer /
verdict` and `review gate` FAILED -- the park's own `review deferred` red -- and the operator read
the whole queue as broken. Measured on GitHub (the `wait` job's comment in review-gate.yml): a job
whose runs-on names a self-hosted label no runner serves stays queued, the run reads PENDING, and
the jobs needing it are not created, so the required `review gate` is ABSENT -- never green.

Pinned here, each shown to fire on its mutation:
  * a park (either admission's) runs `queue wait`; a review that ran (pass OR a real DO NOT SHIP)
    and every other mode skips it -- a block still ends red at `verdict`, as before;
  * `queue wait` cannot succeed: no runner may serve its label (self-hosted, never hosted), and
    a runner that takes it anyway runs only an unconditional `exit 1`;
  * `verdict` waits on it and allows it skipped only -- a failed wait is red there, a cancelled
    one skips `verdict` (!cancelled()) and the caller's always() `review gate` reads it red;
  * it holds no permission and no secret, and checks nothing out;
  * queue-wait-label '' is the old red park, unchanged.
"""
from __future__ import annotations

import copy
import pathlib
import re

import yaml

WF = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows" / "review-gate.yml"


def _wf() -> dict:
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


def _expr(text: str) -> str:
    """'${{ a }}' -> 'a', whitespace folded."""
    t = " ".join(str(text).split())
    m = re.fullmatch(r"\$\{\{\s*(.*?)\s*\}\}", t)
    return m.group(1) if m else t


def evaluate(expr: str, ctx: dict[str, str], cancelled: bool = False) -> object:
    """A GitHub expression of the shapes this workflow uses (==, !=, &&, ||, !cancelled(), quoted
    strings, dotted context names) evaluated over `ctx`. Raises on anything else, so a new shape
    cannot pass silently."""
    py = _expr(expr).replace("!cancelled()", "(not CANCELLED)").replace("&&", " and ").replace("||", " or ")
    names = sorted(set(re.findall(r"\b(?:needs|inputs|steps)\.[\w.-]+", py)), key=len, reverse=True)
    env = {"CANCELLED": cancelled}
    for i, n in enumerate(names):
        py = py.replace(n, f"_v{i}")
        env[f"_v{i}"] = ctx.get(n, "")
    if re.search(r"[!](?!=)", py):
        raise ValueError(f"unsupported expression: {expr}")
    # GitHub's `a && 'x' || 'y'` over strings is Python's and/or over truthy strings: the same answer
    return eval(py, {"__builtins__": {}}, env)  # noqa: S307 -- our own workflow file, names replaced


PARK_DECIDE = {"needs.decide.outputs.mode": "defer", "inputs.queue-wait-label": "ci-kit-queue-wait"}
PARK_MODEL = {"needs.decide.outputs.mode": "review", "needs.review.outputs.parked": "true",
              "inputs.queue-wait-label": "ci-kit-queue-wait"}
BLOCKED = {"needs.decide.outputs.mode": "review", "needs.review.outputs.parked": "",
           "needs.review.outputs.result": "block", "inputs.queue-wait-label": "ci-kit-queue-wait"}


def faults(wf: dict) -> list[str]:
    out: list[str] = []
    jobs = wf["jobs"]
    w = jobs.get("wait") or {}
    if w.get("name") != "queue wait":
        return ["no `queue wait` job"]
    cond = str(w.get("if"))
    if not evaluate(cond, PARK_DECIDE) or not evaluate(cond, PARK_MODEL):
        out.append("a park does not wait")
    for ctx in (BLOCKED, {**BLOCKED, "needs.review.outputs.result": "pass"},
                *({"needs.decide.outputs.mode": m, "inputs.queue-wait-label": "x"} for m in ("skip", "train", "finish"))):
        if evaluate(cond, ctx):
            out.append(f"queue wait runs where nothing parked ({ctx['needs.decide.outputs.mode']})")
    if evaluate(cond, {**PARK_DECIDE, "inputs.queue-wait-label": ""}):
        out.append("queue-wait-label '' still waits (the old red park is gone)")
    if evaluate(cond, PARK_DECIDE, cancelled=True):
        out.append("queue wait starts on a cancelled run")
    if not {"decide", "review"} <= set(w.get("needs") or []):
        out.append("queue wait does not follow both admissions")
    ro = str(w.get("runs-on"))
    if "self-hosted" not in ro or "inputs.queue-wait-label" not in ro or "ubuntu" in ro or "vars." in ro:
        out.append("queue wait can land on a runner that serves it")
    if w.get("permissions") != {} or "secrets." in str(w) or "checkout" in str(w):
        out.append("queue wait holds a permission, a secret or the PR")
    steps = w.get("steps") or []
    if w.get("continue-on-error") or not steps or any(
            s.get("if") or s.get("continue-on-error") or s.get("uses") or not str(s.get("run", "")).rstrip().endswith("exit 1")
            for s in steps):
        out.append("queue wait can succeed on a runner that takes it")
    v = jobs["verdict"]
    if "wait" not in (v.get("needs") or []):
        out.append("verdict does not wait for queue wait")
    if "!cancelled()" not in str(v.get("if")):
        out.append("verdict runs over a cancelled wait")
    green = next(s for s in v["steps"] if "re-actors/alls-green" in str(s.get("uses")))
    skips = str(green["with"].get("allowed-skips"))
    for ctx in (PARK_DECIDE, BLOCKED):
        allowed = {x.strip() for x in str(evaluate(skips, ctx)).split(",")}
        if "wait" not in allowed:
            out.append("verdict does not allow an unparked run's skipped wait")
        if "decide" in allowed:
            out.append("verdict allows decide skipped")
    inp = (wf.get("on") or wf[True])["workflow_call"]["inputs"].get("queue-wait-label") or {}
    if not inp.get("default"):
        out.append("callers do not get the waiting park by default")
    return out


def test_the_shipped_wait_is_clean() -> None:
    assert faults(_wf()) == []


def _mut(fn) -> list[str]:
    wf = copy.deepcopy(_wf())
    fn(wf["jobs"], wf)
    return faults(wf)


def _green(j: dict) -> dict:
    return next(s for s in j["verdict"]["steps"] if "re-actors/alls-green" in str(s.get("uses")))


def test_each_fault_fires() -> None:
    w = "wait"
    assert _mut(lambda j, wf: j.pop(w))
    assert _mut(lambda j, wf: j[w].update({"if": "${{ needs.decide.outputs.mode == 'defer' }}"}))           # model park runs
    assert _mut(lambda j, wf: j[w].update({"if": "${{ !cancelled() }}"}))                                     # always waits
    assert _mut(lambda j, wf: j[w].update({"if": "${{ needs.decide.outputs.mode == 'defer' || needs.review.outputs.parked == 'true' }}"}))
    assert _mut(lambda j, wf: j[w].update({"runs-on": "ubuntu-latest"}))
    assert _mut(lambda j, wf: j[w].update({"runs-on": "${{ fromJSON(vars.CI_SECURE_RUNNER) }}"}))
    assert _mut(lambda j, wf: j[w].update({"permissions": {"contents": "read"}}))
    assert _mut(lambda j, wf: j[w]["steps"][0].update({"run": "echo waited"}))
    assert _mut(lambda j, wf: j[w]["steps"][0].update({"continue-on-error": True}))
    assert _mut(lambda j, wf: j[w].update({"continue-on-error": True}))
    assert _mut(lambda j, wf: j[w]["steps"].insert(0, {"uses": "actions/checkout@v7"}))
    assert _mut(lambda j, wf: j["verdict"].update({"needs": ["decide", "review"]}))
    assert _mut(lambda j, wf: j["verdict"].update({"if": "${{ always() }}"}))
    assert _mut(lambda j, wf: _green(j)["with"].update({"allowed-skips": "${{ needs.decide.outputs.mode != 'review' && 'review' || '' }}"}))
    assert _mut(lambda j, wf: (wf.get("on") or wf[True])["workflow_call"]["inputs"]["queue-wait-label"].update({"default": ""}))


def test_a_real_block_still_ends_red_at_verdict_must_not_fire() -> None:
    # a DO NOT SHIP is no park: no wait, `verdict` runs, its own-verdict step reads the block red
    jobs = _wf()["jobs"]
    assert not evaluate(str(jobs["wait"]["if"]), BLOCKED)
    own = next(s for s in jobs["verdict"]["steps"] if s.get("name") == "The review's own verdict")
    assert '[ "$RESULT" = pass ] ||' in own["run"] and "exit 1" in own["run"]


def test_the_evaluator_refuses_a_shape_it_cannot_read() -> None:
    import pytest
    with pytest.raises(ValueError):
        evaluate("${{ !contains(needs.x.outputs.y, 'z') }}", {})
