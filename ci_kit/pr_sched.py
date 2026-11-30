"""The PR scheduler's GitHub side: read who holds the scarce pools, park, re-run, and say so.

The POLICY is pure and lives in ci_kit/pr_queue.py (`head`, `schedule`, `admit`; the WHY and the
measured thresholds are there). This module is its two actors:

  * `pass_(...)`, called by pr_autoupdate on every run: publishes nothing new, it ACTS --
      - cancels each non-head run `schedule` names (a PREEMPTION), labels its PR `parked`;
      - RE-RUNS parked work: the head's at once (a head BEHIND main gets the queue's update
        instead, which is its fresh run), a non-head's only while no scarce pool has a queued job
        and the head needs none -- one per pass, lowest number first, so a freed pool is refilled
        in landing order rather than GitHub's;
      - takes the label off a PR with nothing parked left (a new push replaced the parked run);
      - pages an OUT-OF-QUEUE MERGE: a push to main that merged a PR other than the head while the
        head was in flight against the old main (a consumer's #3072, Renovate's own automerge, 03:53Z
        11-14, invalidated head #3073);
      - names the head, its wait per pool, every parking and re-run in the summary, and returns an
        error for a STALLED head so the run goes red (an outside schedule audit reads that streak);
        a non-head STARVED in its park is named in every pass and paged ONCE per head, never red
        (v1.35.0: a waiting state on every pass hid the real failures).
  * the review gate's admission (`python -m ci_kit.pr_admit`, its own module): parks a non-head
    PR's model review while the head needs the sealed pool (pr_queue.admit).

PARKED IS RED, AND LABELLED. A parked review fails `review deferred` (the review gate's `verdict`
job's step since v1.35.0, a job before); a preempted run is
cancelled. Both block the merge exactly as a missing check does -- nothing is waived -- and both
read as "CI failed" to an author's agent or an auto-fix bot, so the PR carries the `parked` label
(`queue:parked`; its description says it re-runs itself) from the moment it is parked until the
re-run starts. pr_heal leaves a parked PR alone: re-running it is this module's job, in order.

THE TOKENS. Reads: the job's GITHUB_TOKEN (actions: read) first, then the PAT (pr_autoupdate's
`read`). Cancel / re-run / label: the PAT, which needs Actions: Read and write (a reusable workflow
cannot ask GITHUB_TOKEN for it, see pr_heal). NOTHING IS PARKED UNPROVEN: every pass first PROBES
that grant (`can_act`: cancel a COMPLETED run -- 409 with the grant, 403 without, a no-op either
way). Without it the pass parks nothing and does not create the label -- and the review gate's
admission adds the label without creating it, so it parks nothing either: a park nobody can re-run
would strand the PR. The refusal is an ERROR naming the grant (a red run), never a silent skip.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import subprocess
from collections.abc import Callable

from ci_kit import pr_parkwait, pr_queue, redclass
from ci_kit.merge_train import RIDING, TRAIN_PREFIX
from ci_kit.ntfy import page, recent
from ci_kit.pr_heal import PARKED  # ONE name; pr_heal reads it too

PARKED_COLOR = "bfd4f2"
PARKED_DESCRIPTION = "PR queue: CI/review parked so the queue head gets the runner; re-runs itself. NOT a failure"
# the label's description while a pass cannot re-run: the review gate's admission reads it and parks
# nothing (a park nobody can re-run would strand the PR). ensure_label restores the description.
PARKED_OFF = "PR queue OFF: the push token cannot re-run runs (Actions: write). Admission parks nothing"
DEFERRED_JOB = "review deferred"   # the review gate's job (a STEP of `verdict` since v1.35.0) that fails on a park
RECORD_JOB = "record verdict"      # the review gate's job (a STEP of `verdict` since v1.35.0) that writes the record
VERDICT_JOB = "verdict"            # the review gate's aggregate: completed = record written and any park red
PRE_JOB = "review"                 # the review gate's first job (the name an outside auth audit reads)
MODEL_JOB = "model review"         # the review gate's sealed-pool job: the only part of a review that costs
MAX_ATTEMPT = 4                    # a run re-run this often is never parked again (no starving)

RENOVATE = ("renovate", "renovate[bot]", "app/renovate")  # the bot's logins (pr_renovate.py, out_of_queue)

Gh = Callable[..., subprocess.CompletedProcess]
Comments = Callable[[str, int], list[str]]
# a starved park is reported ONCE per (PR, head): this marker (pr_hold's head-held pattern) records the page
STARVED = "<!-- queue:parked-starved sha={sha} -->"
_STARVED = re.compile(r"<!-- queue:parked-starved sha=([0-9a-f]{40}) -->")


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _tail(name: str) -> str:
    """'reviewer / review deferred' -> 'review deferred' (a reusable job's check is prefixed)."""
    return str(name or "").rsplit(" / ", 1)[-1]


def _json(read: Gh, *args: str) -> object:
    return json.loads(read(*args).stdout or "null")


def capacity_of(text: str) -> dict[str, int]:
    """'{"sealed": 1, "heavy": 1}' -> dict; '' = the scheduler is off. Raises on junk."""
    if not text.strip():
        return {}
    got = json.loads(text)
    if not isinstance(got, dict) or not all(isinstance(k, str) and isinstance(v, int) and v > 0
                                            for k, v in got.items()):
        raise ValueError(f"scarce-pools must be a JSON object of pool label -> capacity >= 1, got {text!r}")
    return got


# ── reading the pools ─────────────────────────────────────────────────────────────────────────
def active_runs(repo: str, read: Gh, branch: str = "") -> list[dict]:
    """Queued + in-progress workflow runs (REST shape), optionally one branch's."""
    out: list[dict] = []
    for status in ("queued", "in_progress"):
        q = f"repos/{repo}/actions/runs?status={status}&per_page=100" + (f"&branch={branch}" if branch else "")
        got = _json(read, "api", q)
        out += (got or {}).get("workflow_runs") or [] if isinstance(got, dict) else []
    return out


def run_jobs(repo: str, run_id: int, read: Gh) -> list[dict]:
    got = _json(read, "api", f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100")
    return (got or {}).get("jobs") or [] if isinstance(got, dict) else []


def pr_of(run: dict, by_branch: dict[str, int], repo: str = "") -> int:
    """The same-repo PR a run belongs to; 0 for a push/schedule run or a fork."""
    if run.get("event") not in ("pull_request", "pull_request_target"):
        return 0
    fork = str((run.get("head_repository") or {}).get("full_name") or "")
    if repo and fork and fork != repo:  # a fork's `patch-1` is not our `patch-1`
        return 0
    mine = by_branch.get(str(run.get("head_branch") or ""), 0)
    if mine:  # the open PR whose head IS this branch -- never a stacked PR that merely lists it
        return mine
    return next((int(p["number"]) for p in run.get("pull_requests") or [] if p.get("number")), 0)


def pool_jobs(repo: str, read: Gh, capacity: dict[str, int], by_branch: dict[str, int]) -> list[pr_queue.Job]:
    """Every queued/running job on a scarce pool, repo-wide."""
    out: list[pr_queue.Job] = []
    for run in active_runs(repo, read):
        for j in run_jobs(repo, int(run["id"]), read):
            status = str(j.get("status") or "")
            if status not in ("queued", "in_progress", "waiting", "pending"):
                continue
            pool = next((lb for lb in j.get("labels") or [] if lb in capacity), "")
            if not pool:
                continue
            out.append(pr_queue.Job(pr_of(run, by_branch, repo), int(run["id"]), int(run.get("run_attempt") or 1),
                                    _tail(j.get("name")), pool, "in_progress" if status == "in_progress" else "queued",
                                    _ts(j.get("created_at")) or _ts(run.get("created_at")) or 0.0,
                                    _ts(j.get("started_at")) if status == "in_progress" else None))
    return out


def parked_runs(repo: str, p: dict, read: Gh) -> tuple[list[dict], bool]:
    """(the PR's parked runs at its CURRENT head, anything still active there). A parked run is the
    newest run of its workflow at that head and is cancelled, or holds a failed `review deferred`,
    or (v1.70.0) WAITS in `queue wait` -- active, so `waiting` (pr_parkwait.resume re-runs it). A
    cancelled run that had reached `queue wait` re-runs WHOLE (`deferred`): `decide` must admit again."""
    sha = str(p.get("headRefOid") or "")
    got = _json(read, "api", f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100")
    runs = (got or {}).get("workflow_runs") or [] if isinstance(got, dict) else []
    newest: dict[int, dict] = {}
    for r in runs:
        w = int(r.get("workflow_id") or 0)
        if w not in newest or str(r.get("created_at")) > str(newest[w].get("created_at")):
            newest[w] = r
    active = any(r.get("status") != "completed" for r in newest.values())
    out = []
    for r in newest.values():
        if r.get("status") != "completed":
            if pr_parkwait.waiting(jobs := run_jobs(repo, int(r["id"]), read)):
                whole = pr_parkwait.whole(jobs)
                out.append({**r, "deferred": True, "waiting": True, "whole": whole, "review": whole})
            continue
        # `review`: a REVIEW-GATE park (its `queue wait` / `review deferred`), whose scarce job runs on
        # the caller's review pool (`review_pool`, v1.79.0) -- refilled when THAT pool has room
        if r.get("conclusion") == "cancelled":
            out.append({**r, "deferred": True, "review": True} if pr_parkwait.held(run_jobs(repo, int(r["id"]), read)) else r)
        elif r.get("conclusion") == "failure" and any(_deferred(j) for j in run_jobs(repo, int(r["id"]), read)):
            out.append({**r, "deferred": True, "review": True})
    return out, active


def red_beyond(repo: str, p: dict, runs: list[dict], read: Gh) -> list[str]:
    """The checks FAILING on the PR's head that are no job of its parked runs: red whatever the parked
    re-run says. A CANCELLED check is the park's own doing, never counted."""
    mine = {str(j.get("name") or "") for r in runs for j in run_jobs(repo, int(r["id"]), read)}
    conc = {str(c.get("name") or c.get("context") or ""): str(c.get("conclusion") or c.get("state") or "").upper()
            for c in p.get("statusCheckRollup") or []}
    return [n for n in redclass.red_checks(p.get("statusCheckRollup")) if n not in mine and conc.get(n) in redclass.FAIL]


def _deferred(j: dict) -> bool:
    """A failed `review deferred`: the job (until v1.35.0) or the `verdict` job's step of that name."""
    if j.get("conclusion") != "failure":
        return False
    return _tail(j.get("name")) == DEFERRED_JOB or any(
        isinstance(s, dict) and s.get("name") == DEFERRED_JOB and s.get("conclusion") == "failure"
        for s in j.get("steps") or [])


def _at(run: dict, sha: str) -> bool:
    """This run is at head `sha` -- or cannot be told apart from it ('' = every run, a run that
    names no head). A run still ACTIVE at an OLDER head (a push cancelled it and it has not ended)
    says nothing about the head a pass is deciding for: its cancelled model job reads as a finished
    review, its missing verdict as one still owed (second review of v1.45.0, 2026-11-26)."""
    return not sha or str(run.get("head_sha") or sha) == sha


def _owing_review_runs(repo: str, branch: str, read: Gh, sha: str = ""):
    """Each active REVIEW-GATE run on this branch (at `sha`, when given) that can still owe a
    verdict, as {job tail name: job}. Skipped: a run that is not the review gate, and a park waiting
    its turn (v1.70.0, `pr_parkwait.waiting`) -- it reviews nothing, so it owes no verdict and an
    update throws none away. Without that skip the model-admit park (`model review` completed
    SUCCESS, its steps skipped) read as "the verdict is being recorded" and a BEHIND parked head was
    held for a verdict never coming."""
    for run in active_runs(repo, read, branch):
        if not _at(run, sha):
            continue
        jobs = run_jobs(repo, int(run["id"]), read)
        names = {_tail(j.get("name")): j for j in jobs}
        if PRE_JOB in names and not pr_parkwait.waiting(jobs):
            yield names


def review_settled(repo: str, branch: str, read: Gh, sha: str = "") -> bool:
    """No review run on this branch still owes a verdict: each active run of the review gate has
    finished `record verdict` (or parked) -- since v1.35.0 its `verdict` job, which holds both.
    An update now cancels only the gate's tail, and the next
    run can carry -- the 03:58Z case: head #3073 BEHIND, verdict recorded, update held for the tail.
    With `sha` (the PR's head), only the runs AT that head are read (`_at`)."""
    for names in _owing_review_runs(repo, branch, read, sha):
        # since v1.35.0 both are steps of `verdict`: it completed (or was skipped: a carry) = settled
        done = [n for n in (RECORD_JOB, DEFERRED_JOB, VERDICT_JOB) if (names.get(n) or {}).get("status") == "completed"]
        if not done:
            return False
    return True


def moved(repo: str, branch: str, sha: str, read: Gh) -> bool:
    """An active run on this branch is at ANOTHER head than `sha` and is not OLDER than the runs at
    `sha`: the branch was pushed. No active run, or a run that does not say its head, is not
    evidence of a push -- and neither is a run created BEFORE the runs at `sha` (the previous
    head's run, cancelled by the push that made `sha` and not ended yet: reading it as a push ended
    the wait on its first poll). A run whose age cannot be read counts as a push: the wait ending
    early costs one runner wait, a head updated over a newer push costs a full run."""
    runs = active_runs(repo, read, branch)
    floor = max((str(r.get("created_at") or "") for r in runs if str(r.get("head_sha") or sha) == sha), default="")
    return any(str(r.get("head_sha") or sha) != sha and (not r.get("created_at") or str(r["created_at"]) >= floor)
               for r in runs)


def review_young(repo: str, branch: str, read: Gh, now: float, young_s: float, sha: str = "") -> tuple[bool, str]:
    """(young?, why not) for the review still owed on this branch (v1.45.0, HEAD FAIL-FAST). Young =
    no active review run has spent `young_s` in its MODEL job: an update now throws away at most
    that much review, the bound the scheduler already accepts when it parks a non-head for the head
    (`preempt_after_s`, measured in ci_kit/pr_queue.py: a full review p50 4.8 min, so 3). NOT young:
    the model job has run `young_s` or longer, its start cannot be read, or it has finished and the
    verdict is about to be recorded -- then the review is worth more than the minutes its CI burns
    at the stale head, and the head waits for the verdict as before (`review_settled`).
    With `sha` (the PR's head), only the runs AT that head are read (`_at`)."""
    for names in _owing_review_runs(repo, branch, read, sha):
        model = names.get(MODEL_JOB) or {}
        status = str(model.get("status") or "")
        if status == "completed" and model.get("conclusion") != "skipped":
            return False, "its model review has finished and the verdict is being recorded"
        if status == "in_progress":
            started = _ts(model.get("started_at"))
            if started is None:
                return False, "its model review is running and its start could not be read"
            if now - started >= young_s:
                return False, f"its model review has run {(now - started) / 60:.1f} min"
    return True, ""


# ── acting ────────────────────────────────────────────────────────────────────────────────────
def _label(repo: str, n: int, write: Gh, add: bool) -> bool:
    from ci_kit.pr_autoupdate import add_label  # lazy: pr_autoupdate imports this module
    if add:
        return add_label(repo, n, PARKED, PARKED_COLOR, PARKED_DESCRIPTION)[0]
    return write("pr", "edit", str(n), "-R", repo, "--remove-label", PARKED).returncode == 0


def ensure_label(repo: str, write: Gh) -> str:
    """'' once `queue:parked` exists, else WHY it could not be made (the write's own words, so a
    failure is examinable, never a bare "could not"). The review gate's admission adds the label
    with the job token, which cannot create it."""
    r = write("label", "create", PARKED, "-R", repo, "--color", PARKED_COLOR,
              "--description", PARKED_DESCRIPTION, "--force")
    if r.returncode == 0:
        return ""
    why = " ".join(f"{r.stderr or ''} {r.stdout or ''}".split())[-300:]
    return why or f"gh exited {r.returncode} with no output"


def can_act(repo: str, read: Gh, write: Gh) -> str:
    """'' when the push token may cancel and re-run runs, else the refusal. The probe cancels a
    COMPLETED run created over a day ago: 409 with Actions: write, 403 without -- it changes nothing
    either way (a day old: no re-run of it is plausibly starting this second). A probe that cannot
    look, or a reply that is neither, does not block (the act itself still says)."""
    day = (dt.datetime.now(dt.UTC) - dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        runs = json.loads(read("api", f"repos/{repo}/actions/runs?status=completed&created=<{day}&per_page=1").stdout
                          or "{}")
    except (subprocess.CalledProcessError, ValueError):
        return ""
    ids = [r.get("id") for r in runs.get("workflow_runs") or [] if r.get("id")]
    if not ids:
        return ""
    got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{ids[0]}/cancel")
    msg = (got.stderr or got.stdout or "").strip()
    if got.returncode and ("resource not accessible" in msg.lower() or "403" in msg):
        return _grant(msg[-300:])
    return ""


def _grant(msg: str) -> str:
    if "resource not accessible" in msg.lower() or "403" in msg:
        return msg + " -- the push token needs Actions: Read and write to park or re-run a run"
    return msg


def reparkable(r: dict) -> bool:
    """A preempted REVIEW park that may be re-run WHOLE at once, pool or no pool: its run was cancelled
    before `queue wait` was skipped (held -> `deferred`), it has ENDED, and the re-run is still an
    attempt admission may park (< MAX_ATTEMPT). Re-run, `decide` defers it into `queue wait` (pending, holding
    no scarce runner) or admits it to queue on the pool -- pending either way. Left cancelled, the
    caller's always-run `review gate` reads RED until the pools have room: measured on a consumer
    2026-11-30 (pass 46368981397, run 46368535494). Never inside the preempting pass: the cancelled run
    took 175 s to end (its `review gate` waited for a runner), past any wait a pass can afford
    (reviewer 947). Cost, accepted (reviewer 948): the re-park and its later resume are TWO attempts of
    the no-starving budget, and a preemption at attempt MAX_ATTEMPT-1 still reads red until room
    (docs/pr-ops/autoupdate.md § CI admission)."""
    return (bool(r.get("deferred")) and not r.get("waiting") and r.get("conclusion") == "cancelled"
            and int(r.get("run_attempt") or 1) + 1 < MAX_ATTEMPT)


def _repark(repo: str, n: int, parks: list[dict], read: Gh, write: Gh, summary: list[str]) -> int:
    """Re-run each `reparkable` run WHOLE. 1 if any re-run was refused (the label stays), else 0."""
    errs = [e for e in (rerun(repo, x, write, read) for x in parks) if e]
    summary.append(f"#{n}: preempted review re-run whole to wait pending ({len(parks)} run(s))"
                   + (f": REFUSED: {'; '.join(errs)}" if errs else ""))
    if errs:
        print(f"::error::#{n}: re-park refused: {'; '.join(errs)}")
    return int(bool(errs))


def rerun(repo: str, r: dict, write: Gh, read: Gh | None = None) -> str:
    """'' on success. A parked review re-runs WHOLE (its `pre` job must decide again); a preempted
    run re-runs its cancelled jobs (finished ones are kept); a park WAITING in `queue wait` is
    cancelled first, then re-run whole (pr_parkwait.resume: an active run cannot be re-run)."""
    if r.get("waiting"):
        return _grant(pr_parkwait.resume(repo, int(r["id"]), read or write, write, whole=r.get("whole", True)))
    verb = "rerun" if r.get("deferred") else "rerun-failed-jobs"
    got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{r['id']}/{verb}")
    return "" if got.returncode == 0 else _grant((got.stderr or got.stdout or "").strip()[-300:])


def out_of_queue(repo: str, prs: list[dict], before: str, sha: str, read: Gh, skip: frozenset[int] = frozenset()) -> str:
    """'' or the page body: the push `before..sha` merged a PR OUTSIDE the queue while the head was
    in flight (current with `before`, no failing check) -- only an in-flight head was hurt. Outside
    = numbered after the head (the head was passed over), or a Renovate PR that merged UNARMED,
    whatever its number: Renovate merging itself (#3072 past head #3073, 03:53Z 11-14) or an
    outside reconciler landing a CLEAN one ci_kit/pr_renovate.py held. An ARMED lower-numbered merge was
    the head itself (closed now, so `head` is the next one) -- Renovate's included since v1.32.0,
    when pr_renovate.py arms its automerge PRs and they land as members. Arming is read from the
    merged PR's `auto_merge`, which GitHub keeps after the merge (a consumer's #3102-#3104)."""
    if not before or not sha or set(before) == {"0"}:
        return ""
    merged = _json(read, "api", f"repos/{repo}/commits/{sha}/pulls")
    # a train landing IS the queue (ci_kit/merge_train); anything else merged past an in-flight head is not
    h = pr_queue.head(prs, skip)
    if h is None:
        return ""
    nums = [int(m["number"]) for m in merged or [] if isinstance(m, dict) and m.get("merged_at")
            and not str((m.get("head") or {}).get("ref") or "").startswith("train/")
            and (int(m["number"]) > int(h["number"])
                 or (not m.get("auto_merge")
                     and (str((m.get("head") or {}).get("ref") or "").startswith("renovate/")
                          or str((m.get("user") or {}).get("login") or "") in RENOVATE)))]
    if not nums:
        return ""
    if redclass.red_checks(h.get("statusCheckRollup")):  # a red head was never in flight (cancelled is red)
        return ""
    cmp = _json(read, "api", f"repos/{repo}/compare/{before}...{h['headRefOid']}")
    if not isinstance(cmp, dict) or int(cmp.get("behind_by", 1)) != 0:
        return ""
    return (f"#{', #'.join(map(str, nums))} merged to main while queue head #{h['number']} was in flight "
            f"against the previous main ({before[:12]}): #{h['number']} must re-test. A merge outside the "
            "queue (an unarmed Renovate merge, a hand merge) costs the head its run.")


def pass_(repo: str, prs: list[dict], capacity: dict[str, int], read: Gh, write: Gh, summary: list[str],
          *, preempt_after_s: float, stall_s: float, behind: Callable[[dict], bool],
          before: str = "", sha: str = "", now: float | None = None, updated: frozenset[int] = frozenset(),
          skip: frozenset[int] = frozenset(), comments: Comments | None = None, review_pool: str = "") -> int:
    """One scheduler pass (see the module doc). `updated` = PRs this run merged main into: their
    push starts fresh runs, so nothing of theirs is re-run here. `skip` = members that cannot land
    as they stand (pr_queue.blocked): never the head. `comments` reads a PR's comment bodies (the
    starved-park marker; default pr_heal.comments_of). `review_pool` = the scarce pool the review
    gate's parked job runs on ('' = unknown: a review park waits for every pool, as before v1.79.0).
    Returns the errors."""
    now = dt.datetime.now(dt.UTC).timestamp() if now is None else now
    errors = 0
    same = [p for p in prs if not p.get("isCrossRepository")]
    by_branch = {str(p.get("headRefName")): int(p["number"]) for p in same}
    h = pr_queue.head(same, skip)
    hn = int(h["number"]) if h else None
    off = can_act(repo, read, write) if capacity else ""
    if off:
        errors += 1  # parks NOTHING: a park this token cannot re-run would strand the PR
        print(f"::error::{repo}: the PR scheduler parks nothing -- {off}")
        summary.append(f"SCHEDULER OFF (parks nothing): {off}")
        # a label made while the grant held stays: mark it, so admission parks nothing either
        write("label", "edit", PARKED, "-R", repo, "--description", PARKED_OFF)
    elif capacity and (why := ensure_label(repo, write)):
        errors += 1  # the review gate's admission can only park a labelled PR: until this lands it runs all
        print(f"::error::{repo}: could not create the `{PARKED}` label ({why}); admission parks nothing until it exists")
    oq = out_of_queue(repo, same, before, sha, read, skip)
    if oq:
        summary.append(f"OUT-OF-QUEUE MERGE: {oq}; page " + page(f"{repo.rsplit('/', 1)[-1]}: out-of-queue merge", oq,
                                                                 str(h.get("url") or "") if h else ""))
        print(f"::warning::{oq}")
    trains = {int(p["number"]) for p in same if str(p.get("headRefName") or "").startswith("train/")}
    t = pr_queue.train(same)
    tn = int(t["number"]) if t else None
    seen = pool_jobs(repo, read, capacity, by_branch)
    # a merge train IS the queue (ci_kit/merge_train): its jobs count as load, never as preemptible
    jobs = [dataclasses.replace(j, pr=0) if j.pr in trains else j for j in seen]
    s = pr_queue.schedule(hn, jobs, capacity, now, preempt_after_s, stall_s, MAX_ATTEMPT)
    # ...and its DEMAND is the queue's (v1.79.0, pr_queue.admit): on a pool the train waits for it is
    # the head -- every other PR's queued job there yields, the member head's included (it rides the
    # train or lands after it). A consumer's train #3423 `unit tests` sat queued behind six non-head
    # PRs' heavy jobs while the member head "needed nothing" (2026-11-30 20:13Z).
    ts = pr_queue.schedule(tn, [dataclasses.replace(j, pr=tn) if j.pr in trains else j for j in seen],
                           capacity, now, preempt_after_s, stall_s, MAX_ATTEMPT)
    if ts.demand:
        s.preempt = ts.preempt + [(j, w) for j, w in s.preempt
                                  if j.pool not in ts.demand and all(j.run != k.run for k, _ in ts.preempt)]
        s.stalled = [line.replace(f"head #{tn}", f"merge train #{tn}") for line in ts.stalled] + s.stalled
    load = ", ".join(f"{pool} {sum(j.status == 'in_progress' for j in jobs if j.pool == pool)}/{cap} running "
                     f"{sum(j.status == 'queued' for j in jobs if j.pool == pool)} queued" for pool, cap in sorted(capacity.items()))
    summary.append(f"scheduler: head #{hn}" if hn else "scheduler: no queue head")
    summary.append(f"pools: {load}")
    summary += [f"head #{hn} waiting on {pool}: {w / 60:.1f} min" for pool, w in sorted(s.demand.items())]
    summary += [f"merge train #{tn} waiting on {pool}: {w / 60:.1f} min" for pool, w in sorted(ts.demand.items())]
    for line in s.stalled:
        errors += 1
        print(f"::warning::queue-head-starved {line}")
        summary.append(f"HEAD STARVED: {line}")
    preempt = [] if off else s.preempt
    errors += _park(repo, preempt, write, summary, read, {int(p['number']): str(p.get('headRefOid') or '') for p in same})
    room = not any(j.status == "queued" for j in jobs) and not s.demand and not ts.demand
    # PER-POOL ROOM FOR A REVIEW PARK (v1.79.0). `room` is EVERY pool free: with the heavy pool never
    # empty (admission is work-conserving there), a parked review waited "for a free pool" while the
    # review pool sat idle -- `review gate` pending on every BEHIND PR, so no PR was a train candidate
    # ("merge train: not woken, 1 candidate(s), fewer than 2" every pass, a consumer 2026-11-30
    # 19:36-20:11Z with 7 armed PRs BEHIND) and the queue ran one PR per head cycle.
    review_room = (bool(review_pool) and review_pool in capacity and review_pool not in s.demand
                   and review_pool not in ts.demand
                   and not any(j.status == "queued" and j.pool == review_pool for j in jobs))
    errors += _refill(repo, same, hn, Refill({j.pr for j, _ in preempt}, set(updated), room, now, 2 * stall_s,
                                             comments, tn if ts.demand else None, review_room),
                      read, write, summary, behind)
    return errors


@dataclasses.dataclass
class Refill:
    """What `_refill` needs from the pass: who was just parked or updated, whether the pools have
    room, and how long a non-head may sit parked before the run says so."""
    parked: set[int]
    updated: set[int]
    room: bool
    now: float
    starve_s: float
    comments: Comments | None = None
    train_waiting: int | None = None  # the merge train with a job queued on a pool: the head waits for it
    review_room: bool = False  # the review pool alone has room (a review park may refill; pass_)


def _starved(repo: str, p: dict, line: str, write: Gh, comments: Comments | None) -> tuple[str, int]:
    """A non-head parked past its bound: (summary suffix, errors). ONE page per (PR, head) -- the
    alarm -- and every later pass only names it (v1.35.0). It used to be an error on every pass, and
    one standing park painted every run red, indistinguishable from a real machinery failure.

    A verdict computed and a verdict DELIVERED are two events: the marker is written ONLY after a
    confirmed publish. NTFY_URL unset, or a push that failed, is an error (the run goes red, as before
    v1.35.0) and writes no marker, so the next pass tries again. Published but the marker refused:
    ntfy's own recent() (6h) is the dedup the next pass reads before paging again."""
    n, sha = int(p["number"]), str(p.get("headRefOid") or "")
    if comments is None:
        from ci_kit.pr_heal import comments_of as comments  # lazy, as pr_heal's own readers
    try:
        marked = any(m == sha for b in comments(repo, n) for m in _STARVED.findall(b or ""))
    except (subprocess.CalledProcessError, ValueError, OSError):
        marked = False
    if marked:
        return "paged already for this head", 0
    title = f"{repo.rsplit('/', 1)[-1]}: #{n} parked, starved of a free pool"
    if recent(title):
        return "paged already (ntfy, last 6h)", 0
    try:
        note = page(title, line[:900], str(p.get("url") or ""))
    except Exception as e:  # noqa: BLE001 -- page() catches OSError only (a malformed URL is ValueError)
        note = f"push FAILED: {e}"
    if not note.startswith("published"):
        print(f"::error::#{n}: parked past its bound and the page was NOT delivered: {note}")
        return f"page NOT delivered ({note}); no marker, the next pass pages again", 1
    body = STARVED.format(sha=sha) + f"\nPR queue: parked past its bound waiting for a free pool ({line}). Paged: {note}"
    if write("pr", "comment", str(n), "-R", repo, "--body", body).returncode:
        note += "; marker refused (the next pass reads ntfy's recent() before paging again)"
    return f"page {note}", 0


def _readmittable(repo: str, j: pr_queue.Job, read: Gh, heads: dict[int, str]) -> int | None:
    """The run's finished `queue admit` job id when the run is at the PR's CURRENT head, else None
    (a plain cancel). A superseded run re-run would start in the caller's concurrency group and
    cancel the new head's run (reviewer F3, 2026-11-30); an unreadable run is no proof either."""
    admit = pr_parkwait.admit_job(run_jobs(repo, j.run, read))
    if admit is None:
        return None
    got = _json(read, "api", f"repos/{repo}/actions/runs/{j.run}")
    sha = str((got or {}).get("head_sha") or "") if isinstance(got, dict) else ""
    return admit if sha and sha == heads.get(j.pr) else None


def _park(repo: str, preempt: list[tuple[pr_queue.Job, str]], write: Gh, summary: list[str],
          read: Gh | None = None, heads: dict[int, str] | None = None) -> int:
    """Label each PR `schedule` named, THEN cancel its run. Returns the errors.

    Label first: `_refill` finds parked work by the label, so a run cancelled on an unlabelled PR
    would be stranded. No label, no cancel -- the job keeps the pool and runs to its end.

    A run with a finished `queue admit` job (a CI workflow's admission, v1.75.0) is RE-ADMITTED
    instead (pr_parkwait.readmit: cancel -> ended -> re-run that job): deferred, its scarce job waits
    PENDING on the wait label rather than reading red (`gh pr checks` prints cancelled as `fail`)
    until the refill. A refused re-admission is an error and leaves the plain preemption."""
    errors = 0
    for j, why in preempt:
        if not _label(repo, j.pr, write, True):
            errors += 1
            print(f"::error::#{j.pr}: could not add `{PARKED}`, so run {j.run} was NOT parked")
            summary.append(f"#{j.pr}: park of run {j.run} skipped: `{PARKED}` could not be added")
            continue
        admit = _readmittable(repo, j, read, heads or {}) if read else None
        if admit is not None:
            err = _grant(pr_parkwait.readmit(repo, j.run, admit, read, write, parked=j.name,
                                             jobs_of=lambda run=j.run: run_jobs(repo, run, read)))
            if err:
                errors += 1
                print(f"::error::#{j.pr}: run {j.run} parked, NOT re-admitted: {err}")
                summary.append(f"#{j.pr}: PARKED run {j.run} ({j.name}), re-admission FAILED: {err}")
            else:
                summary.append(f"#{j.pr}: PARKED run {j.run} ({j.name}) -> re-admitted, waits pending: {why}")
            continue
        got = write("api", "-X", "POST", f"repos/{repo}/actions/runs/{j.run}/cancel")
        if got.returncode:
            errors += 1
            err = _grant((got.stderr or got.stdout or "").strip()[-300:])
            print(f"::error::#{j.pr}: could not park run {j.run}: {err}")
            summary.append(f"#{j.pr}: park of run {j.run} REFUSED: {err}")
            continue  # the label stays; _refill drops it once nothing at the head is parked
        summary.append(f"#{j.pr}: PARKED run {j.run} ({j.name}): {why}")
    return errors


def _wait_turn(repo: str, p: dict, runs: list[dict], r: Refill, beyond: list[str], first: bool,
               read: Gh, write: Gh, summary: list[str]) -> int:
    """A non-head with no room this pass. A `reparkable` review run is re-run whole now (it waits
    pending); otherwise it waits for a free pool, and only the NEXT in line (`first`) can starve.
    Returns the errors."""
    n = int(p["number"])
    if parks := [x for x in runs if reparkable(x)]:
        return _repark(repo, n, parks, read, write, summary)
    since = min((_ts(x.get("updated_at")) or r.now) for x in runs)
    line = f"#{n}: parked ({len(runs)} run(s)) {(r.now - since) / 60:.0f} min, waits for a free pool" + (
        f" (red outside its parked run(s): {', '.join(beyond[:3])} -- refills after every PR that can land)"
        if beyond else "")
    err = 0
    if first and r.now - since > r.starve_s:
        print(f"::warning::parked-pr-starved {line}")
        said, err = _starved(repo, p, line, write, r.comments)
        line = f"PARKED STARVED: {line}; {said}"
    summary.append(line)
    return err


def _refilled(repo: str, n: int, runs: list[dict], rest: list[dict], is_head: bool, room: bool,
              write: Gh, summary: list[str]) -> None:
    """After a refill re-ran `runs`: drop the label unless `rest` still waits (the label is how the
    next pass finds it), and say which rule refilled them."""
    ids = ", ".join(str(x["id"]) for x in runs)
    if rest:
        summary.append(f"#{n}: parked review run(s) {ids} RE-RUN (review pool free, next in landing order); "
                       f"{len(rest)} other parked run(s) wait for a free pool")
        return
    _label(repo, n, write, False)
    summary.append(f"#{n}: parked run(s) {ids} RE-RUN " + ("(queue head)" if is_head else "(pool free, next in landing order)"
                                                         if room else "(review pool free, next in landing order)"))


def _refill(repo: str, prs: list[dict], hn: int | None, r: Refill, read: Gh, write: Gh,
            summary: list[str], behind: Callable[[dict], bool]) -> int:
    """Re-run parked work: the head's now, one non-head's when the pools have room. Never strands:
    a PR with the label and nothing parked left loses the label -- but not while a run is still
    active at its head (that run may be the admission about to end parked, found next pass). A
    non-head parked longer than `starve_s` is named `PARKED STARVED` in every pass and paged once
    per head (`_starved`); waiting is NOT an error, an undelivered page is. Returns the errors."""
    errors, refilled, first = 0, False, True
    looked: list[tuple[dict, list[dict]]] = []
    train_open = any(str(p.get("headRefName") or "").startswith(TRAIN_PREFIX) for p in prs)
    for p in sorted((p for p in prs if any(lb.get("name") == PARKED for lb in p.get("labels") or [])),
                    key=pr_queue.landing_order):
        n = int(p["number"])
        if n in r.parked:
            continue  # parked this pass
        if train_open and any(lb.get("name") == RIDING for lb in p.get("labels") or []):
            # 944 F5: a rider's parked run is the check its TRAIN proves (merge_train `train-tests`);
            # re-running it at the rider's head spends the one heavy slot on a result nothing reads.
            # The label stays: the train lands the PR (closing it) or releases it (label off -> next pass).
            # Only while a train is OPEN: a stray label (crashed train) must not strand the PR (945 #5).
            summary.append(f"#{n}: rides a merge train; its parked run(s) stay parked (the train runs them)")
            continue
        if n in r.updated:  # the update's push is its fresh run: nothing at the new head is parked
            _label(repo, n, write, False)
            summary.append(f"#{n}: updated this run; `{PARKED}` removed")
            continue
        runs, active = parked_runs(repo, p, read)
        if not runs:
            if not active:
                _label(repo, n, write, False)
                summary.append(f"#{n}: nothing parked at its head any more; `{PARKED}` removed")
            continue
        looked.append((p, runs))
    # A PR RED OUTSIDE ITS PARKED RUNS cannot land whatever its re-run says, so it refills LAST, the
    # rule pr_queue.plan gives a base retry ("a red PR's retry never takes a slot a green ready PR could
    # use"). A consumer's #3268 (2026-11-28): lint + image build red on a missing script, lowest number,
    # so each pass's one refill went to it while #3275 -- its fix -- sat parked behind it. ORDER only,
    # never a skip: a misread costs a pass, never strands a PR.
    beyond = {int(p["number"]): red_beyond(repo, p, runs, read) for p, runs in looked} if len(looked) > 1 else {}
    for p, runs in sorted(looked, key=lambda x: (int(x[0]["number"]) != hn, bool(beyond.get(int(x[0]["number"]))),
                                                 pr_queue.landing_order(x[0]))):
        n = int(p["number"])
        is_head = n == hn
        if is_head and p.get("autoMergeRequest") and behind(p):
            summary.append(f"#{n}: head, parked and behind main -> the queue's update is its fresh run")
            continue
        if is_head and r.train_waiting is not None:
            # the train parked it (pass_): re-run now, it would queue on the pool the train waits for,
            # be parked again next pass, and burn an attempt each time. Once the train's jobs hold
            # their runners (no demand), the next pass re-runs it as the head.
            summary.append(f"#{n}: head, parked while merge train #{r.train_waiting} waits on a pool -> re-run after it")
            continue
        ready = runs if is_head or r.room else [x for x in runs if x.get("review")] if r.review_room else []
        if not is_head and (refilled or not ready):
            errors += _wait_turn(repo, p, runs, r, beyond.get(n) or [], first, read, write, summary)
            first = False  # it is the next in line: the ones behind it wait for it, which is queue order
            continue
        rest = [x for x in runs if x not in ready]
        runs = ready
        # no budget needed here: admission and preemption stop parking a run at its MAX_ATTEMPT-th
        # attempt, so a re-run is the last one that can be parked
        errs = [e for e in (rerun(repo, r, write, read) for r in runs) if e]
        if errs:
            errors += 1
            print(f"::error::#{n}: re-run refused: {'; '.join(errs)}")
            summary.append(f"#{n}: parked re-run REFUSED: {'; '.join(errs)}")
            if is_head and not any(r.get("deferred") for r in runs):
                # ONLY plain preemptions (cancelled runs pr_heal's rerun-failed-jobs can redo). A
                # deferred / waiting / held REVIEW park keeps its label: unlabelled, pr_heal would
                # re-run it failed-jobs-only, `decide` would keep its defer, and `queue wait` would
                # wait forever on a label no runner serves, silently (reviewer 941, round 2).
                # pr_queue.blocked lets a CURRENT parked PR red only from the queue's cancels be the
                # head (v1.72.0) BECAUSE this pass re-runs it. Refused, it would be the head again
                # next pass, and the pass after: every merge into main frozen behind a re-run that
                # never comes (reviewer, ledger 941 F1-1). Unlabelled, the next pass skips it as any
                # cancelled red, and pr_heal owns its retry: one pass lost, never the queue.
                _label(repo, n, write, False)
                summary.append(f"#{n}: head re-run refused -> `{PARKED}` removed; skipped from the next pass, pr_heal retries it")
            continue
        refilled |= not is_head
        _refilled(repo, n, runs, rest, is_head, r.room, write, summary)
    return errors
