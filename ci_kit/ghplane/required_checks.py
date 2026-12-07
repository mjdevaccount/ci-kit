#!/usr/bin/env python3
"""Required status checks that nothing produces -- the drift that pins every PR in a repo.

WHY THIS EXISTS, 2026-10-11. A required check that never reports does not fail: it WAITS. Every
PR in that repo sits at "Expected -- waiting for status to be reported" forever, auto-merge never
fires, and nothing anywhere goes red. The fleet arms auto-merge at PR open and lets CI be the
merge gate, so a renamed CI job, a deleted workflow, or a `paths:` filter on a required job is a
silent stall of every change to that repo. It cost most of 2026-10-11 to find one by hand.

The same day `image-pr-build` became required on app, behind a skip path, which is
exactly the shape that pins PRs if the skip path ever stops reporting. A watcher has to look from
outside both halves: branch protection (what main demands) and CI (what actually reports).

TWO WITNESSES PER REQUIRED CONTEXT, because each is blind where the other sees:
  static    the default branch's workflow files. A context no job can produce is `orphan` (the
            renamed or removed job). A context produced only by workflows with no pull_request
            trigger is `not-on-pr`. One produced only behind a `paths:`/`paths-ignore:` filter on
            the pull_request trigger is `path-filtered` -- a PR outside the filter never gets it.
            A context required from a non-Actions app (an app id other than GitHub Actions) has
            no workflow to find, so static is SKIPPED for it, never guessed.
            WHAT STATIC CANNOT SEE: a COMMIT STATUS. Static reads job NAMES, and a status posted
            through the statuses API by a step (or by anything else) carries the context the
            poster chose, not a job name. app's `queue/position` (2026-11-14) is one: the
            serial merge queue's hold, posted by a step of ci-kit's pr-autoupdate.yml with a PAT,
            so it is required from any app (-1) and no job is named it -- static called it
            `orphan` while every PR merged through it. So a context required from ANY app that
            no job names, but that the dynamic witness saw as a STATUS on a recent PR head, is not
            `orphan`. Only that: a job that does carry the name is still judged (not-on-pr,
            path-filtered, skip-on-failure), and a context required from the ACTIONS app keeps its
            orphan -- a PAT-posted status never satisfies a 15368 requirement and dynamic reads
            names, not posters, so static is the only witness of that stall. A context seen
            NOWHERE (no job, no status, no check run on any head) is still `orphan` and `silent`.
            A status poster that is removed stays unflagged until it has been absent from all
            RECENT_PRS heads (then `silent`), the same lag any dynamic verdict has.
  dynamic   the check runs and statuses on the newest PR heads (opened inside LOOKBACK_D days).
            A context absent from every one of at least MIN_PRS heads is `silent`: whatever the
            YAML says, it is not reporting. Fewer PRs than that is no evidence, and is recorded
            as such rather than read as clean.
SKIP-GREEN, the opposite failure (infra#806, 2026-11-06). A required check that SKIPS does
not wait: GitHub counts it as passing, for protection and for auto-merge. #806's `detect` job died
on runner DNS, its four required `needs: detect` jobs skipped, and it merged ungated. Two kinds:
  skip-on-failure (static) every on-PR producer of a required context has `needs:` and an `if:`
                  with no always()/!cancelled()/failure()/cancelled() -- a failed need SKIPS it.
                  FIX: one `if: always()` re-actors/alls-green job is the only required check
                  (ci-kit `ci-gate-lint` keeps that shape in the workflow).
  merged-skipped  (dynamic) a PR merged inside MERGED_LOOKBACK_H with a required context SKIPPED
                  while another check on its head failed or was cancelled, and that context has NOT
                  since succeeded on the merge commit. Re-validated on main is quiet, by design.
                  "Another check" means one in the SAME check suite (the same workflow run) as the
                  skipped context: only a job of its own run can be the need whose failure skipped
                  it. A red run of an unrelated workflow is not a cause (app #3163, 11-23:
                  pr-autoupdate's `update / update armed PRs` CANCELLED by its own concurrency group
                  beside a paths-skipped `image-pr-build` whose `changes` need was GREEN, flagged
                  and never clearable, since that job never runs on a push). A check with no suite
                  read is counted (fail closed).

Plus `unprotected`: auto-merge is armed at open, so a main with no protection merges a PR the
moment it opens, with no CI at all. And `auto-merge-off`: with allow_auto_merge false the repo
has no auto-merge to arm, so `gh pr merge --auto` merges AT ONCE when nothing is required, or
fails when something is -- either way CI is not the gate.

EVERY REGISTRY REPO, BY CONSTRUCTION (2026-11-03). The repos are every repo of the caller's
registry (--repos-file, ci_kit.ghplane.registry); there is no opt-in tag. Until then the audit read
an opt-in `required-checks` tag, and lib-c, lib-pub and lib-d had never been tagged: lib-c PR #6
merged 36 seconds before its last check finished (no protection, allow_auto_merge false) while
this audit reported "clean (11 repos)". A list a repo must be ADDED to is the hand-kept list
again. The protected branch is each repo's DEFAULT branch, read from the API: a hardcoded `main`
is why ledger (default `master`) was left out on purpose and never audited at all.

THE PUSH BLOCK AND THE SECRET FENCE (2026-10-26, Gheist: a stolen token pushes a workflow that
prints the repo's secrets). Required checks gate a PR, not a push, and not the owner: every token
in the fleet acts as the repo OWNER, so with enforce_admins off it merges past the checks, and
with no pull_request rule it pushes main directly. Main-only secrets live in environments whose
deployment branches are `main`, which is worth nothing if main takes a direct push. Three kinds:
  admin-bypass    protected main with enforce_admins off.
  direct-push     no pull_request rule (ruleset "main: changes via PR only") and no classic review
                  requirement: a token that can push writes main with no PR.
  env-any-branch  an environment holding secrets with NO deployment-branch policy, so a workflow on
                  any branch reads them. shared-ci `admin` (an ADMIN token, Administration on every
                  repo) was this until 2026-10-26 while admin-op.yml's header said "main only".
FIX: an admin operation -- require the check (protection strict + admins enforced), enforce
admins, a "changes via PR only" ruleset, allow auto-merge. env-any-branch: set the environment's
deployment_branch_policy with an owner token and `gh api`.

STRICT WITH NOTHING UPDATING (2026-11-28, lib-d#32). `strict-no-updater`: the default
branch requires PRs to be up to date (classic `required_status_checks.strict`, or a ruleset
`required_status_checks` rule with `strict_required_status_checks_policy`) and has no
an updater: .github/workflows/pr-autoupdate.yml (ci-kit pr-autoupdate's caller) or
pr-autoupdate-self.yml, either one counting only if something but workflow_call triggers it (ci-kit's
own pr-autoupdate.yml is the reusable, which runs nothing by itself). Nothing then updates a branch
that falls BEHIND, so every armed PR waits for a hand update after the next merge, and nothing goes
red. A one-off scan that day found lib-d, lib-b and svc-a with the gap. The
updater files are read only when the branch is strict; a 404 is "absent", any other failed read is
`unqueried`, never clean.

THE GATE THAT RUNS BUT CANNOT BLOCK (2026-11-30, runner-host#733). The opposite direction from
`orphan`: a required context nothing produces WAITS; a produced gate nothing requires PASSES RED.
runner-host's `consumer-words / lint` ran on every PR and failed on #733, which merged anyway: the
context was never added to protection. Two kinds:
  unrequired-gate  an on-PR job calling a ci-kit gate reusable (`mjdevaccount/ci-kit/.github/
                   workflows/<f>.yml`, f not in NON_GATES) whose context no required context
                   matches AND that no required job reaches through `needs:` (an alls-green
                   `gate` covers every job it needs). The same day svc-b's
                   gitleaks and doc-refs were this. FIX: require it, or `needs:` it from the gate.
  queue-drift      pr-autoupdate's `required-checks` input (the merge queue's copy of protection,
                   "keep them in step" in every caller) differs from the required contexts. The
                   queue ignores a context it does not list. Two of two mirrors read that day had
                   drifted. `queue/position` is excluded, as ci-kit's own doc says it must be.
                   The list is split as ci-kit splits it: since v1.79.1 a comma inside ( ) is part
                   of the name (a matrix job's), so lib-c's matrix list is NOT drift at @v1.
                   `required-checks: auto` (ci-kit v1.113.0) has NO copy: ci-kit reads protection
                   every run, so it never drifts. Below v1.113.0 (an exact older pin) `auto` is a
                   check NAMED auto and is reported as drift, with the pin as the fix.

`unqueried` (any API read that failed) makes the run exit 2. UNCHECKED is not clean.

Exit 0 clean, 1 findings, 2 could not finish looking. `--status-file PATH` also writes the result
as JSON for the caller's own surfaces. Reading branch protection needs an OWNER-level `gh` token (an
App token without Administration read cannot), which is also why the FIX for a finding is an admin
operation, never this read-only audit.

Usage: python -m ci_kit.ghplane.required_checks --repos-file FILE [--owner O] [--status-file PATH]
       [--json] | --selftest
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import json
import pathlib
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple
from urllib.parse import quote

from ci_kit.ghplane import (
    gh_net,  # the ONE retried gh read + the namer of why gh failed (network vs auth)
    registry,  # the repos: the caller's registry (module doc: no opt-in tag)
)

BRANCH = "main"     # the default only for the pure helpers; audit_repo reads each repo's own
ACTIONS_APP_ID = 15368
LOOKBACK_D = 30
RECENT_PRS = 5
MIN_PRS = 3
GH_TIMEOUT_S = 45
PR_EVENTS = ("pull_request", "pull_request_target")
WILDCARD = "*"
UPDATER = ".github/workflows/pr-autoupdate.yml"    # ci-kit pr-autoupdate's caller (module doc)
# ci-kit's own pr-autoupdate.yml IS the reusable (workflow_call only); its updater is this caller
# beside it (2026-11-14).
UPDATER_SELF = ".github/workflows/pr-autoupdate-self.yml"
CI_KIT_REUSABLE = re.compile(r"^mjdevaccount/ci-kit/\.github/workflows/([\w.-]+\.ya?ml)@")
# ci-kit reusables that are not merge gates (queue, release, heal, schedule plumbing). A NEW ci-kit
# reusable is a gate until listed here, so an unlisted one is loud, never silently skipped.
NON_GATES = frozenset({"pr-autoupdate.yml", "pr-autoupdate-self.yml", "merge-train.yml", "pr-heal.yml",
                       "ci-green.yml", "relock.yml", "tag-version.yml", "version-tag.yml", "major-tag.yml"})
QUEUE_REUSABLES = frozenset({"pr-autoupdate.yml", "pr-autoupdate-self.yml", "merge-train.yml"})
QUEUE_EXEMPT = frozenset({"queue/position"})    # ci-kit pr-autoupdate.yml: keep it OUT of required-checks
# ci-kit's own splitter for `required-checks` (ci_kit/pr_queue.py check_names, v1.79.1, ci-kit#211): a
# comma inside ( ) belongs to the name, so a matrix job's `pytest (ubuntu-latest, 3.12)` is listable.
# A caller pinned to an exact tag before that split on every comma (QUEUE_PAREN_SPLIT_SINCE).
QUEUE_NAME_SEP = re.compile(r",(?![^()]*\))")
QUEUE_PAREN_SPLIT_SINCE = (1, 79, 1)
# `required-checks: auto` (ci-kit v1.113.0, ci_kit/queue_drift.py resolve): read from protection at run
# time, so there is no copy to drift. An exact pin below this reads `auto` as one check's name.
QUEUE_AUTO_SINCE = (1, 113, 0)
MERGED_LOOKBACK_H = 72      # the audit runs daily; 72h spans a weekend the workstation is off
MERGED_PRS = 50             # page size; pages continue until one ends before the window
MERGED_PAGES = 10           # a window deeper than this is `unqueried`, never a short read
FAILED = frozenset({"failure", "cancelled", "timed_out", "startup_failure", "action_required"})
# A status function that lets a job run after a need failed: always(), !cancelled(), or a bare
# failure(). Any success() or !failure() beside it re-imposes the skip, and so does anything this
# cannot read: unclear is FLAGGED (fail closed), never cleared.
_RUNS_PAST = re.compile(r"(?<![!\w])always\(|!cancelled\(|(?<![!\w])failure\(")
_SKIPS_AGAIN = re.compile(r"(?<!\w)success\(|!failure\(")
# A failed need's outputs read as '' and its result as 'failure': `== 'true'`, `== 'success'` or a
# bare truthiness test goes FALSE and the job skips green, always() or not (review 2026-11-06:
# the likely wrong fix for #806 is always() bolted onto the old condition). Only `!=` survives.
_NEED_READ = re.compile(r"needs\.[\w-]+\.(?:outputs\.[\w-]+|result)(?![\w-]|!=)")


class Producer(NamedTuple):
    pattern: str        # fullmatch regex for the check-run name this job posts
    workflow: str
    on_pr: bool
    path_filtered: bool
    skips_on_failure: bool = False     # has `needs:` and its `if:` never runs past a failed need


# ---- the pure half: what a workflow produces, and what a required context is missing --------

def pr_trigger(on: object, branch: str = BRANCH) -> tuple[bool, bool]:
    """(runs on a PR at all, only behind a paths filter) for a PR INTO `branch`. `on` is the parsed
    YAML `on:` value."""
    if isinstance(on, str):
        return on in PR_EVENTS, False
    if isinstance(on, list):
        return any(e in PR_EVENTS for e in on), False
    if not isinstance(on, dict):
        return False, False
    # A PR event whose branch filter excludes the default branch never fires on a PR INTO it.
    events = [e for e in PR_EVENTS if e in on and _targets(on[e], branch)]
    if not events:
        return False, False
    # Filtered only if EVERY PR event filters by path: one unfiltered event reports on every PR.
    filtered = all(isinstance(on[e], dict) and ("paths" in on[e] or "paths-ignore" in on[e])
                   for e in events)
    return True, filtered


def _targets(cfg: object, branch: str) -> bool:
    if not isinstance(cfg, dict):
        return True
    def hit(globs: object) -> bool:
        globs = [globs] if isinstance(globs, str) else globs if isinstance(globs, list) else []
        return any(fnmatch.fnmatchcase(branch, str(g)) for g in globs)
    if "branches" in cfg and not hit(cfg["branches"]):
        return False
    return not ("branches-ignore" in cfg and hit(cfg["branches-ignore"]))


def _name_regex(name: str) -> str:
    """A job's display name as a regex: a `${{ expr }}` is filled in at run time, so it is `.+`."""
    parts = re.split(r"\$\{\{.*?\}\}", name)
    return ".+".join(re.escape(p) for p in parts)


