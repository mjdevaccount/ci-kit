#!/usr/bin/env python3
"""WHO LANDS a repo's PRs, and the ONE switch that moves it: ci-kit's serial queue or Mergify.

THE SWITCH.
Repo variable MERGE_QUEUE=mergify means Mergify owns landing there (.mergify.yml on the default
branch). Every actor on the caller's side reads that one variable:

  - the repo's workflows: pr-autoupdate (the serial queue, queue/position, Renovate arming, the
    scheduler), merge-train and CI admission (`queue admit`) skip on it;
  - a PR-creation hook (at `gh pr create`) and an hourly reconciler never arm GitHub
    auto-merge there, never update a branch, never kick an updater (and the reconciler
    DISARMS a stray arm: GitHub merging outside the queue resets every batch in flight);
  - Mergify itself, which never reads the variable: .mergify.yml queues only a head whose
    `merge queue owner` check (OWNER_CONTEXT) is green, and ci.yml runs that job only while
    MERGE_QUEUE=mergify. Heads already open when the switch moves get it as a commit status here.

Branch protection has to move WITH the variable, so nothing here is a hand `gh variable set`:

  cutover   IN THIS ORDER, so a step that fails leaves the repo guarded: a RULESET `RULESET`
            requiring the same checks UP TO DATE, with the Mergify app as its only, Exempt, bypass
            actor (Mergify tests a batch as a draft, so GitHub's strict check of the PR itself would
            refuse every batch; anything else that merges must still be up to date); every armed
            PR DISARMED (auto-merge would race the queue); MERGE_QUEUE=mergify; classic protection
            strict OFF and `queue/position` out (nothing posts it once pr-autoupdate stands down);
            OWNER_CONTEXT stamped green on every open head. Refused while a ci-kit train is open,
            and unless Mergify is SEEN serving the repo (`served`: its check-run on a PR opened since
            .mergify.yml landed; exit 2 when that cannot be read, never "served").
  rollback  the reverse, restoring the classic protection recorded BEFORE the first cutover since
            the last applied rollback (a re-run cutover or a half-applied one never becomes the
            baseline): classic strict + old contexts back first -- `queue/position` required again
            means Mergify can land nothing out of ci-kit's turn -- then the variable deleted, the
            ruleset deleted, and OWNER_CONTEXT set PENDING on open heads so Mergify stops queueing
            them. The caller's reconciler re-arms the open PRs on its next pass.

  python -m ci_kit.ghplane.merge_queue status   --repo OWNER/NAME
  python -m ci_kit.ghplane.merge_queue cutover  --repo OWNER/NAME [--apply]
  python -m ci_kit.ghplane.merge_queue rollback --repo OWNER/NAME [--apply]
  python -m ci_kit.ghplane.merge_queue --selftest

Without --apply it prints the plan and changes nothing. Every --apply run is one row in RECORD
(append-only, failed runs included; env MERGE_QUEUE_RECORD moves it): what rollback restores is
what was there, never a guess.
Exit 0 done, 1 refused (preflight), 2 could not finish (re-run: every step is idempotent).

THE WATCH (`unserved`, called by the reconciler): in a MERGE_QUEUE=mergify repo, a ready PR that
Mergify should land (a person's, or Renovate's with Automerge Enabled; not opted out, not
DIRTY, into the default branch, not a train), every REQUIRED check passing at its head for longer
than UNSERVED_MIN (timed from the last required check to finish), is a PAGED finding
`mergify-unserved`. Uninstalled app, invalid config, a paused or stuck queue all look the
same from outside -- a green PR that does not land -- so one outcome check covers them.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile

from ci_kit.ghplane import mergify_shape  # the tree half of the switch, checked before a cutover

VAR = "MERGE_QUEUE"
MERGIFY = "mergify"
MERGIFY_APP_ID = 10562  # gh api apps/mergify (2026-11-30)
QUEUE_CONTEXT = "queue/position"
OWNER_CONTEXT = "merge queue owner"  # the ci.yml job `owner` + .mergify.yml queue_conditions
TRAIN_PREFIX = "train/"
RULESET = "main: up to date, Mergify exempt"
RECORD = pathlib.Path(os.environ.get("MERGE_QUEUE_RECORD") or pathlib.Path.home() / ".claude" / "merge-queue-switch.jsonl")
#: THE MAP a PR-creation hook reads (env PR_AUTOLAND_QUEUES, both sides) so it never arms a
#: Mergify repo without a network call: {"at": ..., "repos": {"owner/repo": "mergify"}}. Written by
#: switch() on every applied cutover/rollback, and from GitHub by the reconciler's acting run hourly.
OWNERS_MAP = pathlib.Path(os.environ.get("PR_AUTOLAND_QUEUES", pathlib.Path.home() / ".claude" / "merge-queue-owners.json"))
#: green this long (since its last required check finished) and still open = Mergify is not
#: serving it. Re-derived for the shared base's tuning (2026-12-01, .mergify.yml): ONE draft at a
#: time, a 30-s fill cap, batches up to 4, one retry, bisection uncapped. The longest healthy path of
#: an innocent PR is FIVE sequential drafts: the batch ahead of it, its own, the retry of its red
#: batch, and two bisection halvings (4 -> 2 -> 1). A draft is one full CI run of the slowest
#: repository served: measured on Mergify's drafts 11-30..12-01, runner wait p90 6.6 min + run p90 13.8 = ~20,
#: so 5 drafts = ~100 min; 180 leaves 80 min for the heavy-pool wait tail (two drafts sat 24 and 33
#: min unstarted at 03:22Z 12-01). That assumes ONE batch ahead: a deeper backlog (a burst of PRs,
#: or a low-priority Renovate PR that every human PR of a busy session jumps) can cross 180 on a
#: queue that is only slow. Then the page is about THROUGHPUT -- the dashboard's queue size and
#: Statistics say which -- not a dead Mergify.
UNSERVED_MIN = 180
PASSED = ("SUCCESS", "NEUTRAL", "SKIPPED")


def gh(argv: list[str], stdin: str | None = None) -> tuple[int, str, str]:
    p = subprocess.run(["gh", *argv], input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=60)
    return p.returncode, p.stdout, p.stderr


def owner(slug: str, run=gh) -> str | None:
    """MERGE_QUEUE for `slug`: the value, '' when unset (ci-kit's queue), None when unreadable."""
    rc, out, err = run(["api", f"repos/{slug}/actions/variables/{VAR}", "-q", ".value"])
    if rc == 0:
        return out.strip()
    return "" if "404" in err or "Not Found" in err else None


def required_checks(slug: str, branch: str, run=gh) -> list[str] | None:
    """Every required context on `branch` (classic protection + rulesets), None when unreadable."""
    rc, out, _ = run(["api", f"repos/{slug}/rules/branches/{branch}"])
    names: set[str] = set()
    if rc == 0:
        for rule in json.loads(out or "[]"):
            if rule.get("type") == "required_status_checks":
                names |= {c["context"] for c in rule.get("parameters", {}).get("required_status_checks", [])}
    rc2, out2, err2 = run(["api", f"repos/{slug}/branches/{branch}/protection/required_status_checks"])
    if rc2 == 0:
        names |= set(json.loads(out2).get("contexts") or [])
    elif "404" not in err2 or rc != 0:
        return None
    return sorted(names - {QUEUE_CONTEXT})


def _rows(commit: dict) -> dict[str, tuple[str, str]]:
    """{check name: (verdict, finished at)} at the head: a check run's conclusion + completedAt, or a
    status context's state + createdAt ('' when the payload has no time)."""
    got: dict[str, tuple[str, str]] = {}
    for c in (((commit or {}).get("statusCheckRollup") or {}).get("contexts") or {}).get("nodes") or []:
        if c.get("__typename") == "StatusContext":
            got[c.get("context") or ""] = (str(c.get("state") or "").upper(), str(c.get("createdAt") or ""))
        else:
            done = str(c.get("status") or "").upper() == "COMPLETED"
            got[c.get("name") or ""] = (str(c.get("conclusion") or "").upper() if done else "PENDING",
                                        str(c.get("completedAt") or ""))
    return got


def unserved(slug: str, pr: dict, commit: dict, required: list[str], now: dt.datetime,
             wanted: bool, base: str = "main", dequeued: list[str] | tuple[str, ...] = ()) -> dict | None:
    """Pure. The `mergify-unserved` finding for one open PR, or None. `wanted` = the caller's
    reading of "Mergify should queue this" (ours or Renovate Enabled, not opted out); the rest of
    .mergify.yml's queue_conditions that the caller does not judge are mirrored here.

    `dequeued` = Mergify's own failing checks at a head it no longer holds queued (pr_stuck.dequeued):
    Mergify DEQUEUED a PR whose required checks are green at its head. The rollup cannot say WHY:
    the draft may have broken on queue machinery (td#3434-#3436, 2026-12-01: ci-gitleaks' empty-range
    exit 2, the code never judged) or on the PR's own change against current main (a bisected batch:
    "the PR that broke it leaves the queue with a comment", .mergify.yml). Nothing on the head is red,
    so it is never `red`: under UNSERVED_MIN an unpaged `mergify-dequeued` brief line pointing at
    Mergify's dequeue comment; past it, the same paged `mergify-unserved` as any green PR nothing
    lands, saying it was dequeued (cause-neutral: never "the queue's fault")."""
    labels = {str(x.get("name") or "") for x in ((pr.get("labels") or {}).get("nodes") or [])}
    if not wanted or not required or pr.get("isDraft") or pr.get("mergeStateStatus") == "DIRTY" \
            or (pr.get("baseRefName") or base) != base or str(pr.get("headRefName") or "").startswith(TRAIN_PREFIX) \
            or "dba" in labels:
        return None
    rows = _rows(commit)
    if any(rows.get(n, ("",))[0] not in PASSED for n in required) \
            or rows.get("renovate/stability-days", ("SUCCESS",))[0] in ("PENDING", "EXPECTED", "FAILURE", "ERROR"):
        return None  # not green yet (or red: the reconciler's `red` says so) -- nothing for Mergify to do
    # the clock starts when Mergify COULD first queue it: its last required check, or the owner
    # stamp (a head open at cutover turns queueable only when merge_queue.py stamps it)
    times = [rows[n][1] for n in [*required, OWNER_CONTEXT] if rows.get(n, ("", ""))[1]] \
        or [str(commit.get("committedDate") or "")]
    green_at = max(dt.datetime.fromisoformat(t.replace("Z", "+00:00")) for t in times) if any(times) else now
    age = (now - green_at).total_seconds() / 60
    row = {"repo": slug, "number": pr["number"], "url": pr["url"], "title": str(pr.get("title") or "")[:70],
           "head": commit.get("oid"), "age_h": round(age / 60, 1)}
    deq = f"Mergify DEQUEUED it, failing: {', '.join(dequeued)}" if dequeued else ""
    why = ("read Mergify's dequeue comment on the PR: the draft broke on this PR's change (fix it) or on "
           "queue machinery (`@mergifyio requeue`)")
    if age <= UNSERVED_MIN:
        return {**row, "kind": "mergify-dequeued", "page": False,
                "detail": f"{deq}; every required check green at the head -- {why}; pages as mergify-unserved "
                          f"past {UNSERVED_MIN} min green"} if deq else None
    # IN the queue is a different cause from NOT served (2026-12-05: two PRs queued, green
    # 185 min, paged "app uninstalled?" while seven PRs waited on starved runners): same page, the
    # cause it can actually see.
    inq = rows.get("Mergify Merge Queue", ("",))[0] == "PENDING"
    return {**row, "kind": "mergify-unserved", "page": True,
            "why_page": f"every required check green, head {age:.0f} min old, not landed: "
                        + (f"{deq} and nothing requeued it -- {why}" if deq else
                           "it is IN the queue and the queue is not landing it (runners starved? a batch "
                           "stuck? CIQueueStale / CISealedJobStarved)" if inq else
                           "Mergify is not serving it (app uninstalled? .mergify.yml invalid? queue paused?)")
                        + " -- dashboard.mergify.com",
            "detail": f"green {age:.0f} min, {pr.get('mergeStateStatus')}; MERGE_QUEUE=mergify"
                      + ("; IN the queue, not landing (slow or stuck queue)" if inq else "") + (f"; {deq}" if deq else "")}


# --- the switch -------------------------------------------------------------------------------------

def _state(slug: str, run=gh) -> dict:
    """Everything cutover/rollback moves, as read now. Raises RuntimeError on an unreadable piece."""
    rc, out, err = run(["api", f"repos/{slug}", "-q", ".default_branch"])
    if rc != 0:
        raise RuntimeError(f"repo: {err.strip()[:200]}")
    branch = out.strip()
    rc, out, err = run(["api", f"repos/{slug}/branches/{branch}/protection/required_status_checks"])
    if rc != 0:
        raise RuntimeError(f"classic protection on {branch}: {err.strip()[:200]}")
    rsc = json.loads(out)
    rc, out, err = run(["api", f"repos/{slug}/rulesets"])
    if rc != 0:
        raise RuntimeError(f"rulesets: {err.strip()[:200]}")
    ours = [r["id"] for r in json.loads(out or "[]") if r.get("name") == RULESET]
    rc, out, err = run(["pr", "list", "-R", slug, "--state", "open", "--limit", "100", "--json",
                        "number,autoMergeRequest,headRefOid,headRefName,baseRefName,isDraft"])
    if rc != 0:
        raise RuntimeError(f"open PRs: {err.strip()[:200]}")
    prs = json.loads(out)
    armed = sorted(p["number"] for p in prs if p.get("autoMergeRequest"))
    # drafts too: ci.yml does not run on ready_for_review, so a draft opened before the flip would
    # otherwise reach ready with no `merge queue owner` and never queue
    heads = sorted(p["headRefOid"] for p in prs if p.get("baseRefName") == branch
                   and not str(p.get("headRefName") or "").startswith(("mergify/", TRAIN_PREFIX)))
    trains = sorted(p["number"] for p in prs if str(p.get("headRefName") or "").startswith(TRAIN_PREFIX))
    rc, out, _ = run(["api", f"repos/{slug}/contents/.mergify.yml?ref={branch}", "-q", ".sha"])
    return {"branch": branch, "strict": bool(rsc.get("strict")), "checks": rsc.get("checks") or [],
            "ruleset_ids": ours, "armed": armed, "heads": heads, "trains": trains,
            "var": owner(slug, run), "mergify_yml": rc == 0}


def _stamp(heads: list[str], state: str, why: str) -> list[tuple[str, list[str], str | None]]:
    """OWNER_CONTEXT as a commit status on each open head (a skipped job cannot be re-run green)."""
    body = json.dumps({"state": state, "context": OWNER_CONTEXT, "description": why})
    return [(f"{OWNER_CONTEXT} {state} @ {h[:9]}", ["api", "-X", "POST", f"repos/{{repo}}/statuses/{h}", "--input", "-"],
             body) for h in heads]


def plan_cutover(st: dict) -> list[tuple[str, list[str], str | None]]:
    """Pure: the (what, gh argv, stdin) steps that take a repo in state `st` to Mergify."""
    keep = [c for c in st["checks"] if c.get("context") != QUEUE_CONTEXT]
    steps: list[tuple[str, list[str], str | None]] = []
    if not st["ruleset_ids"]:
        rules = [{"context": c["context"], **({"integration_id": c["app_id"]} if c.get("app_id") else {})} for c in keep]
        body = {"name": RULESET, "target": "branch", "enforcement": "active",
                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                "bypass_actors": [{"actor_id": MERGIFY_APP_ID, "actor_type": "Integration", "bypass_mode": "exempt"}],
                "rules": [{"type": "required_status_checks",
                           "parameters": {"strict_required_status_checks_policy": True,
                                          "do_not_enforce_on_create": False, "required_status_checks": rules}}]}
        steps.append((f"ruleset '{RULESET}' (strict, Mergify exempt)",
                      ["api", "-X", "POST", "repos/{repo}/rulesets", "--input", "-"], json.dumps(body)))
    steps += [(f"disarm #{n}", ["pr", "merge", str(n), "--disable-auto"], None) for n in st["armed"]]
    if st["var"] != MERGIFY:
        steps.append((f"set {VAR}={MERGIFY}", ["variable", "set", VAR, "--body", MERGIFY], None))
    if st["strict"] or len(keep) != len(st["checks"]):
        body = {"strict": False, "checks": [{"context": c["context"], **({"app_id": c["app_id"]} if c.get("app_id") else {})}
                                            for c in keep]}
        steps.append(("classic protection: strict OFF, queue/position out",
                      ["api", "-X", "PATCH", f"repos/{{repo}}/branches/{st['branch']}/protection/required_status_checks",
                       "--input", "-"], json.dumps(body)))
    return steps + _stamp(st["heads"], "success", f"{VAR}={MERGIFY}: Mergify lands this PR")


def plan_rollback(st: dict, rec: dict) -> list[tuple[str, list[str], str | None]]:
    """Pure: the steps back to ci-kit's queue, restoring `rec` (the pre-cutover `before`, _baseline)."""
    body = {"strict": rec["strict"], "checks": [{"context": c["context"], **({"app_id": c["app_id"]} if c.get("app_id") else {})}
                                                for c in rec["checks"]]}
    steps: list[tuple[str, list[str], str | None]] = [
        ("classic protection restored", ["api", "-X", "PATCH",
         f"repos/{{repo}}/branches/{st['branch']}/protection/required_status_checks", "--input", "-"], json.dumps(body))]
    if st["var"]:
        steps.append((f"delete {VAR}", ["variable", "delete", VAR], None))
    steps += [(f"delete ruleset {i}", ["api", "-X", "DELETE", f"repos/{{repo}}/rulesets/{i}"], None) for i in st["ruleset_ids"]]
    return steps + _stamp(st["heads"], "pending", f"{VAR} unset: ci-kit's queue lands this PR")


def write_owners(update: dict[str, str], replace: bool = False) -> str:
    """Merge {slug: MERGE_QUEUE value} into OWNERS_MAP ('' drops the repo); '' or the OSError text."""
    try:
        cur = {} if replace else (json.loads(OWNERS_MAP.read_text(encoding="utf-8")).get("repos") or {})
    except (OSError, ValueError, AttributeError):
        cur = {}
    for slug, val in update.items():
        cur.pop(slug.lower(), None)
        if val:
            cur[slug.lower()] = val
    try:
        OWNERS_MAP.parent.mkdir(parents=True, exist_ok=True)
        tmp = OWNERS_MAP.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                   "repos": cur}, indent=1), encoding="utf-8")
        tmp.replace(OWNERS_MAP)
    except OSError as exc:
        return str(exc)
    return ""


