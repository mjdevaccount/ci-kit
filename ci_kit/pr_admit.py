"""The review gate's ADMISSION: may this PR's full model review take the sealed runner now?

`python -m ci_kit.pr_admit --repo R --pr N --pool POOL [--pending] [--attempt K]`, run twice by
.github/workflows/review-gate.yml (`queue-priority`): in `decide` (with --pending: a head whose
review is still deciding counts as demand) and as the first step of `model review`, before the PR
is checked out (GitHub hands a freed runner to any queued job, often not the oldest). Writes
`attempt=`, `defer=true|false`, `head=`, `why=` to GITHUB_OUTPUT. The policy is pr_queue.admit
(pure); the scheduler that re-runs what this parks is ci_kit/pr_sched.py. Since v1.75.0 a CI
workflow runs it too, as its job `queue admit`, and parks its scarce job on the wait label only
while `attempt` equals github.run_attempt (pr_parkwait, "THE ATTEMPT RULE").

FAILS OPEN: a look that fails, a label that cannot be added (the label is how pr-autoupdate FINDS
parked work), or a run already re-run MAX_ATTEMPT times -- all REVIEW now. A park is never blind.
It ADDS the label, never creates it: pr_sched creates it only after proving its token can re-run
what is parked (`can_act`), so a repo whose token cannot parks nothing here either. A label made
while the grant held carries pr_sched's OFF description once it is lost: that parks nothing too.
Token: the job's GITHUB_TOKEN (pull-requests: write for the label, actions: read for the jobs).

POOL is a label, or the sealed job's runs-on as a JSON label list (the reusable's `sealed-runner`
input, v1.42.0): the scheduler's pool is that list's LAST label (`pool_label`), so the workflow
hands over what its runs-on reads and never re-derives it in shell. A bare label is read exactly as
before; a JSON string (`"label"`) is its label. A value that names no label -- a list that does not
parse, an empty list, a non-string item, an object, a label with quotes/brackets/whitespace -- is
REFUSED (`::error`, exit 2): never read as '' ("not scarce"), never as quoted text no runner carries.
The workflow's fallback then RUNS the review, as for any admission crash (never park blind).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from ci_kit import pr_hold, pr_queue
from ci_kit.pr_sched import MAX_ATTEMPT, PARKED, PARKED_OFF, PRE_JOB, Gh, _tail, active_runs, run_jobs


def head_demand(repo: str, h: dict, pool: str, read: Gh, pending: bool) -> bool:
    """The head has a job queued on `pool`, or (`pending`) a review gate run whose `decide` job has
    not yet decided whether it needs the sealed pool. Its `parked` label is NOT demand: a parked
    head is re-run by the next pass (at once), and then its queued job is the demand -- counting
    the label would park every other PR from the head's update until its new runs finish."""
    for run in active_runs(repo, read, str(h.get("headRefName") or "")):
        if run.get("head_sha") != h.get("headRefOid"):
            continue
        for j in (jobs := run_jobs(repo, int(run["id"]), read)):
            if pool in (j.get("labels") or []) and j.get("status") in ("queued", "waiting", "pending"):
                return True
        pre = next((j for j in jobs if _tail(j.get("name")) == PRE_JOB), None)
        if pending and pre is not None and pre.get("status") != "completed":
            return True
    return False


class PoolError(ValueError):
    """A --pool value that names no label (pool_label)."""


_NOT_IN_A_LABEL = frozenset('"\'[]{},')


def _label(x: object, raw: str) -> str:
    if not isinstance(x, str) or not x.strip() or any(c.isspace() or c in _NOT_IN_A_LABEL for c in x.strip()):
        raise PoolError(f"--pool {raw!r} does not name a runner label (got {x!r}): pass a label, a JSON string, "
                        "or a non-empty JSON list of label strings")
    return x.strip()