def skips_on_failure(job: dict) -> bool:
    """A job that SKIPS when a need fails: it has `needs:` and its `if:` (default success())
    calls none of always()/failure()/cancelled(). A skip reads green to protection."""
    cond = re.sub(r"\s+", "", str(job.get("if", "")))
    return bool(job.get("needs")) and not (_RUNS_PAST.search(cond) and not _SKIPS_AGAIN.search(cond)
                                           and not _NEED_READ.search(cond))


def producers(path: str, wf: object, branch: str = BRANCH) -> list[Producer]:
    if not isinstance(wf, dict):
        return []
    # PyYAML reads the bare key `on` as boolean True (YAML 1.1); both spellings are the trigger.
    on_pr, filtered = pr_trigger(wf.get("on", wf.get(True)), branch)
    out = []
    jobs = wf.get("jobs")
    for key, job in (jobs.items() if isinstance(jobs, dict) else []):
        if not isinstance(job, dict):
            continue
        name = str(job.get("name") or key)
        # A name that is ALL expression matches every context; it can neither prove nor refute an
        # orphan, so it is kept as a wildcard producer that classify() refuses to judge with.
        skip = skips_on_failure(job)
        if not re.sub(r"\$\{\{.*?\}\}", "", name).strip():
            out.append(Producer(WILDCARD, path, on_pr, filtered, skip))
            continue
        rx = _name_regex(name)
        if isinstance(job.get("strategy"), dict) and "matrix" in job["strategy"]:
            rx += r"( \(.+\))?"               # GitHub appends the matrix values to the name
        if "uses" in job:                     # reusable workflow: posts "<caller> / <called job>"
            rx += r" / .+"
        out.append(Producer(rx, path, on_pr, filtered, skip))
    return out


def classify(contexts: dict[str, int | None], prods: list[Producer] | None,
             seen: list[set[str]] | None, branch: str = BRANCH,
             statuses: set[str] | None = None) -> list[dict]:
    """Findings for one repo. `contexts` maps a required context to the app id that must post it
    (None = any app). `prods` None = the workflows could not be read (static not judged).
    `seen` = the context names reported on each recent PR head, newest first; None = not read.
    `statuses` = the contexts seen as a commit STATUS (not a check run) on any of those heads:
    an any-app context no job names is not `orphan` if it is one (module doc, WHAT STATIC CANNOT SEE)."""
    out = []
    for ctx, app in sorted(contexts.items()):
        if prods is not None and app in (None, ACTIONS_APP_ID):
            hits = [p for p in prods if p.pattern != WILDCARD and re.fullmatch(p.pattern, ctx)]
            on_pr = [p for p in hits if p.on_pr]
            if not hits and any(p.pattern == WILDCARD for p in prods):
                pass                          # an all-expression job name might post it: dynamic judges
            elif not hits and app is None and ctx in (statuses or ()):
                pass                          # posted as a status by API, not by a named job
            elif not hits:
                out.append({"context": ctx, "kind": "orphan",
                            "detail": f"no job in any workflow on {branch} produces it"})
            elif not on_pr:
                out.append({"context": ctx, "kind": "not-on-pr",
                            "detail": "only " + ", ".join(sorted({p.workflow for p in hits}))
                            + ", which never runs on a pull_request"})
            elif all(p.path_filtered for p in on_pr):
                out.append({"context": ctx, "kind": "path-filtered",
                            "detail": "only behind a paths filter in "
                            + ", ".join(sorted({p.workflow for p in on_pr}))
                            + " - a PR outside it waits forever"})
            elif all(p.skips_on_failure for p in on_pr):
                out.append({"context": ctx, "kind": "skip-on-failure",
                            "detail": "every producer (" + ", ".join(sorted({p.workflow for p in on_pr}))
                            + ") has `needs:` and no always()/!cancelled() - a failed need SKIPS it and a "
                            "skip reads green; require one `if: always()` alls-green aggregate instead"})
        if seen is not None and len(seen) >= MIN_PRS and not any(ctx in s for s in seen):
            out.append({"context": ctx, "kind": "silent",
                        "detail": f"reported on none of the last {len(seen)} PR heads"})
    return out


def _needs(job: object) -> list[str]:
    n = job.get("needs") if isinstance(job, dict) else None
    return [n] if isinstance(n, str) else [str(x) for x in n] if isinstance(n, list) else []


def unrequired_gates(wfs: dict[str, object], contexts: dict[str, int | None],
                     branch: str = BRANCH) -> list[dict]:
    """`unrequired-gate` (module doc). `wfs` = workflow file name -> parsed YAML."""
    out = []
    for path, wf in sorted(wfs.items()):
        if not isinstance(wf, dict) or not pr_trigger(wf.get("on", wf.get(True)), branch)[0]:
            continue
        jobs = wf.get("jobs") if isinstance(wf.get("jobs"), dict) else {}
        def is_required(key: str, path: str = path, jobs: dict = jobs) -> bool:
            prods = producers(path, {"on": ["pull_request"], "jobs": {key: jobs[key]}}, branch)
            # an all-expression name (WILDCARD) can be any context: counted as required, never flagged
            return any(p.pattern == WILDCARD or any(re.fullmatch(p.pattern, c) for c in contexts)
                       for p in prods)
        required = {k for k in jobs if is_required(k)}
        covered, todo = set(required), list(required)
        while todo:                           # everything a required job needs, transitively
            for n in _needs(jobs.get(todo.pop())):
                if n not in covered:
                    covered.add(n)
                    todo.append(n)
        for key, job in jobs.items():
            m = CI_KIT_REUSABLE.match(str(job.get("uses", ""))) if isinstance(job, dict) else None
            if m and m.group(1) not in NON_GATES and key not in covered:
                filtered = pr_trigger(wf.get("on", wf.get(True)), branch)[1]
                out.append({"context": f"{job.get('name') or key} / *", "kind": "unrequired-gate",
                            "detail": f"{path} job `{key}` runs ci-kit {m.group(1)} on PRs, but no required "
                                      "context or required job's needs covers it - a red run merges"
                                      + ("; its workflow is PATH-FILTERED, so requiring it pins PRs outside the "
                                         "filter: move the job to an unfiltered workflow first" if filtered else "")})
    return out