def _record(row: dict) -> None:
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    with RECORD.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _baseline(slug: str, rows: list[dict] | None = None) -> dict | None:
    """The state BEFORE the first cutover run (applied or not) since the last applied rollback: the
    repo as ci-kit's queue had it. A re-run cutover records an already-cut `before`; never that.
    None = nothing recorded, or a baseline that is itself cut over (refuse; restore by hand)."""
    if rows is None:
        rows = [json.loads(x) for x in RECORD.read_text(encoding="utf-8").splitlines() if x.strip()] \
            if RECORD.exists() else []
    first = None
    for r in (r for r in rows if r.get("repo") == slug):
        if r.get("op") == "rollback" and r.get("applied"):
            first = None
        elif r.get("op") == "cutover" and first is None:
            first = r.get("before")
    # cut over = the variable or our ruleset (cutover's FIRST step) is there. Not "queue/position
    # missing": only one repository ever required it, so that test refused every other repo's rollback.
    if not first or first.get("var") == MERGIFY or first.get("ruleset_ids"):
        return None
    return first


UNREAD = "could not read"  # a BLIND shape finding: cutover refuses on it, the reconciler marks the repo unqueried


def shape(slug: str, branch: str, run=gh, required: list[str] | None = None) -> list[str]:
    """mergify_shape's findings for `slug`'s DEFAULT BRANCH, judged against branch protection
    (`required` when the caller already read it: a reconciler's hourly drift watch). A
    .mergify.yml that `extends:` (a shared base repository) is judged with that base merged
    in, read from the base repo's DEFAULT branch -- where Mergify reads it."""
    files: dict[str, str | None] = {}
    for path in mergify_shape.FILES:
        rc, out, err = run(["api", f"repos/{slug}/contents/{path}?ref={branch}", "-H", "Accept: application/vnd.github.raw"])
        if rc != 0 and "404" not in err and "Not Found" not in err:
            return [f"{UNREAD} {path}: {err.strip()[:160]}"]
        files[path] = out if rc == 0 else None
    base, ext = None, mergify_shape.extends_of(files[".mergify.yml"])
    if ext and "/" not in ext:
        rc, out, err = run(["api", f"repos/{slug.split('/')[0]}/{ext}/contents/.mergify.yml", "-H", "Accept: application/vnd.github.raw"])
        if rc != 0 and "404" not in err and "Not Found" not in err:
            return [f"{UNREAD} the base {ext}/.mergify.yml: {err.strip()[:160]}"]
        base = out if rc == 0 else None
        vis = [run(["api", f"repos/{r}", "-q", ".visibility"]) for r in (slug, f"{slug.split('/')[0]}/{ext}")]
        bad = mergify_shape.visibility_finding(*(o.strip() if c == 0 else "" for c, o, _ in vis), ext)
        if bad:
            return [bad]
    req = required if required is not None else required_checks(slug, branch, run)
    return mergify_shape.findings(files, req or [], branch, base=base)


