"""Every secure-pool job that runs the composite installs uv BOUNDED first -- must fire, both directions.

The secure pool starts every job with an empty tool cache, so the composite's setup-uv downloads uv
each job, and neither setup-uv nor a composite step can bound a stalled download. On 2026-12-06 a
stalled release-CDN flow held ci-green's advance in setup-uv until the job timeout CANCELLED it,
twice in one run (a consumer's 47618755429), and nothing re-fires a workflow_run job: ci-green sat
~6.5 h behind a green main. The shape that bounds it, held here for every such job:

  1. before the first `mjdevaccount/ci-kit@v1` step, a setup-uv step (`id`) with a
     `timeout-minutes` of 1-2 and `continue-on-error: true`;
  2. right after it, a second setup-uv step whose `if:` reads the first one's outcome, with the
     same two bounds (a NEW flow; a stall is per flow);
  3. both pin the version action.yml pins, so the composite's setup-uv is a tool-cache hit.

A job the rule cannot find (no secure job runs the composite) is a failure too: the check would
otherwise pass blind if the pool expression changed shape.
"""
from __future__ import annotations

import copy
import pathlib

import _runners
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
COMPOSITE = "mjdevaccount/ci-kit@v1"
UV = "astral-sh/setup-uv@"


def _action_uv_version() -> str:
    doc = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    step = next(s for s in doc["runs"]["steps"] if str(s.get("uses", "")).startswith(UV))
    return str(step["with"]["version"])


def _bounded(step: dict) -> bool:
    t = step.get("timeout-minutes")
    return isinstance(t, (int, float)) and 0 < t <= 2 and step.get("continue-on-error") is True


def faults(job: dict, version: str) -> list[str]:
    steps = job.get("steps") or []
    first = next((i for i, s in enumerate(steps) if str(s.get("uses", "")) == COMPOSITE), None)
    if first is None:
        return []
    uv = [(i, s) for i, s in enumerate(steps[:first]) if str(s.get("uses", "")).startswith(UV)]
    if len(uv) < 2:
        return [f"{len(uv)} setup-uv step(s) before the composite: a bounded try and a retry are needed"]
    (i1, s1), (i2, s2) = uv[0], uv[1]
    out = []
    for label, s in (("first", s1), ("retry", s2)):
        if not _bounded(s):
            out.append(f"{label} setup-uv is not bounded (timeout-minutes 1-2 and continue-on-error: true)")
        if str((s.get("with") or {}).get("version")) != version:
            out.append(f"{label} setup-uv pins {(s.get('with') or {}).get('version')!r}, action.yml {version!r}:"
                       " the composite's setup-uv would miss the tool cache")
    sid = s1.get("id")
    if not sid:
        out.append("first setup-uv has no id: the retry cannot read its outcome")
    elif f"steps.{sid}.outcome" not in " ".join(str(s2.get("if", "")).split()):
        out.append("retry setup-uv does not read the first one's outcome")
    if i2 != i1 + 1:
        out.append("retry setup-uv does not follow the first one")
    return out


def _secure_jobs() -> dict[str, dict]:
    out = {}
    for p in sorted(WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        for name, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict) or str(job.get("runs-on")) != _runners.SECURE:
                continue
            if any(str(s.get("uses", "")) == COMPOSITE for s in job.get("steps") or []):
                out[f"{p.name}:{name}"] = job
    return out


def test_shipped_secure_jobs_are_bounded() -> None:
    jobs, version = _secure_jobs(), _action_uv_version()
    # ci-green's advance is the one that went 6.5 h stale; the scan must at least see it
    assert "ci-green.yml:advance" in jobs, sorted(jobs)
    assert {k: faults(j, version) for k, j in jobs.items() if faults(j, version)} == {}


def _advance() -> dict:
    return copy.deepcopy(_secure_jobs()["ci-green.yml:advance"])


def _uv(job: dict) -> list[dict]:
    return [s for s in job["steps"] if str(s.get("uses", "")).startswith(UV)]


def test_no_warm_up_fires() -> None:
    job = _advance()
    job["steps"] = [s for s in job["steps"] if not str(s.get("uses", "")).startswith(UV)]
    assert any("0 setup-uv step(s)" in f for f in faults(job, _action_uv_version()))


def test_no_retry_fires() -> None:
    job = _advance()
    job["steps"].remove(_uv(job)[1])
    assert any("1 setup-uv step(s)" in f for f in faults(job, _action_uv_version()))


def test_unbounded_first_fires() -> None:
    job = _advance()
    del _uv(job)[0]["timeout-minutes"]
    assert "first setup-uv is not bounded (timeout-minutes 1-2 and continue-on-error: true)" in faults(
        job, _action_uv_version())


def test_first_without_continue_fires() -> None:
    # a timed-out first try that FAILS the job is the cancel this exists to remove, in red
    job = _advance()
    del _uv(job)[0]["continue-on-error"]
    assert any(f.startswith("first setup-uv is not bounded") for f in faults(job, _action_uv_version()))


def test_long_bound_fires() -> None:
    job = _advance()
    _uv(job)[1]["timeout-minutes"] = 5
    assert any(f.startswith("retry setup-uv is not bounded") for f in faults(job, _action_uv_version()))


def test_retry_unconditioned_fires() -> None:
    job = _advance()
    _uv(job)[1]["if"] = "always()"
    assert "retry setup-uv does not read the first one's outcome" in faults(job, _action_uv_version())


def test_version_split_fires() -> None:
    job = _advance()
    _uv(job)[0]["with"]["version"] = "0.0.1"
    assert any(f.startswith("first setup-uv pins '0.0.1'") for f in faults(job, _action_uv_version()))


def test_warm_up_after_the_composite_fires() -> None:
    job = _advance()
    pair = _uv(job)
    job["steps"] = [s for s in job["steps"] if s not in pair] + pair
    assert any("0 setup-uv step(s)" in f for f in faults(job, _action_uv_version()))