def _pin_at_least(uses: str, since: tuple[int, int, int]) -> bool:
    """Does the reusable at this `uses:` ref carry a ci-kit feature released at `since`? Yes for a moving
    ref (`@v1`, a branch, a sha) and a local copy; no only for an exact tag older than `since`."""
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", uses.rpartition("@")[2]) if "@" in uses else None
    return not m or tuple(int(x) for x in m.groups()) >= since


def _paren_split(uses: str) -> bool:
    """Does the reusable at this `uses:` ref read a comma inside ( ) as part of a name (ci-kit v1.79.1)?"""
    return _pin_at_least(uses, QUEUE_PAREN_SPLIT_SINCE)


def queue_drift(wfs: dict[str, object], contexts: dict[str, int | None]) -> list[dict]:
    """`queue-drift` (module doc): every job, in any workflow file, that calls a queue reusable
    (QUEUE_REUSABLES, ci-kit's or a local copy) with a non-empty `required-checks` input. By what it
    CALLS, never by file name: merge-train.yml keeps a second copy (review of #639)."""
    want = set(contexts) - QUEUE_EXEMPT
    out = []
    for name, wf in sorted(wfs.items()):
        path = f".github/workflows/{name}"
        jobs = wf.get("jobs") if isinstance(wf, dict) and isinstance(wf.get("jobs"), dict) else {}
        for key, job in jobs.items():
            uses = str(job.get("uses", "")) if isinstance(job, dict) else ""
            if uses.split("@")[0].rsplit("/", 1)[-1] not in QUEUE_REUSABLES:
                continue
            w = job.get("with") if isinstance(job, dict) else None
            raw = w.get("required-checks") if isinstance(w, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                continue                      # '' = every check: nothing to drift from
            if raw.strip().lower() == "auto" and _pin_at_least(uses, QUEUE_AUTO_SINCE):
                continue                      # auto = read from protection every run: no copy to drift
            paren = _paren_split(uses)
            have = {c.strip() for c in (QUEUE_NAME_SEP if paren else re.compile(",")).split(raw) if c.strip()}
            if have != want:
                miss, extra = sorted(want - have), sorted(have - want)
                # a caller pinned below v1.79.1 splits on EVERY comma, so a context NAME holding one
                # (a matrix job: "pytest (ubuntu-latest, 3.12)") cannot be listed until it moves to v1
                comma = [] if paren else sorted(c for c in want if "," in c)
                old_auto = raw.strip().lower() == "auto"
                out.append({"context": "-", "kind": "queue-drift",
                            "detail": f"{path} job `{key}` required-checks differs from protection - "
                                      f"missing {miss}, extra {extra}; the queue ignores what it does not list"
                                      + (f"; UNLISTABLE at this pin (a comma in the name; ci-kit splits on "
                                         f"every ',' before v1.79.1 -- move the pin to @v1): {comma}"
                                         if comma else "")
                                      + ("; `auto` at this pin is ONE check named auto (ci-kit reads it from "
                                         "protection since v1.113.0 -- move the pin to @v1)" if old_auto else "")})
    return out


def _verdict(conclusions: set[str]) -> str:
    """One check name's verdict across its runs (re-runs post again under the same name):
    any success wins, else a failure, else skipped, else whatever else it said."""
    for v in ("success", *sorted(FAILED), "skipped"):
        if v in conclusions:
            return "failed" if v in FAILED else v
    return next(iter(sorted(conclusions)), "none")


def merged_skipped(contexts: dict[str, int | None], merged: list[dict]) -> list[dict]:
    """`merged-skipped` (module doc). `merged` rows: number, merge_sha, head = check name -> set of
    conclusions on the PR head, merge = the same on the merge commit (None = not read), suites =
    check name -> set of check-suite ids on the head (absent = not read). Pure."""
    out = []
    for pr in merged:
        head = {n: _verdict(c) for n, c in (pr.get("head") or {}).items()}
        red = sorted(n for n, v in head.items() if v == "failed")
        if not red:
            continue                          # a skip with nothing red beside it is a paths skip
        suites = pr.get("suites") or {}
        merge = {n: _verdict(c) for n, c in (pr.get("merge") or {}).items()}
        for ctx in sorted(contexts):
            if head.get(ctx) != "skipped" or merge.get(ctx) == "success":
                continue
            # Only a red check of the skipped context's OWN run can have skipped it (module doc).
            own = suites.get(ctx)
            failed = [n for n in red if not own or not suites.get(n) or own & suites[n]]
            if failed:
                out.append({"context": ctx, "kind": "merged-skipped",
                            "detail": f"PR #{pr['number']} MERGED with it skipped while {', '.join(failed)} "
                                      f"failed; not since green on {str(pr.get('merge_sha'))[:7]} - re-run it there"})
    return out


# ---- the live half --------------------------------------------------------------------------

class Unqueried(RuntimeError):
    pass


def _gh_raw(argv: list[str]) -> tuple[int, str, str]:
    """One `gh` call -> (rc, stdout, stderr); a timeout or a missing gh is rc 127 with its words."""
    try:
        r = subprocess.run(["gh", *argv], capture_output=True, text=True,
                           timeout=GH_TIMEOUT_S, check=False, encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", f"{type(e).__name__}: {e}"
    return r.returncode, r.stdout, r.stderr


def gh(path: str, *extra: str, allow_404: bool = False) -> object:
    """`gh api` for a READ (every call this audit makes is one), retried over a network or gateway
    blink by ci_kit.ghplane.gh_net; a read that fails every attempt is Unqueried in gh's own words."""
    rc, out, err = gh_net.read(lambda a: _gh_raw(a), ["api", *extra, path])
    if rc != 0:
        if allow_404 and ("HTTP 404" in err or '"status":"404"' in out):
            return None
        raise Unqueried(f"{path}: {(err or out).strip()[:200]}")
    if "-H" in extra:                         # raw file content
        return out
    return json.loads(out) if out.strip() else None


class Env(NamedTuple):
    name: str
    policy: object          # deployment_branch_policy as returned (None = any branch)
    patterns: list          # [(name, type)] of its custom deployment-branch policies
    secrets: int


def _fenced(env: Env, branch: str = BRANCH) -> bool:
    """Fenced = custom policies that are ALL the exact default branch. `protected_branches` is not:
    with no protection rule anywhere it admits every branch, and it admits any protected branch."""
    p = env.policy if isinstance(env.policy, dict) else {}
    return bool(p.get("custom_branch_policies") and env.patterns
                and all(pt == (branch, "branch") for pt in env.patterns))


def gate_findings(prot: object, rules: object, envs: list[Env],
                  bypass: dict[int, list] | None = None, branch: str = BRANCH) -> list[dict]:
    """The push block and the secret fence (module doc). Pure: prot/rules as the API returns them,
    `bypass` = ruleset id -> its bypass_actors (the rules endpoint does not carry them)."""
    out: list[dict] = []
    rules = [r for r in rules if isinstance(r, dict)] if isinstance(rules, list) else []
    classic = isinstance(prot, dict)
    if classic and not (prot.get("enforce_admins") or {}).get("enabled"):
        out.append({"context": "-", "kind": "admin-bypass",
                    "detail": "enforce_admins off - every owner token acts as the owner and merges past the checks"})
    if classic or rules:                      # neither: `unprotected` already says it
        pr = [r for r in rules if r.get("type") == "pull_request"]
        open_pr = [r for r in pr if (bypass or {}).get(r.get("ruleset_id"), ["unread"])]
        classic_pr = classic and prot.get("required_pull_request_reviews")
        if not classic_pr and (not pr or len(open_pr) == len(pr)):
            why = ("the pull_request rule's ruleset has bypass actors (or was not read)" if pr
                   else "no pull_request rule")
            out.append({"context": "-", "kind": "direct-push",
                        "detail": f"{why} - a token that can push writes {branch} with no PR"})
    for e in envs:
        if e.secrets and not _fenced(e, branch):
            out.append({"context": e.name, "kind": "env-any-branch",
                        "detail": f"environment holds {e.secrets} secret(s) and is not fenced to exactly "
                                  f"`{branch}` (policy {e.policy}, patterns {e.patterns}) - other refs read them"})
    return out


def strict(prot: object, rules: object) -> bool:
    """Does the default branch require PRs to be up to date: classic `strict`, or a ruleset
    required_status_checks rule with `strict_required_status_checks_policy` (module doc)."""
    classic = isinstance(prot, dict) and (prot.get("required_status_checks") or {}).get("strict") is True
    return classic or any(
        isinstance(r, dict) and r.get("type") == "required_status_checks"
        and (r.get("parameters") or {}).get("strict_required_status_checks_policy") is True
        for r in (rules if isinstance(rules, list) else []))


def updater_findings(prot: object, rules: object, updater: bool | None, branch: str = BRANCH) -> list[dict]:
    """`strict-no-updater` (module doc). `updater` = an updater is on `branch`; None = not read, which
    is only allowed when the branch is not strict (audit_repo reads it whenever it is)."""
    if not strict(prot, rules) or updater:
        return []
    if updater is None:
        raise Unqueried(f"{UPDATER} on {branch} was not read")
    return [{"context": "-", "kind": "strict-no-updater",
             "detail": f"{branch} requires branches up to date and no {UPDATER} (or -self) runs on it - every armed "
                       "PR goes BEHIND at the next merge and waits for a hand update"}]


def runs_itself(wf: object) -> bool:
    """A workflow something triggers other than workflow_call: a reusable alone updates nothing."""
    on = wf.get("on", wf.get(True)) if isinstance(wf, dict) else None
    events = [on] if isinstance(on, str) else on if isinstance(on, (list, dict)) else []
    return any(e != "workflow_call" for e in events)


def _workflow(raw: str) -> object:
    import yaml  # lazily, as workflow_producers: CI's --selftest swaps this out and needs no PyYAML

    try:
        return yaml.safe_load(raw)
    except yaml.YAMLError as e:
        raise Unqueried(f"updater workflow does not parse: {e}") from e


def has_updater(slug: str, branch: str) -> bool:
    """UPDATER_SELF or UPDATER on `branch` and runs_itself. A 404 is an answer (absent); any other
    failure is Unqueried, never "no updater"."""
    for path in (UPDATER_SELF, UPDATER):
        raw = gh(f"repos/{slug}/contents/{path}?ref={quote(branch, safe='')}",
                 "-H", "Accept: application/vnd.github.raw", allow_404=True)
        if raw is not None and runs_itself(_workflow(str(raw))):
            return True
    return False


def environments(slug: str) -> list[Env]:
    """Every read must answer: a missing count is unqueried, never zero secrets."""
    listing = gh(f"repos/{slug}/environments?per_page=100") or {}
    out = []
    for e in listing.get("environments") or []:
        base = f"repos/{slug}/environments/{quote(e['name'], safe='')}"
        sec = gh(f"{base}/secrets?per_page=100")
        if not isinstance(sec, dict) or "total_count" not in sec:
            raise Unqueried(f"{base}/secrets: no total_count")
        pats = []
        if (e.get("deployment_branch_policy") or {}).get("custom_branch_policies"):
            bp = gh(f"{base}/deployment-branch-policies?per_page=100") or {}
            pats = [(p.get("name"), p.get("type", "branch")) for p in bp.get("branch_policies") or []]
        out.append(Env(e["name"], e.get("deployment_branch_policy"), pats, int(sec["total_count"])))
    return out


def ruleset_bypass(slug: str, rules: object) -> dict[int, list]:
    ids = {r.get("ruleset_id") for r in rules if isinstance(r, dict) and r.get("type") == "pull_request"} \
        if isinstance(rules, list) else set()
    return {i: (gh(f"repos/{slug}/rulesets/{i}") or {}).get("bypass_actors", ["unread"]) for i in ids if i}


def repo_settings(slug: str) -> tuple[str, bool]:
    """(default branch, allow_auto_merge). Both must answer: a guessed `main` is how a `master`
    repo went unaudited, and a missing flag is unqueried, never "auto-merge on"."""
    meta = gh(f"repos/{slug}")
    if not isinstance(meta, dict) or not meta.get("default_branch") \
            or not isinstance(meta.get("allow_auto_merge"), bool):
        raise Unqueried(f"repos/{slug}: no default_branch / allow_auto_merge in the answer")
    return str(meta["default_branch"]), meta["allow_auto_merge"]


def required_contexts(slug: str, branch: str) -> tuple[bool, dict[str, int | None], object, object]:
    """(protected at all, context -> app id, raw protection, raw rules) from branch protection
    AND rulesets. The raw reads go on to gate_findings."""
    out: dict[str, int | None] = {}
    b = quote(branch, safe="")
    prot = gh(f"repos/{slug}/branches/{b}/protection", allow_404=True)
    if isinstance(prot, dict):
        rsc = prot.get("required_status_checks") or {}
        for c in rsc.get("checks") or []:
            out[c["context"]] = c.get("app_id")
        for c in rsc.get("contexts") or []:
            out.setdefault(c, None)
    rules = gh(f"repos/{slug}/rules/branches/{b}") or []
    for rule in rules if isinstance(rules, list) else []:
        if rule.get("type") == "required_status_checks":
            for c in (rule.get("parameters") or {}).get("required_status_checks") or []:
                out.setdefault(c["context"], c.get("integration_id"))
    # PROTECTED MEANS "REQUIRES A CHECK". Protection that only requires a review, or a ruleset
    # that only blocks force-push, still lets an armed auto-merge land with no CI at all.
    return bool(out), out, prot, rules


def workflow_files(slug: str, branch: str) -> dict[str, object]:
    b = quote(branch, safe="")
    listing = gh(f"repos/{slug}/contents/.github/workflows?ref={b}", allow_404=True) or []
    files = [f for f in listing if f.get("type") == "file" and f["name"].endswith((".yml", ".yaml"))]
    if not files:
        return {}
    import yaml  # only once there is a file: CI's --selftest must not need PyYAML

    wfs: dict[str, object] = {}
    for f in files:
        raw = gh(f"repos/{slug}/contents/{f['path']}?ref={b}",
                 "-H", "Accept: application/vnd.github.raw")
        try:
            wfs[f["name"]] = yaml.safe_load(str(raw))
        except yaml.YAMLError as e:
            raise Unqueried(f"{slug}/{f['path']} does not parse: {e}") from e
    return wfs


def workflow_producers(wfs: dict[str, object], branch: str) -> list[Producer]:
    return [p for name, wf in wfs.items() for p in producers(name, wf, branch)]


def recent_seen(slug: str, now: dt.datetime) -> tuple[list[set[str]], set[str]]:
    """(every context reported on each recent PR head, the contexts seen as a commit STATUS on
    any of them). The second is what classify() keeps static's job-name witness away from."""
    prs = gh(f"repos/{slug}/pulls?state=all&sort=created&direction=desc&per_page={RECENT_PRS}") or []
    cutoff = now - dt.timedelta(days=LOOKBACK_D)
    seen: list[set[str]] = []
    statuses: set[str] = set()
    for pr in prs:
        created = dt.datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00"))
        if created < cutoff:
            continue
        sha = pr["head"]["sha"]
        runs = gh(f"repos/{slug}/commits/{sha}/check-runs?per_page=100") or {}
        stat = gh(f"repos/{slug}/commits/{sha}/status?per_page=100") or {}
        posted = {s["context"] for s in stat.get("statuses") or []}
        statuses |= posted
        seen.append({r["name"] for r in runs.get("check_runs") or []} | posted)
    return seen, statuses


def _ts(iso: str) -> dt.datetime:
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _runs(slug: str, sha: str) -> tuple[dict[str, set[str]], dict[str, set[int]]]:
    """(check name -> conclusions, check name -> check-suite ids) for the runs on `sha`."""
    runs = gh(f"repos/{slug}/commits/{sha}/check-runs?per_page=100") or {}
    out: dict[str, set[str]] = {}
    suites: dict[str, set[int]] = {}
    for r in runs.get("check_runs") or []:
        out.setdefault(r["name"], set()).add(str(r.get("conclusion") or r.get("status") or "none"))
        suite = (r.get("check_suite") or {}).get("id")
        if suite is not None:
            suites.setdefault(r["name"], set()).add(suite)
    return out, suites


def recent_merges(slug: str, contexts: dict[str, int | None], now: dt.datetime) -> list[dict]:
    """PRs merged inside MERGED_LOOKBACK_H, with their head's check runs; the merge commit's runs
    only where a required context was skipped beside a failure (the one case that needs them)."""
    cutoff = now - dt.timedelta(hours=MERGED_LOOKBACK_H)
    prs: list[dict] = []
    for page in range(1, MERGED_PAGES + 1):
        batch = gh(f"repos/{slug}/pulls?state=closed&sort=updated&direction=desc"
                   f"&per_page={MERGED_PRS}&page={page}") or []
        prs += batch
        # Sorted by updated_at, which is never before merged_at: a page that ends before the
        # window, or a short page, holds every merge inside it. Else read on.
        if len(batch) < MERGED_PRS or _ts(batch[-1]["updated_at"]) < cutoff:
            break
    else:
        raise Unqueried(f"{slug}: {MERGED_PAGES * MERGED_PRS} closed PRs and still inside the "
                        f"{MERGED_LOOKBACK_H}h window - merges past them were NOT read")
    out = []
    for pr in prs:
        if not pr.get("merged_at"):
            continue
        if _ts(pr["merged_at"]) < cutoff:
            continue
        head, suites = _runs(slug, pr["head"]["sha"])
        row = {"number": pr["number"], "merge_sha": pr.get("merge_commit_sha"),
               "head": head, "suites": suites, "merge": None}
        if merged_skipped(contexts, [row]) and row["merge_sha"]:
            row["merge"] = _runs(slug, row["merge_sha"])[0]
        out.append(row)
    return out


def audit_repo(slug: str, now: dt.datetime) -> dict:
    """One OWNER/NAME -> {repo, findings, unqueried, ...}."""
    row: dict = {"repo": slug, "findings": [], "unqueried": []}
    # ANY exception is `unqueried`, not just ours: a KeyError on an API shape or a workflow file
    # that is not UTF-8 escaping pool.map would exit 1, which reads as "findings", not 2.
    try:
        branch, auto_merge = repo_settings(slug)
        row["branch"] = branch
        protected, contexts, prot, rules = required_contexts(slug, branch)
        envs = environments(slug)
        bypass = ruleset_bypass(slug, rules)
    except Exception as e:                    # noqa: BLE001
        row["unqueried"].append(f"protection: {type(e).__name__}: {e}"[:300])
        return row
    row["required"] = sorted(contexts)
    gate = gate_findings(prot, rules, envs, bypass, branch)
    try:                                      # before `unprotected`: strict with no contexts still holds
        gate += updater_findings(prot, rules, has_updater(slug, branch) if strict(prot, rules) else None, branch)
    except Exception as e:                    # noqa: BLE001
        row["unqueried"].append(f"updater: {type(e).__name__}: {e}"[:300])
    if not auto_merge:
        gate.append({"context": "-", "kind": "auto-merge-off",
                     "detail": "allow_auto_merge is false - `gh pr merge --auto` merges at once when "
                               "nothing is required, or fails when something is; CI is not the gate"})
    if not protected:
        row["findings"] = gate + [{"context": "-", "kind": "unprotected",
                                   "detail": f"{branch} requires no status check - an armed PR merges with no CI"}]
        return row
    prods = seen = statuses = None
    try:
        wfs = workflow_files(slug, branch)
        prods = workflow_producers(wfs, branch)
        gate += unrequired_gates(wfs, contexts, branch) + queue_drift(wfs, contexts)
    except Exception as e:                    # noqa: BLE001
        row["unqueried"].append(f"workflows: {type(e).__name__}: {e}"[:300])
    try:
        seen, statuses = recent_seen(slug, now)
        row["prs_examined"] = len(seen)
    except Exception as e:                    # noqa: BLE001
        row["unqueried"].append(f"recent PRs: {type(e).__name__}: {e}"[:300])
    merged: list[dict] = []
    try:
        merged = recent_merges(slug, contexts, now)
        row["merges_examined"] = len(merged)
    except Exception as e:                    # noqa: BLE001
        row["unqueried"].append(f"recent merges: {type(e).__name__}: {e}"[:300])
    row["findings"] = (gate + classify(contexts, prods, seen, branch, statuses)
                       + merged_skipped(contexts, merged))
    return row


def run(now: dt.datetime, slugs: list[str] | None) -> dict:
    """Every OWNER/NAME in `slugs`. None (the caller's registry was unreadable) or [] is
    could_not_run, never an audit of zero repos -- checked first: it needs no network."""
    if not slugs:
        return {"checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "state": "could_not_run",
                "error": "repo registry unreadable or empty", "repos": []}
    names = slugs
    # NOT `gh auth status`: with the network cut it prints "The token in keyring is invalid ... run:
    # gh auth refresh" (gh 2.105.0, measured 2026-11-25), so one blink read as a dead credential.
    # gh_net.whoami asks `gh api user`, rides a blink of about a minute, and names network vs auth.
    gh_net.reset()
    me, why_not = gh_net.whoami(lambda a: _gh_raw(a))
    if not me:
        return {"checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "state": "could_not_run",
                "error": why_not[:240], "repos": []}
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda r: audit_repo(r, now), names))
    state = ("incomplete" if any(r["unqueried"] for r in rows)
             else "findings" if any(r["findings"] for r in rows) else "clean")
    return {"checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "state": state, "repos": rows,
            "gh_retries": dict(gh_net.STATS)}  # retried / failed after a blink (ci_kit.ghplane.gh_net)