#: the newest PRs opened since .mergify.yml landed that `served` reads, and how long after its head
#: was PUSHED a PR's missing Mergify run counts against the app (Mergify posts within seconds), and
#: how old the deciding head may be before its run is history, not proof (weeks-old = unproven)
SERVED_LOOKBACK, SERVED_SETTLE_MIN, SERVED_FRESH_DAYS = 5, 10, 7


def _mergify_at(slug: str, sha: str, run=gh) -> tuple[int, list[str]]:
    """(Mergify check-runs on `sha`, created_at of each Mergify check SUITE on it = when GitHub saw the
    push with the app installed). RuntimeError when either read fails or does not parse."""
    rc, out, err = run(["api", f"repos/{slug}/commits/{sha}/check-runs?app_id={MERGIFY_APP_ID}&per_page=1",
                        "-q", ".total_count"])
    rc2, out2, err2 = run(["api", f"repos/{slug}/commits/{sha}/check-suites?app_id={MERGIFY_APP_ID}",
                           "-q", "[.check_suites[].created_at]"])
    if rc or rc2:
        raise RuntimeError((err or err2).strip()[:160])
    try:
        runs, suites = int(out.strip()), json.loads(out2)
    except ValueError as exc:
        raise RuntimeError(f"unparsed: {exc}") from exc
    if not isinstance(suites, list) or not all(isinstance(s, str) for s in suites):
        raise RuntimeError(f"unparsed check suites: {out2.strip()[:80]}")
    return runs, suites