def pool_label(raw: str) -> str:
    """The scarce pool a runs-on value names: '' for '' (not scarce), a bare label as it is, a JSON
    string's label, a JSON label list's LAST label. Pure. Anything else raises PoolError -- a
    malformed value is never '' (admit as "not scarce") nor quoted or bracketed text no runner carries."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw[0] not in '["{':
        return _label(raw, raw)
    try:
        got = json.loads(raw)
    except ValueError as e:
        raise PoolError(f"--pool {raw!r} is not valid JSON ({e})") from None
    if isinstance(got, list):
        if not got:
            raise PoolError(f"--pool {raw!r} is an empty label list")
        return [_label(x, raw) for x in got][-1]
    return _label(got, raw)


def admit_main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ci_kit.pr_admit", description="park a non-head PR's job on a scarce pool")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--pool", required=True, help="the scarce pool this job would take: a label or a JSON label list, whose LAST label "
                    "is the pool ('' = not scarce: admit)")
    ap.add_argument("--pending", action="store_true", help="a head still deciding counts as demand (the pre job)")
    ap.add_argument("--attempt", type=int, default=1, help="this run's attempt: from MAX_ATTEMPT on it is never parked")
    args = ap.parse_args(argv)
    try:
        args.pool = pool_label(args.pool)
    except PoolError as e:
        # refused, loudly: exit 2 = "did not look"; the workflow's fallback runs the review
        print(f"::error title=pr-admit::{' '.join(str(e).split())}")
        return 2

    def read(*a: str) -> subprocess.CompletedProcess:
        return subprocess.run(["gh", *a], check=True, capture_output=True, text=True)

    defer, why, hn = False, "pool is not scarce", ""
    try:
        if args.attempt >= MAX_ATTEMPT:
            why = f"attempt {args.attempt}: parked often enough, runs now (no starving)"
        elif args.pool:
            # no statusCheckRollup: the review gate's GITHUB_TOKEN has no checks/statuses read, and
            # the GraphQL rollup would be refused (admission would then never park at all)
            prs = json.loads(read("pr", "list", "-R", args.repo, "--state", "open", "--limit", "200", "--json",
                                  "number,isDraft,isCrossRepository,headRefName,headRefOid,autoMergeRequest,labels,"
                                  "baseRefName,mergeStateStatus,mergeable").stdout)
            me = next((p for p in prs if int(p["number"]) == args.pr), {"number": args.pr})
            # the hold's head as far as this token can see it: a conflicting or stacked PR is never
            # the head. A RED lowest PR it cannot see: that one parks later PRs only while it still
            # has a job queued on the pool (its demand), bounded by MAX_ATTEMPT -- a known gap until
            # callers grant the review gate checks/statuses read
            h = pr_queue.head(prs, pr_queue.blocked(prs, base=pr_hold.default_branch(args.repo, read)))
            hn = str(h["number"]) if h else ""
            # a merge train in flight outranks the member head (pr_queue.admit): its queued job on
            # this pool parks every other PR's. Never `pending`: a train's review gate never asks
            # for the sealed pool (its mode is `train`), so a deciding train is no demand.
            t = next((x for x in pr_queue.trains(prs) if int(x["number"]) != args.pr
                      and head_demand(args.repo, x, args.pool, read, False)), None)
            t_demand = t is not None
            demand = (not t_demand and bool(h) and int(h["number"]) < args.pr
                      and head_demand(args.repo, h, args.pool, read, args.pending))
            defer, why = pr_queue.admit(me, h, demand, t, t_demand)
            if defer:
                labels = json.loads(read("label", "list", "-R", args.repo, "--search", PARKED, "--json",
                                         "name,description").stdout or "[]")
                mine = next((lb for lb in labels if lb.get("name") == PARKED), None)
                if mine is None or str(mine.get("description") or "").startswith(PARKED_OFF[:12]):
                    defer, why = False, f"the PR queue is off (`{PARKED}` {'missing' if mine is None else 'marked OFF'}); running"
            if defer and not any(lb.get("name") == PARKED for lb in me.get("labels") or []):
                # the label is how pr-autoupdate FINDS parked work: no label, no park (never strand)
                r = subprocess.run(["gh", "pr", "edit", str(args.pr), "-R", args.repo, "--add-label", PARKED],
                                   capture_output=True, text=True)
                if r.returncode:
                    defer, why = False, f"could not add `{PARKED}` ({r.stderr.strip()[:200]}); running"
                    print(f"::warning::{why}")
    except (subprocess.CalledProcessError, ValueError, KeyError, OSError) as e:
        # could not look: RUN the job (the check it guards still runs in full) -- never park blind
        defer, why = False, f"admission could not look ({e}); running"
        print(f"::warning::{why}")
    why = " ".join(why.split())  # one line: it is a GITHUB_OUTPUT value
    print(f"defer={str(defer).lower()} head={hn} attempt={args.attempt}: {why}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            # `attempt` = the run attempt this decision is FOR (v1.75.0): a CI job parks only while
            # it equals github.run_attempt, so a re-run that did not re-run the admission ignores a
            # stale park instead of waiting forever (pr_parkwait, "THE ATTEMPT RULE")
            fh.write(f"attempt={args.attempt}\ndefer={str(defer).lower()}\nhead={hn}\nwhy={why}\n")
    return 0


if __name__ == "__main__":
    sys.exit(admit_main())