# ---- selftest -------------------------------------------------------------------------------

_X = "acme/x"  # the fixture repo

def _selftest_live_half() -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """audit_repo through a fake `gh`: the default branch is READ, never assumed `main`, and
    allow_auto_merge false is a finding while true is not. No network, no PyYAML."""
    global gh, _workflow
    f: list[str] = []
    real = gh

    def fake(meta: dict, prot: object, rules: object = (), updater: dict | None = None) -> tuple[list[str], object]:
        """`updater` = workflow path -> raw text or an Exception to raise; a path absent is a 404,
        which only gh(allow_404=True) answers as None (as the real gh does)."""
        calls: list[str] = []

        def g(path: str, *extra: str, allow_404: bool = False) -> object:
            calls.append(path)
            if path == f"repos/{_X}":
                return meta
            wf = next((w for w in (UPDATER_SELF, UPDATER) if f"/contents/{w}?" in path), None)
            got = prot if path.endswith("/protection") else (updater or {}).get(wf) if wf else ()
            if isinstance(got, Exception):
                raise got
            if wf and got is None and not allow_404:
                raise Unqueried(f"{path}: gh: Not Found (HTTP 404)")
            if wf and got is not None and "Accept: application/vnd.github.raw" not in extra:
                return {"type": "file", "content": "base64..."}   # the JSON envelope, not the text
            if got != ():
                return got
            if "/rules/branches/" in path:
                return list(rules)
            if "/pulls?" in path or "/contents/.github/workflows" in path:
                return []
            if "/environments?" in path:
                return {"environments": []}
            raise AssertionError(path)
        return calls, g

    now = dt.datetime(2026, 11, 3, tzinfo=dt.UTC)
    held_parse, _workflow = _workflow, json.loads   # fixtures are JSON text (JSON is YAML); no PyYAML
    try:
        calls, gh = fake({"default_branch": "master", "allow_auto_merge": False}, None)
        r = audit_repo(_X, now)
        kinds = sorted(x["kind"] for x in r["findings"])
        refs = [c for c in calls if "/branches/" in c or "ref=" in c]
        if r.get("branch") != "master" or not refs or any("master" not in c for c in refs) \
                or any("/main" in c or "ref=main" in c for c in calls):
            f.append(f"a master-default repo was not read on master: {calls}")
        if kinds != ["auto-merge-off", "unprotected"] or "master requires" not in r["findings"][-1]["detail"]:
            f.append(f"ledger's shape (master, unprotected, auto-merge off) was not both findings: {r}")
        good = {"enforce_admins": {"enabled": True}, "required_pull_request_reviews": {"x": 0},
                "required_status_checks": {"contexts": ["ci"]}}
        _, gh = fake({"default_branch": "main", "allow_auto_merge": True}, good)
        r = audit_repo(_X, now)
        if any(x["kind"] in ("auto-merge-off", "unprotected") for x in r["findings"]) or r["unqueried"]:
            f.append(f"a protected repo with auto-merge on got an auto-merge/unprotected finding: {r}")
        _, gh = fake({"default_branch": "main"}, good)
        if not audit_repo(_X, now)["unqueried"]:
            f.append("a repo answer with no allow_auto_merge was read as auto-merge on, not unqueried")
        # strict-no-updater, 2026-11-28 (lib-d#32), both directions (module doc).
        meta = {"default_branch": "main", "allow_auto_merge": True}
        sgood = {**good, "required_status_checks": {"strict": True, "contexts": ["ci"]}}
        srule = [{"type": "required_status_checks", "ruleset_id": 3, "parameters": {
            "strict_required_status_checks_policy": True, "required_status_checks": [{"context": "ci"}]}}]
        lax = [{**srule[0], "parameters": {**srule[0]["parameters"], "strict_required_status_checks_policy": False}}]
        caller = json.dumps({"on": {"push": {"branches": ["main"]}, "workflow_run": {}}, "jobs": {}})
        reusable = json.dumps({"on": {"workflow_call": {}}, "jobs": {}})

        def sk(prot: object, rules: object = (), updater: object = None) -> tuple[list[str], dict, list[str]]:
            global gh
            calls, gh = fake(meta, prot, rules, updater)
            r = audit_repo(_X, now)
            return [x["kind"] for x in r["findings"] if x["kind"] == "strict-no-updater"], r, calls
        k, r, _ = sk(sgood)
        if k != ["strict-no-updater"] or r["unqueried"]:
            f.append(f"classic strict + no pr-autoupdate.yml (lib-d#32) was not strict-no-updater: {r}")
        k, r, _ = sk(None, srule)
        if k != ["strict-no-updater"] or r["unqueried"]:
            f.append(f"ruleset strict_required_status_checks_policy + no updater was not strict-no-updater: {r}")
        k, r, calls = sk(sgood, srule, {UPDATER: caller})
        if k or r["unqueried"] or not any(UPDATER in c for c in calls):
            f.append(f"strict + pr-autoupdate.yml present was flagged, or the file was never read: {r}")
        # ci-kit (reviewer 2026-11-28): its pr-autoupdate.yml is the REUSABLE; only -self updates it.
        k, r, _ = sk(sgood, (), {UPDATER: reusable, UPDATER_SELF: caller})
        if k or r["unqueried"]:
            f.append(f"strict + pr-autoupdate-self.yml beside the reusable (ci-kit) was flagged: {r}")
        k, r, _ = sk(sgood, (), {UPDATER: reusable})
        if k != ["strict-no-updater"] or r["unqueried"]:
            f.append(f"strict + a workflow_call-only pr-autoupdate.yml (updates nothing) was clean: {r}")
        k, r, _ = sk(sgood, (), {UPDATER: "[]"})
        if k != ["strict-no-updater"] or r["unqueried"]:
            f.append(f"strict + a pr-autoupdate.yml that is not a workflow mapping was read as an updater: {r}")
        k, r, _ = sk({**sgood, "required_status_checks": {"strict": True, "contexts": []}})
        if sorted(x["kind"] for x in r["findings"]) != ["strict-no-updater", "unprotected"]:
            f.append(f"strict with no required context lost strict-no-updater to the `unprotected` return: {r}")
        k, r, calls = sk(good, lax)
        if k or r["unqueried"] or any(UPDATER in c for c in calls):
            f.append(f"non-strict (classic and ruleset) + no updater was flagged, or read the updater: {r}")
        k, r, _ = sk(Unqueried("protection: HTTP 403"))
        if k or r["findings"] or not r["unqueried"]:
            f.append(f"an UNREADABLE protection was not blind (unqueried, no findings): {r}")
        k, r, _ = sk(sgood, (), {UPDATER_SELF: Unqueried("contents: HTTP 502")})
        if k or not any(u.startswith("updater:") for u in r["unqueried"]):
            f.append(f"strict + an UNREADABLE updater read was clean or a finding, not unqueried: {r}")
        try:
            updater_findings(sgood, [], None)
            f.append("updater_findings on a strict branch with the updater unread returned, not Unqueried")
        except Unqueried:
            pass
    finally:
        gh, _workflow = real, held_parse
    return f


