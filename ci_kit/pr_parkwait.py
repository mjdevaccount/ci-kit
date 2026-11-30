"""A PARKED RUN THAT WAITS PENDING: read it, and resume it when its turn comes.

Until v1.68.0 a parked review ended its run red (`review deferred`), so every PR behind the queue
head showed failed checks and read as broken. Since v1.70.0 the review gate parks into job
`queue wait`, whose runs-on names a self-hosted label no runner serves: the job stays QUEUED, the
run stays active, and `verdict` + the caller's required `review gate` are not created -- pending,
never green (the WHY and the GitHub measurements: the `wait` job in review-gate.yml).

CI ADMISSION (v1.75.0). A CI workflow's scarce-pool job (trade-data's `unit tests` on home-heavy)
was preempted by CANCELLING its run, and `gh pr checks` prints a cancelled job as `fail`: every PR
behind the head showed red `unit tests` / `lint + doc checks` / `image-pr-build` until the
scheduler's refill. Now the workflow asks first: a job `queue admit` (ADMIT_JOB) runs
`python -m ci_kit.pr_admit`, and the scarce job's runs-on is WAIT_LABEL while it is deferred --
queued, holding no runner, PENDING. The other jobs run as ever.

THE ATTEMPT RULE. `pr_admit` writes `attempt=` (the attempt it decided for), and the caller parks
the job only while that equals `github.run_attempt`. So any re-run that did NOT re-run `queue
admit` -- `rerun-failed-jobs` from this module, pr_heal, or a human's button -- ignores the stale
park and runs the job: a park can never strand a run. Measured on GitHub (ci-kit scratch run
46361676129, 2026-11-30 05:45Z): attempt 1 queued on the wait label; cancel + rerun-failed-jobs ->
attempt 2 ran on its real pool with the finished jobs kept; `POST jobs/{admit}/rerun` -> attempt 3
re-ran ONLY `queue admit` and its dependent (parked again), the other jobs kept from attempt 1.
A cancelled queued job keeps its labels in the jobs API.

So a waiting run is released two ways:
  * `resume`: cancel -> ended -> re-run. A review-gate park re-runs WHOLE (`decide` must admit
    again; re-running only the cancelled jobs would keep its defer and wait forever); a CI park
    re-runs its failed jobs (the attempt rule releases it, the finished jobs are kept).
  * `readmit` (a PREEMPTION of an admitted CI run, pr_sched._park): cancel -> ended -> re-run the
    `queue admit` JOB, so admission decides again: deferred, the scarce job waits pending instead
    of reading red until the refill. A cancel that also caught a light job still running re-runs
    the run WHOLE instead (`collateral`), so no job is left cancelled. Only a run at the PR's
    current head is re-admitted: re-running a superseded run would cancel the new head's run
    through the caller's concurrency group (pr_sched._park checks).

Pure reads over the jobs API's shape, and actors with every call injected. pr_sched imports this
module, never the reverse (job names are matched on their own tail here).
"""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable

WAIT_JOB = "queue wait"           # the review gate's job (id `wait`) a parked review waits in
WAIT_LABEL = "ci-kit-queue-wait"  # the label no runner serves (review-gate.yml `queue-wait-label` default)
ADMIT_JOB = "queue admit"         # a CI workflow's admission job (v1.75.0): re-run to decide again
_WAITING = {"queued", "waiting", "pending", "requested"}

Gh = Callable[..., subprocess.CompletedProcess]
Sleep = Callable[[float], None]
Clock = Callable[[], float]


def _tail(name: object) -> str:
    """'reviewer / queue wait' -> 'queue wait' (a reusable workflow's job is prefixed)."""
    return str(name or "").rsplit(" / ", 1)[-1]


def _parks(j: dict) -> bool:
    """This job is a park: the review gate's `queue wait`, or any job whose runs-on is WAIT_LABEL."""
    return _tail(j.get("name")) == WAIT_JOB or WAIT_LABEL in (j.get("labels") or [])


def waiting(jobs: list[dict]) -> bool:
    """The run is a park waiting its turn: a parked job has not started."""
    return any(_parks(j) and str(j.get("status") or "") in _WAITING for j in jobs)


def whole(jobs: list[dict]) -> bool:
    """A waiting run re-runs WHOLE (a review-gate park: `decide` must admit again), else its failed
    jobs (a CI park: the attempt rule releases it, the finished jobs are kept)."""
    return any(_tail(j.get("name")) == WAIT_JOB for j in jobs)


def held(jobs: list[dict]) -> bool:
    """The run WAS parked into the review gate's `queue wait` (it ran, or was cancelled before it
    could): a run that ended this way owes a WHOLE re-run. A skipped `queue wait` is no park. A
    CI park that ended needs no such thing: its re-run-failed-jobs releases it (the attempt rule)."""
    return any(_tail(j.get("name")) == WAIT_JOB and j.get("conclusion") != "skipped" for j in jobs)