def served(slug: str, branch: str, run=gh, now: dt.datetime | None = None) -> tuple[str, str]:
    """Is the Mergify APP serving `slug` NOW: ('yes' | 'no' | 'unproven' | UNREAD, why).

    WHY (2026-12-01): two repositories had .mergify.yml on main, a shaped tree, and a Mergify
    dashboard that showed them GREYED OUT; a cutover there flips MERGE_QUEUE and stands ci-kit's queue
    down with nothing to land, until `mergify-unserved` pages UNSERVED_MIN later. The evidence is
    Mergify ACTING: once .mergify.yml is on the default branch it posts a check-run (`Summary`) on
    every PR it serves, cut over or not (seen before a cutover; 32 of 32 PRs on the three
    served repos, 12-01). What was NOT evidence: a Mergify CHECK SUITE on a head (GitHub creates one
    for every installed app with checks rights -- one repository had one on every head, served by
    nothing; it only times the push and says whether the app is on the repo at all), the token's
    `user/installations` (403: gh's OAuth token is not a GitHub-App user token), and the Mergify API
    (GitHub tokens deprecated there; an application key is a new secret for a question GitHub's own
    check-runs answer). THE NEWEST SETTLED PR DECIDES: a run on an older PR is history, and must not
    outvote a newer head Mergify ignored (served once, since disabled). A head pushed under
    SERVED_SETTLE_MIN ago with no run yet is skipped; none settled is 'unproven'. Any read that fails
    or does not parse is UNREAD, never 'yes'."""
    now = now or dt.datetime.now(dt.timezone.utc)
    rc, out, err = run(["api", f"repos/{slug}/commits?sha={branch}&path=.mergify.yml&per_page=100",
                        "-q", ".[-1].commit.committer.date"])  # the oldest of the last 100: a lower bound
    if rc != 0 or not out.strip():
        return UNREAD, f"when .mergify.yml landed on {branch}: {err.strip()[:160] or 'no commit touches it'}"
    landed = out.strip()
    rc, out, err = run(["pr", "list", "-R", slug, "--state", "all", "--limit", "50", "--json",
                        "number,createdAt,headRefName,baseRefName,headRefOid"])
    if rc != 0:
        return UNREAD, f"PRs: {err.strip()[:160]}"
    try:
        prs = sorted((p for p in json.loads(out or "[]") if str(p.get("createdAt") or "") > landed
                      and p.get("baseRefName") == branch and not str(p.get("headRefName") or "").startswith("mergify/")),
                     key=lambda p: p["createdAt"], reverse=True)[:SERVED_LOOKBACK]
        when = lambda t: dt.datetime.fromisoformat(t.replace("Z", "+00:00"))  # noqa: E731
        for p in prs:
            try:
                runs, suites = _mergify_at(slug, p["headRefOid"], run)
            except RuntimeError as exc:
                return UNREAD, f"Mergify's checks on #{p['number']}: {exc}"
            pushed = max([when(s) for s in suites] + [when(p["createdAt"])])
            if runs > 0 and (now - pushed).days >= SERVED_FRESH_DAYS:
                return "unproven", (f"Mergify's newest check-run is on #{p['number']}, pushed {(now - pushed).days} days "
                                    f"ago: stale ({SERVED_FRESH_DAYS}+ days) -- open any PR for fresh evidence and re-run")
            if runs > 0:
                return "yes", f"Mergify posted check-runs on #{p['number']}, the newest settled PR or newer"
            if (now - pushed).total_seconds() / 60 < SERVED_SETTLE_MIN:
                continue  # Mergify may not have posted yet: no evidence either way
            add = "add the repo to the Mergify installation: GitHub Settings > Installed GitHub Apps > Mergify > Configure"
            off = "enable the repo on Mergify's side (greyed out at dashboard.mergify.com)"
            fix = (f"the Mergify GitHub app IS on the repo (GitHub gives it a check suite) but acts on nothing: {off}"
                   if suites else f"the Mergify GitHub app is NOT on the repo: {add}")
            return "no", (f"no Mergify check-run on #{p['number']}, the newest PR opened since .mergify.yml "
                          f"landed ({landed}) and pushed {SERVED_SETTLE_MIN}+ min ago -- {fix}")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return UNREAD, f"PRs unparsed: {exc}"
    return "unproven", (f"no PR into {branch} opened since .mergify.yml landed ({landed}) and pushed {SERVED_SETTLE_MIN}+ "
                        f"min ago to show Mergify acting -- open one (a draft does) and re-run")