def _selftest_recent_seen() -> list[str]:
    """recent_seen splits STATUSES from check runs (classify's orphan exemption reads only the
    first) and still puts both in each head's `seen`, through a fake `gh`."""
    global gh
    real = gh
    now = dt.datetime(2026, 11, 14, 18, tzinfo=dt.UTC)

    def g(path: str, *extra: str, allow_404: bool = False) -> object:
        if "/pulls?" in path:
            return [{"created_at": "2026-11-14T15:00:00Z", "head": {"sha": "a"}},
                    {"created_at": "2026-01-01T00:00:00Z", "head": {"sha": "old"}}]
        if path.endswith("/commits/a/check-runs?per_page=100"):
            return {"check_runs": [{"name": "unit tests"}]}
        if path.endswith("/commits/a/status?per_page=100"):
            return {"statuses": [{"context": "queue/position"}]}
        raise AssertionError(path)
    try:
        gh = g
        got = recent_seen("o/r", now)
    finally:
        gh = real
    if got != ([{"unit tests", "queue/position"}], {"queue/position"}):
        return [f"recent_seen did not split statuses from check runs (or read a head past the window): {got}"]
    return []


def _selftest_merge_pages() -> list[str]:
    """recent_merges reads every page inside the window, and a window deeper than MERGED_PAGES is
    unqueried, never a short read (review 2026-11-06: app had 39 merges in 72h, one 30-PR
    page held 27 of them, and the run would have read clean)."""
    global gh
    f: list[str] = []
    real = gh
    now = dt.datetime(2026, 11, 6, 12, tzinfo=dt.UTC)
    inside, outside = "2026-11-05T12:00:00Z", "2026-11-01T00:00:00Z"

    def pr(n: int, when: str) -> dict:
        return {"number": n, "merged_at": when, "updated_at": when, "merge_commit_sha": "m",
                "head": {"sha": f"h{n}"}}

    def fake(pages: int) -> object:
        def g(path: str, *extra: str, allow_404: bool = False) -> object:
            if "/check-runs" in path:
                return {"check_runs": []}
            page = int(re.search(r"page=(\d+)", path.split("per_page")[1]).group(1))
            if page < pages:
                return [pr(page * 100 + i, inside) for i in range(MERGED_PRS)]
            return [pr(page * 100, inside), pr(page * 100 + 1, outside)]
        return g
    try:
        gh = fake(2)
        got = recent_merges("o/r", {}, now)
        if len(got) != MERGED_PRS + 1:
            f.append(f"a 72h window spanning two pages read {len(got)} merges, not {MERGED_PRS + 1}")
        gh = fake(MERGED_PAGES + 5)
        try:
            recent_merges("o/r", {}, now)
            f.append("a window deeper than MERGED_PAGES was a short read, not unqueried")
        except Unqueried:
            pass
    finally:
        gh = real
    return f


