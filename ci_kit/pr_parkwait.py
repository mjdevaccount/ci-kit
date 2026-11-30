"""A PARKED REVIEW THAT WAITS PENDING (v1.70.0): read it, and resume it when its turn comes.

Until v1.68.0 a parked review ended its run red (`review deferred`), so every PR behind the queue
head showed failed checks and read as broken. Since v1.70.0 the review gate parks into job
`queue wait`, whose runs-on names a self-hosted label no runner serves: the job stays QUEUED, the
run stays active, and `verdict` + the caller's required `review gate` are not created -- pending,
never green (the WHY and the GitHub measurements: the `wait` job in review-gate.yml).

A waiting run cannot be released in place: a queued job's labels are fixed and GitHub has no
"start this job" call. So `resume` CANCELS the run, waits for it to end, and re-runs it WHOLE --
whole, never `rerun-failed-jobs`: `decide` must admit again (re-running only the cancelled jobs
would keep its `defer` and wait forever).

Pure reads over the jobs API's shape, and one actor with every call injected. pr_sched imports
this module, never the reverse (the job name is matched on its own tail here).
"""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable

WAIT_JOB = "queue wait"   # the review gate's job (id `wait`) a parked review waits in
_WAITING = {"queued", "waiting", "pending", "requested"}

Gh = Callable[..., subprocess.CompletedProcess]


def _tail(name: object) -> str:
    """'reviewer / queue wait' -> 'queue wait' (a reusable workflow's job is prefixed)."""
    return str(name or "").rsplit(" / ", 1)[-1]


def waiting(jobs: list[dict]) -> bool:
    """The run is a park waiting its turn: its `queue wait` job has not started."""
    return any(_tail(j.get("name")) == WAIT_JOB and str(j.get("status") or "") in _WAITING for j in jobs)


def held(jobs: list[dict]) -> bool:
    """The run WAS parked into `queue wait` (it ran, or was cancelled before it could): a run that
    ended this way owes a whole re-run. A skipped `queue wait` is no park."""
    return any(_tail(j.get("name")) == WAIT_JOB and j.get("conclusion") != "skipped" for j in jobs)


def _status(read: Gh, repo: str, run: int) -> str:
    got = read("api", f"repos/{repo}/actions/runs/{run}")
    try:
        return str((json.loads(got.stdout or "null") or {}).get("status") or "")
    except ValueError:
        return ""


def _why(got: subprocess.CompletedProcess) -> str:
    return " ".join(f"{got.stderr or ''} {got.stdout or ''}".split())[-300:] or f"gh exited {got.returncode}"


def resume(repo: str, run: int, read: Gh, write: Gh, *, timeout_s: float = 120, poll_s: float = 5,
           sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> str:
    """Release a waiting park: cancel -> wait until the run is completed -> re-run it WHOLE.
    '' on success, else WHY (the caller counts it an error: a red pass, never a silent skip).
    A run that has not ended by `timeout_s` is left cancelled-or-cancelling; it is then a completed
    park (`held`), which the next pass re-runs whole -- nothing is stranded, one pass is lost."""
    got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{run}/cancel")
    # 409 = it is already completing (a push's concurrency cancel raced us): wait for it the same way
    if got.returncode and "HTTP 409" not in _why(got):
        return f"cancel of waiting run {run} refused: {_why(got)}"
    deadline = clock() + timeout_s
    while _status(read, repo, run) != "completed":
        if clock() >= deadline:
            return (f"waiting run {run} was cancelled but had not ended after {timeout_s:.0f}s; "
                    "the next pass re-runs it whole")
        sleep(poll_s)
    got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{run}/rerun")
    return "" if got.returncode == 0 else f"whole re-run of parked run {run} refused: {_why(got)}"