def admit_job(jobs: list[dict]) -> int | None:
    """The id of the run's finished `queue admit` job (its latest attempt), else None: a run with no
    admission is preempted by a plain cancel."""
    return next((int(j["id"]) for j in jobs if _tail(j.get("name")) == ADMIT_JOB and j.get("id")
                 and j.get("status") == "completed" and j.get("conclusion") == "success"), None)


def _status(read: Gh, repo: str, run: int) -> str:
    got = read("api", f"repos/{repo}/actions/runs/{run}")
    try:
        return str((json.loads(got.stdout or "null") or {}).get("status") or "")
    except ValueError:
        return ""


def _why(got: subprocess.CompletedProcess) -> str:
    return " ".join(f"{got.stderr or ''} {got.stdout or ''}".split())[-300:] or f"gh exited {got.returncode}"


def _cancel_and_wait(repo: str, run: int, read: Gh, write: Gh, timeout_s: float, poll_s: float,
                     sleep: Sleep, clock: Clock) -> str:
    """'' once the run is cancelled AND completed (an active run cannot be re-run), else WHY."""
    got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{run}/cancel")
    # 409 = it is already completing (a push's concurrency cancel raced us): wait for it the same way
    if got.returncode and "HTTP 409" not in _why(got):
        return f"cancel of run {run} refused: {_why(got)}"
    deadline = clock() + timeout_s
    while _status(read, repo, run) != "completed":
        if clock() >= deadline:
            return f"run {run} was cancelled but had not ended after {timeout_s:.0f}s"
        sleep(poll_s)
    return ""


def resume(repo: str, run: int, read: Gh, write: Gh, *, whole: bool = True, timeout_s: float = 120,
           poll_s: float = 5, sleep: Sleep = time.sleep, clock: Clock = time.monotonic) -> str:
    """Release a waiting park: cancel -> wait until the run is completed -> re-run it (WHOLE for a
    review-gate park, its failed jobs for a CI park). '' on success, else WHY (the caller counts it
    an error: a red pass, never a silent skip). A run that has not ended by `timeout_s` is left
    cancelled-or-cancelling; the next pass finds it a completed park and re-runs it -- nothing is
    stranded, one pass is lost."""
    why = _cancel_and_wait(repo, run, read, write, timeout_s, poll_s, sleep, clock)
    if why:
        return f"waiting {why}; the next pass re-runs it"
    verb = "rerun" if whole else "rerun-failed-jobs"
    got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{run}/{verb}")
    return "" if got.returncode == 0 else f"{'whole ' if whole else ''}re-run of parked run {run} refused: {_why(got)}"


def collateral(jobs: list[dict], parked: str) -> list[str]:
    """The jobs the run's cancel caught that a re-run of `queue admit` would NOT bring back: any job
    CANCELLED that is neither admission nor the preempted job `parked` (a light job still running when
    the run was cancelled -- `lint`, an image build). Re-running only admission would leave them red."""
    return sorted({_tail(j.get("name")) for j in jobs if j.get("conclusion") == "cancelled"
                   and _tail(j.get("name")) not in (ADMIT_JOB, _tail(parked))})


def readmit(repo: str, run: int, job: int, read: Gh, write: Gh, *, parked: str = "",
            jobs_of: Callable[[], list[dict]] | None = None, timeout_s: float = 120, poll_s: float = 5,
            sleep: Sleep = time.sleep, clock: Clock = time.monotonic) -> str:
    """Preempt an admitted CI run so it waits PENDING: cancel -> ended -> re-run its `queue admit`
    job `job` (GitHub re-runs that job and its dependents, nothing else). If the cancel also caught
    another job (`collateral`, read through `jobs_of`), the run is re-run WHOLE instead: admission
    decides again and every job comes back, pending or running, never left cancelled (= `fail` in
    `gh pr checks`). '' on success, else WHY. Refused or timed out, the run stays CANCELLED -- the
    plain preemption it was before v1.75.0, which the refill re-runs (failed jobs; the stale
    admission says run)."""
    why = _cancel_and_wait(repo, run, read, write, timeout_s, poll_s, sleep, clock)
    if why:
        return f"{why}; left a plain preemption (the refill re-runs it)"
    if jobs_of is not None and collateral(jobs_of(), parked):
        got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{run}/rerun")
        return "" if got.returncode == 0 else (f"whole re-admission of run {run} refused: {_why(got)}; "
                                               "left a plain preemption (the refill re-runs it)")
    got = write("api", "-X", "POST", f"repos/{repo}/actions/jobs/{job}/rerun")
    return "" if got.returncode == 0 else (f"re-admission of run {run} (job {job}) refused: {_why(got)}; "
                                           "left a plain preemption (the refill re-runs it)")