def _selftest_blink() -> list[str]:
    """The probe and the reads over a network that blinks (2026-11-25, ci_kit.ghplane.gh_net): a blink
    is ridden, a dead network is could_not_run called NETWORK, a 401 is called AUTH and asked once."""
    global _gh_raw
    f: list[str] = []
    tls = 'Get "https://api.github.com/user": net/http: TLS handshake timeout'
    now = dt.datetime(2026, 11, 25, tzinfo=dt.UTC)
    held_raw, held_sleep, naps = _gh_raw, gh_net.SLEEP, []
    gh_net.SLEEP = naps.append
    try:
        for label, err, want, n_calls in (("a dead network", tls, "network: ", len(gh_net.PROBE_WAITS) + 1),
                                          ("a 401", "gh: Bad credentials (HTTP 401)", "auth: ", 1)):
            calls: list = []
            _gh_raw = lambda a, err=err, calls=calls: (calls.append(a), (1, "", err))[1]  # noqa: E731
            r = run(now, [_X])
            if r.get("state") != "could_not_run" or not r.get("error", "").startswith(want) or len(calls) != n_calls:
                f.append(f"{label} on the probe was not could_not_run '{want}' in {n_calls} call(s): {r} {len(calls)}")
        gh_net.reset()
        naps[:] = []
        answers = iter([(1, "", tls), (0, '{"ok": 1}', "")])
        _gh_raw = lambda a: next(answers)  # noqa: E731
        if gh("repos/o/r") != {"ok": 1} or naps != [gh_net.READ_WAITS[0]]:
            f.append(f"a read that blinked once was not retried to its answer: {naps}")
        gh_net.reset()
        calls = []
        _gh_raw = lambda a: (calls.append(a), (1, "", "gh: Not Found (HTTP 404)"))[1]  # noqa: E731
        if gh("repos/o/r", allow_404=True) is not None or len(calls) != 1:
            f.append("a 404 (an answer, not a blink) was retried or not allowed")
        gh_net.reset()
        _gh_raw = lambda a: (1, "", tls)  # noqa: E731
        try:
            gh("repos/o/r")
            f.append("a read that failed every attempt did not raise Unqueried")
        except Unqueried as e:
            if "TLS handshake timeout on 2 attempt(s)" not in str(e):
                f.append(f"an exhausted read lost gh's words or its attempt count: {e}")
    finally:
        _gh_raw, gh_net.SLEEP = held_raw, held_sleep
        gh_net.reset()
    return f


def _selftest_unrequired() -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """unrequired-gate and queue-drift, each proven to fire AND to stay quiet (module doc)."""
    f: list[str] = []
    ck = "mjdevaccount/ci-kit/.github/workflows/{}@v1"
    # runner-host#733's shape: consumer-words runs on every PR, protection never names it.
    ci = {"on": {"pull_request": None}, "jobs": {
        "scripts": {"runs-on": "x"},
        "doc-refs": {"uses": ck.format("doc-refs.yml")},
        "consumer-words": {"uses": ck.format("consumer-words.yml")},
        "update": {"uses": ck.format("pr-autoupdate.yml")}}}
    req = {"scripts": ACTIONS_APP_ID, "doc-refs / lint": ACTIONS_APP_ID}
    got = unrequired_gates({"ci.yml": ci}, req)
    if [x["detail"].split("`")[1] for x in got] != ["consumer-words"]:
        f.append(f"runner-host#733's unrequired consumer-words was not the one finding: {got}")
    if unrequired_gates({"ci.yml": ci}, {**req, "consumer-words / lint": ACTIONS_APP_ID}):
        f.append("a REQUIRED gate was flagged unrequired")
    # An alls-green aggregator covers what it needs, transitively; a gate outside it does not.
    agg = {"on": ["pull_request"], "jobs": {
        "doc-refs": {"uses": ck.format("doc-refs.yml")},
        "mid": {"needs": "doc-refs"},
        "gitleaks": {"uses": ck.format("gitleaks.yml")},
        "gate": {"if": "always()", "needs": ["mid"]}}}
    got = unrequired_gates({"ci.yml": agg}, {"gate": ACTIONS_APP_ID})
    if [x["detail"].split("`")[1] for x in got] != ["gitleaks"]:
        f.append(f"a gate needed (transitively) by the required aggregator, or one outside it, was misjudged: {got}")
    if unrequired_gates({"n.yml": {"on": {"schedule": [{"cron": "0 7 * * *"}]},
                                   "jobs": {"g": {"uses": ck.format("gitleaks.yml")}}}}, {"x": None}):
        f.append("a gate that never runs on a PR was flagged")
    if unrequired_gates({"ci.yml": {"on": ["pull_request"], "jobs": {
            "${{ inputs.n }}": {"uses": ck.format("gitleaks.yml")}}}}, {"x": None}):
        f.append("an all-expression job name (could be any context) was flagged")
    # The context is the job's NAME, not its key (review of #639: a key-only matcher stayed green).
    named = {"on": ["pull_request"], "jobs": {"dr": {"name": "doc-refs", "uses": ck.format("doc-refs.yml")}}}
    if unrequired_gates({"ci.yml": named}, {"doc-refs / lint": ACTIONS_APP_ID}):
        f.append("a gate required under its `name:` (key `dr`) was flagged")
    if not unrequired_gates({"ci.yml": named}, {"dr / lint": ACTIONS_APP_ID}):
        f.append("a gate whose KEY (not name) matches a context read as required")
    pf = {"on": {"pull_request": {"paths": ["docs/**"]}}, "jobs": {"g": {"uses": ck.format("gitleaks.yml")}}}
    got = unrequired_gates({"docs.yml": pf}, {"x": None})
    if len(got) != 1 or "PATH-FILTERED" not in got[0]["detail"]:
        f.append(f"a path-filtered unrequired gate was not flagged with its real fix: {got}")
    # queue-drift: svc-b's mirror listed one of four.
    upd = lambda rc: {"pr-autoupdate.yml": {"on": ["schedule"], "jobs": {  # noqa: E731
        "update": {"uses": ck.format("pr-autoupdate.yml"), "with": {"required-checks": rc}}}}}
    four = {"build-test": None, "dup-code / lint": None, "doc-refs / lint": None, "queue/position": -1}
    got = queue_drift(upd("build-test"), four)
    if len(got) != 1 or "dup-code / lint" not in got[0]["detail"] or "queue/position" in got[0]["detail"]:
        f.append(f"a drifted queue mirror was not named (or queue/position was demanded): {got}")
    if queue_drift(upd("build-test, dup-code / lint,doc-refs / lint"), four):
        f.append("a queue mirror equal to protection (queue/position exempt, spaces trimmed) was flagged")
    # ci-kit v1.79.1 (ci-kit#211): a comma inside ( ) is part of the name. lib-c's matrix
    # contexts were reported UNLISTABLE for a list ci-kit @v1 reads exactly (2026-11-30).
    mx = {"pytest (ubuntu-latest, 3.12)": None, "pytest (windows-latest, 3.13)": None, "lint": None}
    listed = "lint,pytest (ubuntu-latest, 3.12), pytest (windows-latest, 3.13)"
    if got := queue_drift(upd(listed), mx):
        f.append(f"matrix contexts listed for ci-kit @v1 (paren-aware split) were read as drift: {got}")
    got = queue_drift(upd("lint,pytest (ubuntu-latest, 3.12)"), mx)
    if len(got) != 1 or "pytest (windows-latest, 3.13)" not in got[0]["detail"] or "UNLISTABLE" in got[0]["detail"]:
        f.append(f"a missing matrix context at @v1 was not named, or called unlistable: {got}")
    old = {"pr-autoupdate.yml": {"on": ["schedule"], "jobs": {"update": {
        "uses": ck.format("pr-autoupdate.yml").replace("@v1", "@v1.79.0"), "with": {"required-checks": listed}}}}}
    got = queue_drift(old, mx)
    if len(got) != 1 or "UNLISTABLE" not in got[0]["detail"]:
        f.append(f"a caller pinned below v1.79.1 (splits every comma) read matrix contexts as listed: {got}")
    old["pr-autoupdate.yml"]["jobs"]["update"]["uses"] = ck.format("pr-autoupdate.yml").replace("@v1", "@v1.79.1")
    if got := queue_drift(old, mx):
        f.append(f"a caller pinned AT v1.79.1 (paren-aware) was read as drift: {got}")
    for fname, reusable in (("pr-autoupdate-self.yml", "./.github/workflows/pr-autoupdate.yml"),
                            ("merge-train.yml", ck.format("merge-train.yml"))):
        other = {fname: {"on": ["push"], "jobs": {"t": {"uses": reusable, "with": {"required-checks": "build-test"}}}}}
        if len(queue_drift(other, four)) != 1:
            f.append(f"a drifted copy in {fname} (calling {reusable}) was not compared")
    if queue_drift({"x.yml": {"jobs": {"u": {"uses": ck.format("doc-refs.yml"),
                                              "with": {"required-checks": "nope"}}}}}, four):
        f.append("a non-queue reusable's `required-checks` input was read as a queue mirror")
    if queue_drift(upd(""), four) or queue_drift({}, four):
        f.append("'' (every check) or no updater was flagged as drift")
    # `required-checks: auto` (ci-kit v1.113.0): no copy, never drift -- on @v1, any case, on both reusables
    for rc in ("auto", " AUTO "):
        if got := queue_drift(upd(rc), four):
            f.append(f"an `auto` caller at @v1 was read as drift: {got}")
    train_auto = {"merge-train.yml": {"on": ["push"], "jobs": {"t": {"uses": ck.format("merge-train.yml"),
                                                                       "with": {"required-checks": "auto"}}}}}
    if got := queue_drift(train_auto, four):
        f.append(f"an `auto` merge-train caller was read as drift: {got}")
    auto_old = {"pr-autoupdate.yml": {"on": ["schedule"], "jobs": {"update": {
        "uses": ck.format("pr-autoupdate.yml").replace("@v1", "@v1.112.0"), "with": {"required-checks": "auto"}}}}}
    got = queue_drift(auto_old, four)
    if len(got) != 1 or "named auto" not in got[0]["detail"]:
        f.append(f"`auto` pinned below v1.113.0 (a check NAMED auto there) was not flagged with its fix: {got}")
    auto_old["pr-autoupdate.yml"]["jobs"]["update"]["uses"] = ck.format("pr-autoupdate.yml").replace("@v1", "@v1.113.0")
    if got := queue_drift(auto_old, four):
        f.append(f"`auto` pinned AT v1.113.0 was read as drift: {got}")
    if not queue_drift(upd("auto,build-test"), four):
        f.append("a list merely CONTAINING auto was read as auto mode (it is a copy, and drifted)")
    return f