def switch(op: str, slug: str, apply: bool, run=gh) -> int:
    try:
        st = _state(slug, run)
    except RuntimeError as exc:
        print(f"merge_queue {op} {slug}: could not read state: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"repo": slug, "state": st}, indent=1))
    if op == "status":
        return 0
    if op == "cutover":
        if not st["mergify_yml"]:
            print(f"REFUSED: no .mergify.yml on {st['branch']} -- land the config first (Mergify would queue nothing)")
            return 1
        if st["trains"]:
            print(f"REFUSED: ci-kit merge train open ({', '.join(f'#{n}' for n in st['trains'])}) -- let it land or close it")
            return 1
        app, why = served(slug, st["branch"], run)
        if app == UNREAD:
            print(f"REFUSED (could not look): is the Mergify app serving {slug}? {why} -- never read as served")
            return 2
        if app != "yes":
            print(f"REFUSED: Mergify is not proven to serve {slug} ({app}): {why}. A cutover now leaves nothing "
                  f"landing until mergify-unserved pages {UNSERVED_MIN} min later")
            return 1
        print(f"  Mergify serves {slug}: {why}")
        bad = shape(slug, st["branch"], run)
        if bad:
            print(f"REFUSED: {st['branch']} is not shaped for the switch (ci_kit.ghplane.mergify_shape):")
            for b in bad:
                print(f"  - {b}")
            return 1
        steps = plan_cutover(st)
    else:
        before = _baseline(slug)
        if before is None:
            print(f"REFUSED: no pre-cutover baseline for {slug} in {RECORD} (none recorded, or it was already "
                  f"cut over) -- restore classic protection by hand from that file")
            return 1
        steps = plan_rollback(st, before)
    for what, argv, _ in steps:
        print(f"  {'DO ' if apply else 'PLAN'} {what}")
    if not apply:
        return 0
    rc_all, done = 0, []
    for what, argv, stdin in steps:
        argv = [a.replace("{repo}", slug) for a in argv]
        rc, _, err = run([*argv, *(["-R", slug] if argv[0] in ("variable", "pr") else [])], stdin)
        done.append({"step": what, "rc": rc, **({"err": err.strip()[:200]} if rc else {})})
        if rc:
            print(f"  FAILED {what}: {err.strip()[:300]}", file=sys.stderr)
            rc_all = 2
            break
    _record({"at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "repo": slug, "op": op,
             "applied": rc_all == 0, "before": st, "steps": done})
    now_owner = owner(slug, run)
    if now_owner is not None:  # what GitHub says NOW, whatever step failed: the hook must not lag it
        err = write_owners({slug: now_owner})
        if err:
            print(f"  map {OWNERS_MAP} NOT written ({err}): the reconciler rewrites it within the hour", file=sys.stderr)
    return rc_all


def _selftest_served() -> list[str]:
    """`served` and the cutover refusal it drives, BOTH directions: served passes, not served and
    unproven refuse (1), could-not-look refuses (2) -- dry run and --apply alike, nothing written.
    Clocked from the REAL now: `switch` calls `served` without one, and a fixed date would turn every
    fixture stale (SERVED_FRESH_DAYS) as the calendar moves."""
    fails: list[str] = []
    now = dt.datetime.now(dt.timezone.utc)
    ago = lambda m: (now - dt.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    landed = ago(60 * 24 * 30)

    def fake(prs: list[dict], runs: dict[str, int], suites: bool = True, broken: str = "",
             pushed: dict[str, float] | None = None, raw: tuple[str, str] = ("", ""), since: float = 0):
        made = {p["headRefOid"]: p["createdAt"] for p in prs}

        def run(argv: list[str], stdin: str | None = None) -> tuple[int, str, str]:
            key = " ".join(argv)
            if broken and broken in key:  # a parseable stdout: only the exit code says it failed
                return 1, "[]\n" if "/check-suites?" in key else "0\n" if "/check-runs?" in key else "", "HTTP 502"
            if raw[0] and raw[0] in key:
                return 0, raw[1], ""
            if "path=.mergify.yml" in key:
                return 0, (ago(since) if since else landed) + "\n", ""
            if argv[:2] == ["pr", "list"] and "all" in argv:
                return 0, json.dumps(prs), ""
            sha = argv[1].split("/")[4] if "/commits/" in argv[1] else ""
            if "/check-runs?" in key:
                return 0, f"{runs.get(sha, 0)}\n", ""
            if "/check-suites?" in key:  # GitHub's suite = the push, when the app is on the repo
                at = ago((pushed or {})[sha]) if sha in (pushed or {}) else made.get(sha, landed)
                return 0, json.dumps([at] if suites else []), ""
            if argv[1:] == ["repos/o/r", "-q", ".default_branch"]:
                return 0, "main\n", ""
            if argv[1].endswith("/protection/required_status_checks"):
                return 0, json.dumps({"strict": True, "checks": [{"context": "unit tests", "app_id": 15368}]}), ""
            if argv[1] == "repos/o/r/rulesets" or argv[:2] == ["pr", "list"]:
                return 0, "[]", ""
            if argv[1].startswith("repos/o/r/contents/.mergify.yml"):
                return 0, "abc\n", ""
            return 1, "", "HTTP 404: Not Found"
        return run

    pr = lambda n, m, sha, **kw: {"number": n, "createdAt": ago(m), "headRefName": f"b{n}",  # noqa: E731
                                  "baseRefName": "main", "headRefOid": sha, **kw}
    acted = [pr(2, 60, "s2"), pr(1, 120, "s1")]
    if served("o/r", "main", fake(acted, {"s2": 2}), now)[0] != "yes":
        fails.append("served: a Mergify check-run on the newest PR opened since .mergify.yml landed = served")
    got = served("o/r", "main", fake(acted, {"s1": 2}), now)
    if got[0] != "no" or "#2" not in got[1]:
        fails.append(f"served: the NEWEST settled PR decides -- Mergify ignored #2 after acting on #1 = not served now: {got}")
    if served("o/r", "main", fake([pr(3, 4, "s3"), *acted], {"s2": 2}), now)[0] != "yes":
        fails.append(f"served: a PR pushed under {SERVED_SETTLE_MIN} min ago with no run yet is skipped, never 'no'")
    day = 60 * 24
    got = served("o/r", "main", fake([pr(8, 8 * day, "s8")], {"s8": 2}), now)
    if got[0] != "unproven" or "fresh evidence" not in got[1]:
        fails.append(f"served: a deciding run on a head pushed {SERVED_FRESH_DAYS}+ days ago is history, not proof: {got}")
    if served("o/r", "main", fake([pr(9, 6 * day, "s9")], {"s9": 2}), now)[0] != "yes":
        fails.append(f"served: a run on a head pushed under {SERVED_FRESH_DAYS} days ago is proof")
    if served("o/r", "main", fake([pr(10, 3, "s10")], {}, pushed={"s10": 60}), now)[0] != "unproven":
        fails.append("served: the settle clock is the LATER of push and PR open (a branch pushed before its PR opened)")
    if served("o/r", "main", fake([pr(11, 60, "s11")], {}, pushed={"s11": 90}), now)[0] != "no":
        fails.append("served: a PR opened 60 min ago on a head pushed 90 min ago is settled: no run = 'no'")
    if served("o/r", "main", fake(acted, {"s1": 2}, pushed={"s2": 3}), now)[0] != "yes":
        fails.append("served: the settle clock is the head's PUSH (its check suite), not when the PR was opened")
    got = served("o/r", "main", fake(acted, {}), now)
    if got[0] != "no" or "dashboard.mergify.com" not in got[1]:
        fails.append(f"served: no Mergify run, app on GitHub (a check suite) = disabled on Mergify's side: {got}")
    got = served("o/r", "main", fake(acted, {}, suites=False), now)
    if got[0] != "no" or "Installed GitHub Apps > Mergify > Configure" not in got[1]:
        fails.append(f"served: no run and no check suite = the app is not on the repo, name the fix: {got}")
    if served("o/r", "main", fake([pr(4, 400, "s4")], {"s4": 2}, since=300), now)[0] != "unproven":
        fails.append("served: a PR opened BEFORE .mergify.yml landed proves nothing either way")
    if served("o/r", "main", fake([pr(5, 3, "s5")], {}), now)[0] != "unproven":
        fails.append(f"served: only a PR younger than {SERVED_SETTLE_MIN} min, no run yet = unproven, not 'no'")
    if served("o/r", "main", fake([pr(6, 60, "s6", headRefName="mergify/merge-queue/x"),
                                   pr(7, 60, "s7", baseRefName="stack")], {"s6": 1, "s7": 1}), now)[0] != "unproven":
        fails.append("served: Mergify's own draft PRs and PRs off the default branch are not evidence")
    for broken in ("path=.mergify.yml", "--state all", "/check-runs?", "/check-suites?"):
        got = served("o/r", "main", fake(acted, {"s2": 2}, broken=broken), now)
        if got[0] != UNREAD:
            fails.append(f"served: an unreadable {broken!r} is UNREAD, never 'yes': {got}")
    for raw in (("/check-runs?", "null\n"), ("/check-suites?", "{}"), ("--state all", "not json")):
        got = served("o/r", "main", fake(acted, {"s2": 2}, raw=raw), now)
        if got[0] != UNREAD:
            fails.append(f"served: an unparsable {raw!r} is UNREAD, never 'yes': {got}")
    # the cutover refusal, dry run and --apply: nothing but reads issued
    # the tree is shaped (only `served` decides), and a guard broken by a mutant writes a sandbox
    real = {k: globals()[k] for k in ("shape", "RECORD", "OWNERS_MAP")}
    tmp = tempfile.TemporaryDirectory()
    globals().update(shape=lambda *a, **k: [], RECORD=pathlib.Path(tmp.name) / "r.jsonl",
                     OWNERS_MAP=pathlib.Path(tmp.name) / "o.json")
    try:
        cases = [("served", fake(acted, {"s2": 2}), 0), ("not served", fake(acted, {"s1": 2}), 1),
                 ("unproven", fake([], {}), 1), ("could not look", fake(acted, {"s2": 2}, broken="/check-runs?"), 2)]
        for name, run, want in cases:
            for apply in ((False,) if want == 0 else (False, True)):
                log: list = []
                logged = lambda argv, stdin=None, run=run, log=log: (log.append(argv), run(argv, stdin))[1]  # noqa: E731
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc = switch("cutover", "o/r", apply, logged)
                writes = [a for a in log if "-X" in a or a[:2] in (["variable", "set"], ["pr", "merge"])]
                if rc != want or writes:
                    fails.append(f"cutover {name} (apply={apply}): exit {rc} (want {want}), writes {writes}")
    finally:
        globals().update(real)
        tmp.cleanup()
    return fails


def selftest() -> list[str]:
    fails: list[str] = []
    now = dt.datetime(2026, 11, 30, 23, 0, tzinfo=dt.timezone.utc)

    def head(age_min: float, **verdicts: str) -> dict:
        nodes = [{"__typename": "CheckRun", "name": n.replace("_", " "), "status": "COMPLETED", "conclusion": v}
                 for n, v in verdicts.items()]
        return {"oid": "abc", "committedDate": (now - dt.timedelta(minutes=age_min)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "statusCheckRollup": {"contexts": {"nodes": nodes}}}

    pr = {"number": 7, "url": "https://github.com/o/r/pull/7", "title": "x", "isDraft": False, "mergeStateStatus": "CLEAN"}
    req = ["unit tests", "review gate"]
    green_old = head(240, unit_tests="SUCCESS", review_gate="SUCCESS")
    got = unserved("o/r", pr, green_old, req, now, True)
    if not (got and got["kind"] == "mergify-unserved" and got["page"] and got["head"] == "abc"):
        fails.append(f"green 240 min and open must page: {got}")
    inq = dict(green_old, statusCheckRollup={"contexts": {"nodes": green_old["statusCheckRollup"]["contexts"]["nodes"] + [
        {"__typename": "CheckRun", "name": "Mergify Merge Queue", "status": "IN_PROGRESS", "conclusion": None}]}})
    got = unserved("o/r", pr, inq, req, now, True)
    if not (got and got["page"] and "IN the queue" in got["why_page"] and "uninstalled" not in got["why_page"]):
        fails.append(f"queued 240 min still pages, naming the QUEUE not the app: {got}")
    if "IN the queue" in (unserved("o/r", pr, green_old, req, now, True) or {}).get("why_page", ""):
        fails.append("near-miss: a green PR NOT in the queue is 'not serving it', never 'in the queue'")
    if unserved("o/r", pr, head(30, unit_tests="SUCCESS", review_gate="SUCCESS"), req, now, True):
        fails.append("a head under UNSERVED_MIN must not page (Mergify may be testing it)")
    if unserved("o/r", pr, head(240, unit_tests="FAILURE", review_gate="SUCCESS"), req, now, True):
        fails.append("a red PR is the reconciler's `red`, never unserved")
    if unserved("o/r", pr, head(240, unit_tests="SUCCESS"), req, now, True):
        fails.append("a required check MISSING at the head is not green")
    if not unserved("o/r", pr, head(240, unit_tests="SKIPPED", review_gate="SUCCESS"), req, now, True):
        fails.append("a SKIPPED required check passes (GitHub's rule): green")
    if unserved("o/r", pr, green_old, req, now, False):
        fails.append("a PR Mergify should not queue (opted out) must not page")
    if unserved("o/r", {**pr, "isDraft": True}, green_old, req, now, True) or \
            unserved("o/r", {**pr, "mergeStateStatus": "DIRTY"}, green_old, req, now, True):
        fails.append("a draft or a conflicted PR is not Mergify's to land")
    if unserved("o/r", pr, green_old, [], now, True):
        fails.append("no readable required checks = cannot judge green: never page")
    late = head(240, unit_tests="SUCCESS", review_gate="SUCCESS")
    late["statusCheckRollup"]["contexts"]["nodes"][0]["completedAt"] = (now - dt.timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if unserved("o/r", pr, late, req, now, True):
        fails.append("the clock starts when the LAST required check finished, not at the commit")
    stamped = head(240, unit_tests="SUCCESS", review_gate="SUCCESS")
    stamped["statusCheckRollup"]["contexts"]["nodes"].append({
        "__typename": "StatusContext", "context": OWNER_CONTEXT, "state": "SUCCESS",
        "createdAt": (now - dt.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")})
    if unserved("o/r", pr, stamped, req, now, True):
        fails.append("an old green head stamped at cutover 30 min ago is not yet unserved (clock = the stamp)")
    if unserved("o/r", {**pr, "baseRefName": "stack"}, green_old, req, now, True) or \
            unserved("o/r", {**pr, "headRefName": "train/1"}, green_old, req, now, True) or \
            unserved("o/r", {**pr, "labels": {"nodes": [{"name": "dba"}]}}, green_old, req, now, True):
        fails.append("not into the default branch / a ci-kit train / label dba: .mergify.yml never queues it")
    # a Mergify DEQUEUE with every required check green (td#3434-#3436): a brief line, then unserved
    deq = unserved("o/r", pr, head(30, unit_tests="SUCCESS", review_gate="SUCCESS"), req, now, True, dequeued=["Rule: q (queue)"])
    if not (deq and deq["kind"] == "mergify-dequeued" and not deq["page"] and "Rule: q (queue)" in deq["detail"]):
        fails.append(f"a young dequeued green PR is an UNPAGED mergify-dequeued line: {deq}")
    deq = unserved("o/r", pr, green_old, req, now, True, dequeued=["Rule: q (queue)"])
    if not (deq and deq["kind"] == "mergify-unserved" and deq["page"] and "DEQUEUED" in deq["why_page"]
            and "uninstalled" not in deq["why_page"]):
        fails.append(f"a dequeued green PR past UNSERVED_MIN pages as mergify-unserved, naming the dequeue: {deq}")
    if unserved("o/r", pr, head(30, unit_tests="FAILURE", review_gate="SUCCESS"), req, now, True, dequeued=["x"]):
        fails.append("a dequeued PR with a real red is the reconciler's `red`, never a dequeue line")
    held = head(240, unit_tests="SUCCESS", review_gate="SUCCESS")
    held["statusCheckRollup"]["contexts"]["nodes"].append({"__typename": "StatusContext", "context": "renovate/stability-days",
                                                          "state": "PENDING"})
    if unserved("o/r", pr, held, req, now, True):
        fails.append("Renovate stability-days pending: .mergify.yml never queues it")
    # the switch plans
    st = {"branch": "main", "strict": True, "var": "", "ruleset_ids": [], "armed": [3, 5], "mergify_yml": True,
          "heads": ["a" * 40], "trains": [],
          "checks": [{"context": "unit tests", "app_id": 15368}, {"context": QUEUE_CONTEXT, "app_id": None}]}
    steps = plan_cutover(st)
    names = [s[0].split(" ")[0] for s in steps]
    if names != ["ruleset", "disarm", "disarm", "set", "classic", "merge"]:
        fails.append(f"cutover order: guard first (ruleset, disarms), then var, classic, owner stamps: {names}")
    stamp = json.loads(steps[-1][2])
    if (stamp["state"], stamp["context"]) != ("success", OWNER_CONTEXT) or "statuses/" + "a" * 40 not in steps[-1][1][3]:
        fails.append(f"cutover stamps {OWNER_CONTEXT} green on each open head: {steps[-1]}")
    prot = json.loads(next(s[2] for s in steps if s[0].startswith("classic")))
    if prot != {"strict": False, "checks": [{"context": "unit tests", "app_id": 15368}]}:
        fails.append(f"cutover must drop strict and queue/position only: {prot}")
    rs = json.loads(next(s[2] for s in steps if s[0].startswith("ruleset")))
    rule = rs["rules"][0]["parameters"]
    if not (rule["strict_required_status_checks_policy"] and rs["bypass_actors"][0]["actor_id"] == MERGIFY_APP_ID
            and [c["context"] for c in rule["required_status_checks"]] == ["unit tests"]):
        fails.append(f"ruleset must be strict, Mergify-exempt, without queue/position: {rs}")
    done = {**st, "strict": False, "var": MERGIFY, "ruleset_ids": [9], "armed": [], "heads": [],
            "checks": [{"context": "unit tests", "app_id": 15368}]}
    if [s[0] for s in plan_cutover(done)]:
        fails.append("a cut-over repo with no open head plans nothing (idempotent)")
    back = plan_rollback({**done, "heads": ["b" * 40]}, st)
    bprot = json.loads(back[0][2])
    if [s[0].split(" ")[0] for s in back] != ["classic", "delete", "delete", "merge"] or bprot["strict"] is not True or \
            [c["context"] for c in bprot["checks"]] != ["unit tests", QUEUE_CONTEXT] or \
            back[1][0] != f"delete {VAR}" or json.loads(back[-1][2])["state"] != "pending":
        fails.append(f"rollback: classic restored FIRST, var, ruleset, owner pending on heads: {back}")
    # the baseline: first cutover since the last applied rollback, applied or not; never a cut state
    row = lambda op, ok, before: {"repo": "o/r", "op": op, "applied": ok, "before": before}  # noqa: E731
    if _baseline("o/r", [row("cutover", False, st), row("cutover", True, done)]) != st:
        fails.append("a failed first cutover + a re-run: rollback restores the FIRST before, not the cut state")
    if _baseline("o/r", [row("cutover", True, st), row("rollback", True, done), row("cutover", True, st)]) != st or \
            _baseline("o/r", [row("cutover", True, st), row("rollback", True, done)]) is not None:
        fails.append("an applied rollback closes the cycle: the next cutover's before is the baseline")
    if _baseline("o/r", [row("cutover", True, done)]) is not None or _baseline("o/r", []) is not None:
        fails.append("a recorded before that is already cut over (or none) is refused, never restored")
    lax = {**st, "strict": False, "checks": [{"context": "unit tests", "app_id": 15368}]}
    if _baseline("o/r", [row("cutover", True, lax), row("cutover", True, done)]) != lax:
        fails.append("a repo that never required queue/position (strict off) still has a rollback baseline")
    if "classic" in [s[0].split(" ")[0] for s in plan_cutover(lax)]:
        fails.append("strict already off and no queue/position: cutover leaves classic protection alone")
    # the cutover preflight reads the default branch: absent files are None, an unreadable one refuses
    gone = lambda argv, stdin=None: (1, "", "HTTP 404: Not Found")  # noqa: E731
    if shape("o/r", "main", gone) != ["no reference required checks (protection unread, or pr-autoupdate.yml lists "
                                      "none): cannot judge rule 2"]:
        fails.append(f"an unprotected, unshaped repo must refuse cutover: {shape('o/r', 'main', gone)}")
    if not shape("o/r", "main", lambda argv, stdin=None: (1, "", "HTTP 502")):
        fails.append("an unreadable file must refuse cutover, never read as absent")
    # a stub `extends: shared-base` is judged through the base, read from o/shared-base's default branch
    calls: list[str] = []

    def stub(argv: list[str], stdin: str | None = None, base_rc: int = 0, repo_vis: str = "private") -> tuple[int, str, str]:
        calls.append(argv[1])
        if argv[1] == "repos/o/r/contents/.mergify.yml?ref=main":
            return 0, "extends: shared-base\n", ""
        if argv[1] == "repos/o/shared-base/contents/.mergify.yml":
            return (0, "queue_rules: []\n", "") if base_rc == 0 else (1, "", "HTTP 502")
        if argv[1] in ("repos/o/r", "repos/o/shared-base") and argv[-1] == ".visibility":
            return 0, (repo_vis if argv[1] == "repos/o/r" else "private") + "\n", ""
        return 1, "", "HTTP 404: Not Found"
    got = shape("o/r", "main", stub)
    if "repos/o/shared-base/contents/.mergify.yml" not in calls:
        fails.append(f"a stub's base is read from the same owner's repo, default branch: {calls}")
    if any("rule 7" in f for f in got):
        fails.append(f"a private repo extending a private base is not a visibility finding: {got}")
    if not any("could not read the base" in f for f in shape("o/r", "main", lambda a, s=None: stub(a, s, base_rc=1))):
        fails.append("an unreadable base must refuse cutover, never read as absent")
    if not any("less visible" in f for f in shape("o/r", "main", lambda a, s=None: stub(a, s, repo_vis="public"))):
        fails.append("a PUBLIC repo extending the private base must refuse cutover (Mergify would not load it)")
    fails += _selftest_served()
    return fails


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        fails = selftest()
        for f in fails:
            print(f"FAIL {f}")
        print(f"merge_queue selftest: {'FAIL' if fails else 'ok'} ({len(fails)} failure(s))")
        return 1 if fails else 0
    if len(argv) < 3 or argv[0] not in ("status", "cutover", "rollback") or "--repo" not in argv:
        print(__doc__)
        return 2
    return switch(argv[0], argv[argv.index("--repo") + 1], "--apply" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