def selftest() -> int:  # noqa: PLR0915 -- a selftest: one fixture sequence
    f: list[str] = []
    ci = {"on": {"pull_request": None, "push": {"branches": ["main"]}},
          "jobs": {"lint": {"name": "lint + doc checks"}, "unit": {"name": "unit tests"},
                   "py": {"strategy": {"matrix": {"v": ["3.12"]}}},
                   "gitleaks": {"name": "gitleaks (secret scan)", "uses": "o/shared-ci/.github/workflows/g.yml@main"},
                   "dyn": {"name": "build ${{ matrix.os }}"}}}
    img = {True: {"pull_request": {"paths": ["Dockerfile"]}}, "jobs": {"image-pr-build": {}}}
    nightly = {"on": {"schedule": [{"cron": "0 7 * * *"}]}, "jobs": {"full": {"name": "full suite"}}}
    prods = producers("ci.yml", ci) + producers("image.yml", img) + producers("nightly.yml", nightly)
    req = {"lint + doc checks": ACTIONS_APP_ID, "unit tests": ACTIONS_APP_ID, "py (3.12)": None,
           "gitleaks (secret scan) / scan": ACTIONS_APP_ID, "build ubuntu": ACTIONS_APP_ID}
    if classify(req, prods, None):
        f.append(f"produced contexts flagged: {classify(req, prods, None)}")
    def kinds(ctx, app=ACTIONS_APP_ID, seen=None):
        return [x["kind"] for x in classify({ctx: app}, prods, seen)]
    if kinds("unit test") != ["orphan"]:
        f.append("a RENAMED job (required 'unit test', CI posts 'unit tests') was not an orphan")
    if kinds("image-pr-build") != ["path-filtered"]:
        f.append("a required job behind a pull_request paths filter was not flagged - it pins PRs")
    if kinds("full suite") != ["not-on-pr"]:
        f.append("a required job that only runs on schedule was not flagged")
    if kinds("deployed by vercel", app=999):
        f.append("a non-Actions app's context was judged against workflow files it has none in")
    # The skip-path shape that must stay CLEAN: an unfiltered workflow whose job skips itself.
    skip = {"on": ["pull_request"], "jobs": {"image-pr-build": {"if": "needs.c.outputs.x"}}}
    if classify({"image-pr-build": ACTIONS_APP_ID}, prods + producers("skip.yml", skip), None):
        f.append("a required job with an unfiltered sibling producer was flagged path-filtered")
    seen3 = [{"unit tests"}, {"unit tests"}, {"unit tests"}]
    if kinds("unit tests", seen=seen3):
        f.append("a context present on recent PR heads was flagged")
    if kinds("lint + doc checks", seen=seen3) != ["silent"]:
        f.append("a context absent from every recent PR head was not silent")
    if kinds("lint + doc checks", seen=seen3[:2]):
        f.append("two PRs were treated as enough evidence of silence")
    if classify({"x": None}, None, None):
        f.append("unread workflows produced a static verdict")
    if pr_trigger({"pull_request": {"paths": ["a"]}, "pull_request_target": None}) != (True, False):
        f.append("one unfiltered PR event did not make the trigger unfiltered")
    # Review findings, 2026-10-11: each was a clean verdict on a shape that pins PRs, or the reverse.
    if pr_trigger({"pull_request": {"branches": ["develop"]}}) != (False, False):
        f.append("a PR trigger whose branches filter excludes main was read as on-PR")
    if pr_trigger({"pull_request": {"branches-ignore": ["ma*"]}}) != (False, False):
        f.append("a PR trigger whose branches-ignore covers main was read as on-PR")
    if pr_trigger({"pull_request": {"branches": ["main", "release/*"]}}) != (True, False):
        f.append("a PR trigger that includes main was read as off-PR")
    mx = producers("m.yml", {"on": "pull_request", "jobs": {"g": {
        "name": "gitleaks", "uses": "o/r/.github/workflows/g.yml@main",
        "strategy": {"matrix": {"v": [1]}}}}})
    if classify({"gitleaks (1) / scan": ACTIONS_APP_ID}, mx, None):
        f.append("a matrix reusable-workflow context (`name (vals) / job`) was a false orphan")
    wild = producers("w.yml", {"on": "pull_request", "jobs": {"t": {"name": "${{ matrix.n }}"}}})
    if any(p.pattern != WILDCARD for p in wild) or classify({"unit test": ACTIONS_APP_ID}, wild, None):
        f.append("an all-expression job name either matched as a real pattern or produced a verdict")
    if classify({"unit test": ACTIONS_APP_ID}, wild, seen3) != [
            {"context": "unit test", "kind": "silent", "detail": "reported on none of the last 3 PR heads"}]:
        f.append("with only a wildcard producer, the dynamic witness did not still judge")
    # 2026-11-14, both directions: a context POSTED AS A STATUS (app `queue/position`, a
    # step of ci-kit pr-autoupdate.yml, app -1) is no job's name; static must not call it orphan.
    # Inputs as recent_seen builds them: every status context is also in its head's `seen` set.
    qp, qps = [{"unit tests", "queue/position"}] * 3, {"queue/position"}
    def kq(ctx, app=None, extra=(), seen=qp, statuses=qps):
        return [x["kind"] for x in classify({ctx: app}, prods + list(extra), seen, statuses=statuses)]
    if kq("queue/position"):
        f.append("an any-app context posted as a commit status was judged orphan by job names")
    if kq("queue/position", seen=[{"unit tests"}] * 3, statuses=set()) != ["orphan", "silent"]:
        f.append("a required context seen NOWHERE (no job, no status, no check run) was not orphan + silent")
    if kq("queue/position", seen=None, statuses=None) != ["orphan"]:
        f.append("with PR heads unread, a context no job names was cleared instead of judged orphan")
    if kq("unit test", app=ACTIONS_APP_ID, seen=[s | {"unit tests"} for s in qp]) != ["orphan", "silent"]:
        f.append("a status seen for ANOTHER context cleared a renamed job's orphan")
    # Review 2026-11-14: a PAT status never satisfies an Actions-app requirement, and dynamic reads
    # names, not posters -- static's orphan is the only alarm for that stall.
    if kq("queue/position", app=ACTIONS_APP_ID) != ["orphan"]:
        f.append("an ACTIONS-app context seen only as a status (a PAT post cannot satisfy it) was cleared")
    # ...and a status only answers `orphan`: a job carrying the same name is still judged.
    pf = producers("pf.yml", {"on": {"pull_request": {"paths": ["x"]}}, "jobs": {"q": {"name": "queue/position"}}})
    if kq("queue/position", extra=pf) != ["path-filtered"]:
        f.append("a status beside a path-filtered job of the same name cleared its path-filtered verdict")
    sof = producers("s.yml", {"on": "pull_request", "jobs": {"q": {"name": "queue/position", "needs": "d"}}})
    if kq("queue/position", extra=sof) != ["skip-on-failure"]:
        f.append("a status beside a skip-on-failure job of the same name cleared its skip-on-failure verdict")
    if producers("bad.yml", {"on": "pull_request", "jobs": ["x"]}):
        f.append("a `jobs:` list produced producers instead of none")
    if pr_trigger("push") != (False, False) or pr_trigger(["push", "pull_request"]) != (True, False):
        f.append("string/list `on:` forms misread")
    # The push block and the secret fence, 2026-10-26: both directions, each kind alone.
    good = {"enforce_admins": {"enabled": True}}
    pr_rules = [{"type": "pull_request", "ruleset_id": 7}, {"type": "deletion", "ruleset_id": 7}]
    nobyp = {7: []}
    custom = {"custom_branch_policies": True, "protected_branches": False}
    fenced = Env("admin", custom, [("main", "branch")], 1)
    def gk(*a):
        return [x["kind"] for x in gate_findings(*a)]
    if gate_findings(good, pr_rules, [fenced], nobyp):
        f.append("a fully gated main (admins enforced, PR rule, fenced env) was flagged")
    if gk({"enforce_admins": {"enabled": False}}, pr_rules, [], nobyp) != ["admin-bypass"]:
        f.append("enforce_admins off was not admin-bypass")
    if gk(good, [{"type": "deletion", "ruleset_id": 7}], [], nobyp) != ["direct-push"]:
        f.append("a ruleset with no pull_request rule was not direct-push")
    if gate_findings({**good, "required_pull_request_reviews": {"required_approving_review_count": 0}}, [], [], {}):
        f.append("a classic PR requirement was not accepted as the push block")
    # Review findings, 2026-10-26: each a clean verdict on an open main or a readable secret.
    if gk(good, pr_rules, [], {7: [{"actor_type": "RepositoryRole", "bypass_mode": "always"}]}) != ["direct-push"]:
        f.append("a PR rule whose ruleset has bypass actors was accepted as the push block")
    if gk(good, pr_rules, [], {}) != ["direct-push"]:
        f.append("a PR rule whose ruleset was never read was accepted as the push block")
    if gk(None, [{"type": "required_status_checks", "ruleset_id": 9}], [], {}) != ["direct-push"]:
        f.append("a ruleset-only main (no classic protection) with no PR rule was clean")
    if gk(good, pr_rules, [Env("admin", None, [], 1)], nobyp) != ["env-any-branch"]:
        f.append("an environment with secrets and no branch policy (shared-ci admin, 2026-10-26) was clean")
    for bad in (Env("x", custom, [("*", "branch")], 1), Env("x", custom, [("v*", "tag")], 1),
                Env("x", custom, [], 1), Env("x", {"protected_branches": True, "custom_branch_policies": False}, [], 1)):
        if gk(good, pr_rules, [bad], nobyp) != ["env-any-branch"]:
            f.append(f"an environment not fenced to exactly main was clean: {bad}")
    if gate_findings(good, pr_rules, [Env("preview", None, [], 0)], nobyp):
        f.append("an environment with no secrets was flagged - it fences nothing")
    if gate_findings(None, [], [], {}):
        f.append("an unprotected main got gate findings - `unprotected` already says it")
    # SKIP-GREEN, 2026-11-06 (infra#806), both directions of each kind.
    sk = {"on": "pull_request", "jobs": {
        "detect": {}, "validate": {"needs": "detect", "if": "needs.detect.outputs.code == 'true'"},
        "plain": {"needs": ["detect"]},
        "gate": {"needs": ["detect", "validate"], "if": "${{ always() }}"},
        "soft": {"needs": "detect", "if": "${{ !cancelled() && needs.detect.outputs.x != 'true' }}"},
        "bolted": {"needs": "detect", "if": "${{ always() && needs.detect.outputs.code == 'true' }}"}}}
    skp = producers("ci.yml", sk)
    # Review 2026-11-06: each of these SKIPS when a need fails, though it names failure()/cancelled().
    for cond in ("${{ !failure() && !cancelled() }}", "success() && !cancelled()", "!failure()",
                 "cancelled()", "${{ ! failure() }}", True,
                 "always() && needs.detect.outputs.code == 'true'", "!cancelled() && needs.d.outputs.x",
                 "always() && needs.detect.result == 'success'"):
        if not skips_on_failure({"needs": "d", "if": cond}):
            f.append(f"`if: {cond}` skips on a failed need and was read as running past it")
    for cond in ("always()", "${{ !cancelled() && needs.d.outputs.x != 'true' }}", "failure()",
                 "${{ !cancelled() && needs.reuse.outputs.quick != 'true' }}",  # app ci.yml
                 "${{ always() }}", "! cancelled()"):
        if skips_on_failure({"needs": "d", "if": cond}):
            f.append(f"`if: {cond}` runs past a failed need and was flagged")
    for ctx in ("validate", "plain", "bolted"):
        if [x["kind"] for x in classify({ctx: ACTIONS_APP_ID}, skp, None)] != ["skip-on-failure"]:
            f.append(f"a required `needs: detect` job ({ctx}) that skips on a dead detect was not flagged")
    for ctx in ("gate", "soft", "detect"):
        if classify({ctx: ACTIONS_APP_ID}, skp, None):
            f.append(f"a job that runs past a failed need, or has none ({ctx}), was flagged skip-on-failure")
    if classify({"validate": ACTIONS_APP_ID}, skp + producers("b.yml", {"on": "pull_request",
                                                               "jobs": {"validate": {}}}), None):
        f.append("a context with one producer that never skips was flagged skip-on-failure")
    req = {"validate": ACTIONS_APP_ID, "detect": ACTIONS_APP_ID}
    pr806 = {"number": 806, "merge_sha": "d219b6a0", "merge": None,
             "head": {"detect": {"failure"}, "validate": {"skipped"}, "gitleaks": {"success"}}}
    got = merged_skipped(req, [pr806])
    if [(x["context"], x["kind"]) for x in got] != [("validate", "merged-skipped")] or "#806" not in got[0]["detail"]:
        f.append(f"#806 (detect failed, required validate skipped, merged) was not merged-skipped: {got}")
    if merged_skipped(req, [{**pr806, "merge": {"validate": {"success"}}}]):
        f.append("a merged-skipped check since re-validated green on the merge commit was still flagged")
    if not merged_skipped(req, [{**pr806, "merge": {"validate": {"skipped"}}}]):
        f.append("a merge commit where the check skipped AGAIN was read as re-validated")
    if merged_skipped(req, [{**pr806, "head": {"detect": {"success"}, "validate": {"skipped"}}}]):
        f.append("a paths skip (validate skipped, nothing failed) was flagged merged-skipped")
    if merged_skipped(req, [{**pr806, "head": {"detect": {"failure", "success"}, "validate": {"skipped"}}}]):
        f.append("a detect that failed then passed on re-run was still read as failed")
    if merged_skipped({"other": None}, [pr806]):
        f.append("a skipped check that is not required was flagged")
    # Suite-scoped: only a red check of the skipped context's own run is a cause (td#3163, 11-23).
    same = {"detect": {1}, "validate": {1}, "gitleaks": {1}}
    if not merged_skipped(req, [{**pr806, "suites": same}]):
        f.append("#806 with suites read (detect red in validate's own run) was not merged-skipped")
    pr3163 = {"number": 3163, "merge_sha": "795760d0", "merge": None,
              "head": {"code changed?": {"success"}, "image-pr-build": {"skipped"},
                       "update / update armed PRs": {"cancelled"}},
              "suites": {"code changed?": {7}, "image-pr-build": {7}, "update / update armed PRs": {9}}}
    if merged_skipped({"image-pr-build": ACTIONS_APP_ID}, [pr3163]):
        f.append("#3163 (paths skip; only an UNRELATED workflow's run was cancelled) was flagged")
    if not merged_skipped({"image-pr-build": ACTIONS_APP_ID},
                          [{**pr3163, "suites": {**pr3163["suites"], "update / update armed PRs": {7}}}]):
        f.append("a red check in the skipped context's OWN run was not merged-skipped")
    if not merged_skipped({"image-pr-build": ACTIONS_APP_ID},
                          [{**pr3163, "suites": {"code changed?": {7}, "image-pr-build": {7}}}]):
        f.append("a red check with NO suite read was cleared - unread must fail closed")
    # An unreadable or empty registry is could_not_run (exit 2), never an audit of zero repos.
    for slugs in (None, []):
        r = run(dt.datetime(2026, 10, 24, tzinfo=dt.UTC), slugs)
        if r.get("state") != "could_not_run" or "registry" not in r.get("error", ""):
            f.append(f"a registry of {slugs!r} was not could_not_run: {r}")
    f += _selftest_blink()
    # 2026-11-03, "every registry repo by construction" (module doc), through main(): a registry
    # line is audited, a missing registry is exit 2 and no status file claims clean.
    import contextlib
    import io
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        reg, st = pathlib.Path(td, "r.txt"), pathlib.Path(td, "s.json")
        reg.write_text("x\n", encoding="utf-8")
        seen: list = []
        held = globals()["run"]
        globals()["run"] = lambda now, slugs: (seen.append(slugs), {"checked_at": "t", "state": "clean", "repos": []})[1]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = main(["--repos-file", str(reg), "--owner", "acme", "--status-file", str(st)])
                rc_none = main(["--status-file", str(st) + ".2"])
        finally:
            globals()["run"] = held
        if rc != 0 or seen != [[_X]] or json.loads(st.read_text(encoding="utf-8"))["state"] != "clean":
            f.append(f"main did not audit exactly the registry's repos and write the status: rc {rc} {seen}")
        if rc_none != 2 or json.loads(pathlib.Path(str(st) + ".2").read_text(encoding="utf-8"))["state"] != "could_not_run":
            f.append(f"main with no --repos-file was not exit 2 + could_not_run: rc {rc_none}")
    for x in _selftest_unrequired():
        f.append(x)
    for x in _selftest_recent_seen():
        f.append(x)
    for x in _selftest_merge_pages():
        f.append(x)
    for x in _selftest_live_half():
        f.append(x)
    for x in f:
        print(f"FAIL: {x}", file=sys.stderr)
    print(f"required_checks selftest: {'OK' if not f else f'{len(f)} FAILED'}")
    return 1 if f else 0


def _opt(argv: list[str], flag: str) -> str | None:
    """`--flag VALUE` -> VALUE (a flag with no value is a RegistryError: bad arguments)."""
    if flag not in argv:
        return None
    i = argv.index(flag)
    if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
        raise registry.RegistryError(f"{flag} needs a value")
    return argv[i + 1]


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    now = dt.datetime.now(dt.UTC)
    status = None
    try:
        status = _opt(argv, "--status-file")
        path = _opt(argv, "--repos-file")
        if path is None:
            raise registry.RegistryError("no repo registry: pass --repos-file FILE (ci_kit.ghplane.registry)")
        result = run(now, registry.read(path, _opt(argv, "--owner")))
    except registry.RegistryError as e:
        result = {"checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "state": "could_not_run",
                  "error": f"repo registry: {e}"[:200], "repos": []}
    except Exception as e:                    # noqa: BLE001 -- a crashed detector must not exit 0/1
        result = {"checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "state": "could_not_run",
                  "error": f"{type(e).__name__}: {e}"[:200], "repos": []}
    if status:
        pathlib.Path(status).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(status).write_text(json.dumps(result, indent=1), encoding="utf-8")
    if "--json" in argv:
        print(json.dumps(result, indent=1))
    else:
        for r in result["repos"]:
            for x in r["findings"]:
                print(f"{r['repo']}: {x['kind']} {x['context']!r} - {x['detail']}")
            for u in r["unqueried"]:
                print(f"{r['repo']}: UNQUERIED {u}")
        print(f"required-checks: {result['state']} ({len(result['repos'])} repos)"
              + (f" - {result.get('error')}" if result.get("error") else ""))
    return {"clean": 0, "findings": 1}.get(result["state"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
