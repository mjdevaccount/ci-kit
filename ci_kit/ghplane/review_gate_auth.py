#!/usr/bin/env python3
"""review_gate_auth -- which credential the CI review gate spends, every repo at once.

WHY, 2026-11-06. The API account ran out of credit and every app code PR's required
`review gate` read BLIND; the fix was to run the gate on a Claude subscription instead, and to make
the switch one command. The gate (ci-kit .github/workflows/review-gate.yml, header) reads a
repo VARIABLE, REVIEW_GATE_AUTH:

  subscription   secret CLAUDE_CODE_OAUTH_TOKEN only (the Claude Code CLI on a subscription)
  api            secret ANTHROPIC_API_KEY only (the plain Messages API, billed per token)
  auto / unset   subscription when its secret exists, else api

A mode whose secret is missing is BLIND (UNARMED) in the gate. This flips the variable on every
repo that runs the gate and shows the result; a value is never read or printed -- `gh` returns
secret NAMES only, and the gate logs a credential's NAME.

The repos are the caller's registry (--repos-file FILE, one repo a line, a bare NAME under
--owner O: ci_kit.ghplane.registry), all of one owner. `status` also lists the registry's repos
that do not call the gate at all, so "every repo is on the subscription" can never quietly mean
"the one repo that has a gate".

Usage (python -m ci_kit.ghplane.review_gate_auth; every command but --selftest takes
--repos-file FILE [--owner O]):
  status [--repo R]                    table; exit 1 when a gate repo is UNARMED
  set <subscription|api|auto> [--repo R]
                                       `gh variable set` on every gate repo (or R)
  bumps [--repo R] [--hours H]         Renovate gate RUNS of the last H hours (default
                                       48) by tier: skipped / skipped+lock / NOT taken
                                       / refused+hand / refused+heal / reviewed / no review
                                       / cancelled / unreadable;
                                       exit 1 on any NOT taken
  --selftest

`bumps` (2026-11-11, ci-kit#67): a Renovate version-bump PR skips the model review. The skip
fails SAFE but SILENT -- a refused skip just spends a review -- so the gate logs a refusal and
this counts it. A Renovate run is one on a `renovate/` branch (the tier keys on the PR AUTHOR;
a human push to that branch is still a Renovate PR, so the run's actor is the wrong key).
A refusal counts only when a review then RAN (the `Reviewer:` line): a lock-file-only PR is
refused the skip and passes reviewless as docs-only -- nothing spent, nothing to page (reviewer
11-11 #1). The window is TIME (48h, twice the daily audit's cadence), not a run count, so a busy
day cannot push a refusal out before the audit samples it (#2). Counts are RUNS, not PRs.
`cancelled` (2026-11-12 CST) = the gate job was cancelled with zero steps: a newer push replaced
the run before a runner took it, so there is no log and nothing was spent. Those read as
`unreadable` before, which is the tier for a renamed job or a gone log blob: 13 of them in one
busy window made the one real question (is the reader broken?) unanswerable from the table.
`skipped+lock` = a skip that accepted a lockfile-only commit by another author (ci-kit 1.27.1):
a trust allowance nobody counts is one nobody can see widen. Counted, never paged.
`refused+hand` (2026-11-27) = a refusal whose failed lock is a non-lockfile FOREIGN commit that the
bump bot did not author: a hand commit on the Renovate PR, so the review was OWED (ci-kit tier.py:
"Any other foreign commit is reviewed") and the skip did exactly its job. app#3231 paged
bump-skip-refused on 11-27 for f1f2f445, a session re-freezing dep_closure_baseline.json on a
lock-file-maintenance PR -- a correct refusal reading as a broken skip. The commit's author email
and login are read from the commits API, and only a NON-bot author is hand work: the bot's own
commit refused (a lost signature, a rewritten committer, a DRIFTED author email -- which would fail
every bump), any other App identity, and a sha the API no longer has stay `NOT taken` and page.
Known gap: tier.py names only the FIRST failing commit, so a hand commit above a bot commit that lost
its signature reads refused+hand; the next bump PR without one still pages. Counted, never paged.
`refused+heal` (2026-11-29) = the same owed refusal for a commit by ci-kit's HEAL LADDER (pr_regen.py
BOT: login AND email of github-actions[bot], subject `heal(<tier>): ...` -- pr_apply.py's non-merge
message). app paged bump-skip-refused 11-28 for b26f5878 and e0fd73cb, two `heal(regen):
regenerate` commits rewriting the generated .github/actions/private-git-auth/action.yml on
renovate/ci-kit (app#3268): the regenerated file is foreign non-lockfile content, the review was owed,
and the page said the skip was broken. That file went in app#3301, but the ladder regenerates any
mapped file on a red or conflicted bump PR, so the shape returns. The heal identity AND a `heal(`
subject must match (GitHub derives the login from the email, so the SUBJECT is what tells the ladder
from any other github-actions[bot] commit). tier.py walks newest-first and names the FIRST failing
commit, and pr_apply.py pushes the heal ON TOP of Renovate's, so on a healed PR a Renovate whose own
identity drifted is never named (reviewer 923 #1). Hence refused+heal is excused only when the same
window also holds a TAKEN skip, which proves Renovate's locks held: with none it pages
bump-skip-refused like a refusal. A heal that had to merge main writes a merge commit (`Merge ...
(heal: <tier>)`), which tier.py refuses as an unclean merge, not a foreign commit -- that still
reads NOT taken and pages (known, reviewer 923 #3).
Exit 2 = could not look (gh failed, registry invalid): never a table that reads as clean.
"""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from ci_kit.ghplane import gh_net, registry

VAR = "REVIEW_GATE_AUTH"
MODES = ("subscription", "api", "auto")
OAUTH, KEY = "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"
WORKFLOW = "review-gate.yml"
# the gate's own log line (Decide step), names only: "Reviewer: mode=auto credential=CLAUDE_CODE_OAUTH_TOKEN model=..."
# The log also echoes the step's SOURCE (`credential=$cred_name`), so only a resolved NAME matches.
LOG_RE = re.compile(r"Reviewer: mode=([a-z]*) credential=([A-Z][A-Z_]+|none)\b")
# ci-kit ci_kit/review/tier.py's two lines (a python print, so the step source never echoes them)
SKIP_RE = re.compile(r"Review tier: skipped \(version bump only, \d+ lines\)")
# keyed on a resolved [bot] login, so the f-string SOURCE (`{author}`) never matches (#4)
NOT_TAKEN_RE = re.compile(r"bump skip NOT taken for [\w.-]+\[bot\]")
# ci-kit 1.27.1: a skip that accepted a lockfile-only commit by ANOTHER author (app's
# relock.yml). Keyed on a resolved sha8, so the f-string SOURCE (`{', '.join(...)}`) never matches.
FOREIGN_RE = re.compile(r"Review tier: lockfile-only commits by another author accepted: [0-9a-f]{8}\b")
# tier.py's failed-lock tail for a FOREIGN commit (bump_identity / guarded_foreign), keyed on a
# resolved sha8 after the resolved [bot] login, so the f-string SOURCE (`{failed}`) never matches.
FOREIGN_REFUSED_RE = re.compile(r"bump skip NOT taken for [\w.-]+\[bot\] \([^)\n]*\) -- failed lock: "
                                r"(?:non-lockfile foreign commit|foreign commit) ([0-9a-f]{8})\b")
# tier.py BUMP_BOTS: the author email a bump bot's own commit carries
BOT_EMAIL = "29139614+renovate[bot]@users.noreply.github.com"
# ci-kit pr_regen.py BOT (login, email) and pr_apply.py's non-merge heal message `heal(<tier>): <summary>`
HEAL_BOT = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")
HEAL_SUBJECT_RE = re.compile(r"heal\([a-z0-9-]+\): ")
BUMP_BRANCH = "renovate/"
BUMP_HOURS = 48
TIERS = ("skipped", "skipped+lock", "NOT taken", "refused+hand", "refused+heal", "reviewed", "no review",
         "cancelled", "unreadable")


class Unqueried(Exception):
    """gh could not answer: the row is UNCHECKED, and the run exits 2."""


class Row(NamedTuple):
    repo: str
    gate: bool
    mode: str          # the variable's value, or "auto (unset)"
    has_oauth: bool
    has_key: bool
    last: str          # last completed gate run: "<conclusion> <credential-or-'-'>" or "-"


def resolve(mode: str, has_oauth: bool, has_key: bool) -> str:
    """The credential the gate WILL use -- the workflow's own case statement, mirrored."""
    mode = mode.removesuffix(" (unset)")
    if mode == "subscription":
        return OAUTH if has_oauth else f"UNARMED (needs {OAUTH})"
    if mode == "api":
        return KEY if has_key else f"UNARMED (needs {KEY})"
    if mode == "auto":
        return OAUTH if has_oauth else KEY if has_key else f"UNARMED (needs {OAUTH} or {KEY})"
    return f"UNARMED (bad mode {mode!r})"


#: gh api flags that make a call a WRITE: never retried (it could land twice)
_WRITE_FLAGS = frozenset({"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"})


def _gh_once(argv: list[str]) -> tuple[int, str, str]:
    """One gh call as (rc, stdout, stderr): gh_net.read's runner shape (rc first, words last)."""
    try:
        p = subprocess.run(["gh", *argv], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout, p.stderr


def gh(*args: str, allow_404: bool = False) -> str | None:
    """A READ (`gh api` with no write flag) rides gh_net.read over a GitHub blink. 2026-12-06: one
    HTTP 502 mid --paginate made the llm-ports row `unqueried` and the whole ci-schedule audit exit
    2, because this call was the one gh read in the audit that bypassed the retry. A write
    (`gh variable set`, `api -X ...`) runs once."""
    argv = list(args)
    read_only = argv[:1] == ["api"] and not (_WRITE_FLAGS & set(argv))
    rc, out, err = gh_net.read(_gh_once, argv) if read_only else _gh_once(argv)
    if rc and allow_404 and ("404" in err or "Not Found" in err):
        return None
    if rc:
        raise Unqueried(f"gh {' '.join(args[:2])}: {err.strip()[:160]}")
    return out


def logs_the_credential(job_name: str) -> bool:
    """The job whose log holds LOG_RE's line. Two shapes (2026-11-06): the in-repo gate is one job
    `review gate`; a caller of ci-kit's reusable review-gate.yml logs it in the CALLED job, reported
    as `<caller job> / review`, while `review gate` is only the alls-green aggregate."""
    return job_name == "review gate" or job_name.endswith(" / review")


def last_run(slug: str) -> str:
    out = gh("api", f"repos/{slug}/actions/workflows/{WORKFLOW}/runs?status=completed&per_page=1",
             "--jq", '.workflow_runs[0] | "\\(.id) \\(.conclusion)"', allow_404=True)
    if not out or not out.strip() or out.strip() == "null null":
        return "-"
    run_id, conclusion = out.split()
    m = LOG_RE.search(gate_log(slug, run_id) or "")
    return f"{conclusion} {m.group(2) if m else '-'}"


class GateJob(NamedTuple):
    """The run's job that carries the gate's own lines. `started` is False only for a job
    cancelled with ZERO steps: the run was replaced (a newer push) before a runner took the job,
    so it has no log and it spent nothing."""
    job_id: str
    started: bool


def parse_gate_job(jobs: str) -> GateJob | None:
    """`jobs`: one `id<TAB>conclusion<TAB>step count<TAB>name` line per job of a run, in any
    order. A caller of the reusable gate has a called `<job> / review` AND the alls-green
    aggregate `review gate`; the aggregate's log is readable and holds no gate line, so it may
    never stand in for the called job: with any `<x> / <y>` job in the run and none ending
    ` / review` (ci-kit renamed it) the answer is None, which reads `unreadable`, not `no review`.
    A line that is not four fields is a shape this cannot read: Unqueried (exit 2), never a guess."""
    rows = []
    for line in jobs.split(chr(10)):   # not splitlines(): a job NAME may hold \x0b, \x1e, \u2028
        if not line.strip():
            continue
        parts = line.rstrip(chr(13)).split("\t", 3)
        if len(parts) != 4:
            raise Unqueried(f"a jobs line is not id/conclusion/steps/name: {line[:80]!r}")
        rows.append(parts)
    called = [r for r in rows if r[3].endswith(" / review")]
    if not called and any(" / " in r[3] for r in rows):
        return None
    pick = called[0] if called else next((r for r in rows if r[3] == "review gate"), None)
    if pick is None:
        return None
    job_id, conclusion, steps, _ = pick
    return GateJob(job_id, not (conclusion == "cancelled" and steps == "0"))


def gate_job(slug: str, run_id: str) -> GateJob | None:
    return parse_gate_job(gh("api", f"repos/{slug}/actions/runs/{run_id}/jobs", "--jq",
                             '.jobs[] | "\\(.id)\\t\\(.conclusion)\\t\\(.steps | length)\\t\\(.name)"') or "")


def job_log(slug: str, job: GateJob | None) -> str | None:
    """None = UNREADABLE (no such job, or its log blob is gone), distinct from a log read that
    holds no gate line (#3)."""
    if job is None:
        return None
    # a job log carries ANSI colour codes, which gh refuses to print without this flag
    return gh("api", f"repos/{slug}/actions/jobs/{job.job_id}/logs", "--allow-escape-sequences",
              allow_404=True)


def gate_log(slug: str, run_id: str) -> str | None:
    return job_log(slug, gate_job(slug, run_id))


def run_tier(job: GateJob | None, read_log: Callable[[GateJob], str | None],
             owed: Callable[[str], str] | None = None) -> str:
    """One of TIERS for one Renovate gate run. A job that never started is `cancelled` and its
    log is not asked for (there is none); a job that STARTED and was cancelled later is read like
    any other, since it may have spent a review first."""
    if job is not None and not job.started:
        return "cancelled"
    return tier_of(None if job is None else read_log(job), owed)


def owed_kind(email: str, login: str, subject: str) -> str:
    """Whose foreign commit it is, when its review was OWED: `hand` = no bot authored it (neither
    the email nor the login is an App identity -- not just "not BOT_EMAIL": a Renovate whose author
    email drifted fails tier.py's identity lock on EVERY bump and prints this same reason, and
    reading that as hand work would page nothing anywhere, reviewer 11-27 A1); `heal` = ci-kit's
    heal ladder, BOTH halves of HEAL_BOT and a `heal(<tier>): ` subject; '' = page it."""
    if email and not _is_bot(email) and not _is_bot(login):
        return "hand"
    if (login, email) == HEAL_BOT and HEAL_SUBJECT_RE.match(subject):
        return "heal"
    return ""


def owed_commit(slug: str, sha8: str) -> str:
    """owed_kind of the commit as GitHub has it. A gone sha (gh: HTTP 422 "No commit found") or an
    empty answer is '': an unproven owed commit pages like any refusal. Any other gh failure raises
    Unqueried."""
    try:
        out = gh("api", f"repos/{slug}/commits/{sha8}", "--jq",
                 '"\\(.commit.author.email // "")\\t\\(.author.login // "")\\t'
                 '\\(.commit.message // "" | split("\\n")[0])"', allow_404=True)
    except Unqueried as e:
        if "No commit found" in str(e):
            return ""
        raise
    email, login, subject = ((out or "").strip("\r\n").split("\t", 2) + ["", ""])[:3]
    return owed_kind(email.strip(), login.strip(), subject)


def _is_bot(who: str) -> bool:
    """A GitHub App identity: login `x[bot]`, noreply email `<id>+x[bot]@users.noreply.github.com`."""
    return who.endswith("[bot]") or who.endswith("[bot]@users.noreply.github.com")


def tier_of(log: str | None, owed: Callable[[str], str] | None = None) -> str:
    """What the review tier did, read from the gate job's log. `owed(sha8)` says whose foreign
    commit a refusal names when its review was owed -- `hand` or `heal`, '' otherwise (None: never
    asked, the refusal pages)."""
    if log is None:
        return "unreadable"
    reviewed = LOG_RE.search(log) is not None
    if NOT_TAKEN_RE.search(log) and reviewed:
        m = FOREIGN_REFUSED_RE.search(log)
        kind = owed(m.group(1)) if m and owed is not None else ""
        return f"refused+{kind}" if kind in ("hand", "heal") else "NOT taken"
    if SKIP_RE.search(log):
        return "skipped+lock" if FOREIGN_RE.search(log) else "skipped"
    return "reviewed" if reviewed else "no review"


def bump_tally(slug: str, since: str) -> dict[str, int]:
    """Renovate gate runs completed since `since` (ISO 8601), by tier. Paginated: no run cap."""
    out = gh("api", "--paginate",
             f"repos/{slug}/actions/workflows/{WORKFLOW}/runs?status=completed&per_page=100&created=>={since}",
             "--jq", f'.workflow_runs[] | select(.head_branch | startswith("{BUMP_BRANCH}")) | .id',
             allow_404=True) or ""
    return tally_runs(out.split(), lambda run_id: gate_job(slug, run_id), lambda job: job_log(slug, job),
                      lambda sha8: owed_commit(slug, sha8))


def tally_runs(run_ids: list[str], job_of: Callable[[str], GateJob | None],
               log_of: Callable[[GateJob], str | None],
               owed: Callable[[str], str] | None = None) -> dict[str, int]:
    tally = dict.fromkeys(TIERS, 0)
    for run_id in run_ids:
        tally[run_tier(job_of(run_id), log_of, owed)] += 1
    return tally


def since_iso(now: dt.datetime, hours: int = BUMP_HOURS) -> str:
    return (now - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bump_row(slug: str, kinds: list[str], evidence: dict) -> dict:
    return {"repo": slug, "workflow": "review-gate-bumps", "state": "active", "kinds": kinds,
            "streak": None, "streak_is_floor": False, "last_run_at": None, "last_success_at": None,
            "last_conclusion": None, "overdue_h": None, "evidence": evidence}


def bump_kinds(t: dict[str, int]) -> list[str]:
    """`bump-skip-refused` on any refusal that spent a review; `unqueried` when every run that
    STARTED its gate job had an unreadable log (a renamed job or gone blobs read as clean
    otherwise, #3). `cancelled` runs never had a log, so they neither blind the row nor vouch
    for it: a window of nothing but cancelled runs is clean."""
    # a heal refusal is excused only beside a taken skip: the heal commit hides Renovate's own lock
    kinds = ["bump-skip-refused"] if t["NOT taken"] or (t["refused+heal"] and not t["skipped"]) else []
    started = sum(t.values()) - t["cancelled"]
    return kinds + (["unqueried"] if started and t["unreadable"] == started else [])


def bump_rows(slugs: list[str] | None, now: dt.datetime, owner: str = "*") -> list[dict]:
    """The caller's daily audit rows (that audit is the outside watcher): one per repo with Renovate
    gate runs in the window. An unreadable registry (`slugs` None) is a blind `owner/*` row, never
    zero rows (#7)."""
    if slugs is None:
        return [_bump_row(f"{owner}/*", ["unqueried"], {"error": "repo registry unreadable"})]
    since, rows = since_iso(now), []
    for slug in slugs:
        try:
            t = bump_tally(slug, since)
        except Unqueried as e:
            rows.append(_bump_row(slug, ["unqueried"], {"error": str(e)}))
            continue
        if sum(t.values()):
            rows.append(_bump_row(slug, bump_kinds(t), {"since": since, **t}))
    return rows


def render_bumps(tallies: dict[str, dict[str, int]]) -> str:
    head = ("REPO", "RENOVATE RUNS") + tuple(x.upper() for x in TIERS)
    lines = [head] + [(repo, str(sum(t.values())), *(str(t[x]) for x in TIERS))
                      for repo, t in sorted(tallies.items())]
    widths = [max(len(x[i]) for x in lines) for i in range(len(head))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(x, widths, strict=False)).rstrip() for x in lines)


def bumps(reg: list[str], only: str | None, hours: int) -> int:
    owner, names = _repos(reg, only)
    since = since_iso(dt.datetime.now(dt.UTC), hours)
    with ThreadPoolExecutor(max_workers=4) as pool:
        gated = [n for n, g in zip(names, pool.map(lambda n: has_gate(f"{owner}/{n}"), names), strict=True) if g]
        tallies = dict(zip(gated, pool.map(lambda n: bump_tally(f"{owner}/{n}", since), gated), strict=True))
    print(f"since {since}")
    print(render_bumps(tallies))
    kinds = {k for t in tallies.values() for k in bump_kinds(t)}
    return 2 if "unqueried" in kinds else 1 if kinds else 0


def has_gate(slug: str) -> bool:
    return gh("api", f"repos/{slug}/contents/.github/workflows/{WORKFLOW}", "--jq", ".name",
              allow_404=True) is not None


def row(owner: str, repo: str) -> Row:
    slug = f"{owner}/{repo}"
    gate = has_gate(slug)
    var = gh("api", f"repos/{slug}/actions/variables/{VAR}", "--jq", ".value", allow_404=True)
    names = set((gh("api", f"repos/{slug}/actions/secrets", "--paginate", "--jq",
                    ".secrets[].name") or "").split())
    return Row(repo, gate, (var or "").strip() or "auto (unset)", OAUTH in names, KEY in names,
               last_run(slug) if gate else "-")


def render(rows: list[Row]) -> str:
    head = ("REPO", "MODE", OAUTH, KEY, "WILL USE", "LAST GATE RUN")
    lines = [head]
    for r in sorted((r for r in rows if r.gate), key=lambda r: r.repo):
        lines.append((r.repo, r.mode, "exists" if r.has_oauth else "missing",
                      "exists" if r.has_key else "missing", resolve(r.mode, r.has_oauth, r.has_key), r.last))
    widths = [max(len(x[i]) for x in lines) for i in range(len(head))]
    out = ["  ".join(c.ljust(w) for c, w in zip(x, widths, strict=False)).rstrip() for x in lines]
    none = sorted(r.repo for r in rows if not r.gate)
    out.append(f"no review gate ({len(none)}): {', '.join(none) or '-'}")
    return "\n".join(out)


def _repos(reg: list[str], only: str | None) -> tuple[str, list[str]]:
    """The registry's one owner and its repo NAMES, or just `only` (which must be listed)."""
    owner, names = registry.one_owner(reg)
    if only:
        if only not in names:
            raise registry.RegistryError(f"{only!r} is not in the repo registry")
        names = [only]
    return owner, names


def _rows(owner: str, names: list[str]) -> list[Row]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda n: row(owner, n), names))


def status(reg: list[str], only: str | None) -> int:
    owner, names = _repos(reg, only)
    rows = _rows(owner, names)
    print(render(rows))
    return 1 if any(r.gate and resolve(r.mode, r.has_oauth, r.has_key).startswith("UNARMED") for r in rows) else 0


def set_mode(reg: list[str], mode: str, only: str | None) -> int:
    if mode not in MODES:
        print(f"mode must be one of {MODES}", file=sys.stderr)
        return 2
    owner, names = _repos(reg, only)
    targets = [r.repo for r in _rows(owner, names) if r.gate or only]
    for repo in targets:
        gh("variable", "set", VAR, "--body", mode, "-R", f"{owner}/{repo}")
        print(f"{owner}/{repo}: {VAR}={mode}")
    return status(reg, only)


def selftest() -> int:  # noqa: PLR0915 -- a selftest: one fixture sequence
    fails: list[str] = []
    ran: list[str] = []

    def check(name: str, cond: bool) -> None:
        ran.append(name)
        if not cond:
            fails.append(name)

    check("auto prefers the subscription", resolve("auto (unset)", True, True) == OAUTH)
    check("auto falls back to the key", resolve("auto", False, True) == KEY)
    check("auto with neither is UNARMED naming both", resolve("auto", False, False) == f"UNARMED (needs {OAUTH} or {KEY})")
    check("subscription never falls back", resolve("subscription", False, True) == f"UNARMED (needs {OAUTH})")
    check("api never takes the subscription", resolve("api", True, False) == f"UNARMED (needs {KEY})")
    check("api uses the key", resolve("api", True, True) == KEY)
    check("a bad mode is UNARMED", resolve("Subscription", True, True).startswith("UNARMED (bad mode"))
    m = LOG_RE.search("2026-11-06T14:00:00Z Reviewer: mode=auto credential=CLAUDE_CODE_OAUTH_TOKEN model=claude-sonnet-5-5")
    check("the gate's log line parses to a credential NAME", bool(m) and m.group(2) == OAUTH)
    echo = '##[group]Run echo "Reviewer: mode=$mode credential=$cred_name model=$model"'
    check("the echoed step source is not a credential", LOG_RE.search(echo) is None)
    rows = [Row("app", True, "auto (unset)", True, False, "success CLAUDE_CODE_OAUTH_TOKEN"),
            Row("runner-host", False, "auto (unset)", False, False, "-")]
    text = render(rows)
    check("render shows presence words only", "exists" in text and "missing" in text)
    check("render lists the repos with no gate", text.splitlines()[-1] == "no review gate (1): runner-host")
    check("a gateless repo gets no table row", not any(ln.startswith("runner-host ") for ln in text.splitlines()[:-1]))
    check("the log line is read from the in-repo gate AND the reusable caller's called job, not the aggregate",
          logs_the_credential("review gate") and logs_the_credential("reviewer / review")
          and not logs_the_credential("reviewer / record verdict") and not logs_the_credential("reviewer"))
    skip = "2026-11-11T02:00:00Z Review tier: skipped (version bump only, 2 lines)"
    refused = "Review tier: bump skip NOT taken for renovate[bot] (commit identity/signature or a non-bump diff)"
    reviewed = "Reviewer: mode=auto credential=CLAUDE_CODE_OAUTH_TOKEN model=m"
    check("a taken skip reads skipped", tier_of(skip) == "skipped")
    check("a refused skip that then spent a review reads NOT taken",
          tier_of(refused + "\n" + reviewed) == "NOT taken")
    check("a refused skip with NO review after it (lock-file-only, docs-only pass) does not page",
          tier_of(refused) == "no review")
    # app#3231 run 45921107821, verbatim: a session's dep_closure_baseline.json commit on a Renovate PR
    hand_ref = ("2026-11-27T01:13:24.7945591Z Review tier: bump skip NOT taken for renovate[bot] (commit "
                "identity/signature or a non-bump diff) -- failed lock: non-lockfile foreign commit f1f2f445 "
                "(identity/signature)")
    guarded = refused + " -- failed lock: foreign commit 0a1b2c3d touches a guarded lockfile"
    asked_sha: list[str] = []

    def owed_is(ans: str) -> Callable[[str], str]:
        return lambda sha8: (asked_sha.append(sha8), ans)[1]
    check("a refusal naming a HAND foreign commit that then reviewed is refused+hand (the review was owed)",
          tier_of(hand_ref + "\n" + reviewed, owed_is("hand")) == "refused+hand"
          and tier_of(guarded + "\n" + reviewed, owed_is("hand")) == "refused+hand"
          and asked_sha == ["f1f2f445", "0a1b2c3d"])
    asked_sha.clear()
    # app#3268 run of 2026-11-28T15:54Z, verbatim: the heal ladder's regenerate commit on renovate/ci-kit
    heal_ref = ("2026-11-28T15:55:02.1234567Z Review tier: bump skip NOT taken for renovate[bot] (commit "
                "identity/signature or a non-bump diff) -- failed lock: non-lockfile foreign commit b26f5878 "
                "(identity/signature)")
    check("a refusal naming a HEAL-ladder commit that then reviewed is refused+heal, and does not page",
          tier_of(heal_ref + "\n" + reviewed, owed_is("heal")) == "refused+heal" and asked_sha == ["b26f5878"]
          and bump_kinds({**dict.fromkeys(TIERS, 0), "refused+heal": 2, "refused+hand": 1, "skipped": 1}) == [])
    check("a heal refusal with NO taken skip in the window pages: it may hide a drifted Renovate",
          bump_kinds({**dict.fromkeys(TIERS, 0), "refused+heal": 1}) == ["bump-skip-refused"]
          and bump_kinds({**dict.fromkeys(TIERS, 0), "refused+heal": 1, "skipped+lock": 3}) == ["bump-skip-refused"]
          and bump_kinds({**dict.fromkeys(TIERS, 0), "refused+hand": 1}) == [])
    asked_sha.clear()
    check("the bot's OWN refused commit, an unasked author, and a no-sha refusal still page as NOT taken",
          tier_of(hand_ref + "\n" + reviewed, owed_is("")) == "NOT taken"
          and tier_of(hand_ref + "\n" + reviewed) == "NOT taken"
          and tier_of(refused + " -- failed lock: non-bump diff\n" + reviewed, owed_is("hand")) == "NOT taken"
          and tier_of(refused + " -- failed lock: non-bump diff\n" + reviewed, owed_is("heal")) == "NOT taken"
          and tier_of(hand_ref + "\n" + reviewed, owed_is("bogus")) == "NOT taken"
          and asked_sha == ["f1f2f445", "f1f2f445"])
    check("a hand refusal with no review after it is no review; its step SOURCE never names a sha",
          tier_of(hand_ref, owed_is("hand")) == "no review"
          and tier_of('print(f"Review tier: bump skip NOT taken for {author} (x)" f" -- failed lock: {failed}")\n'
                      + reviewed, owed_is("hand")) == "reviewed")
    heal_email = HEAL_BOT[1]
    check("owed_kind: heal needs BOTH halves of the heal bot AND a heal(<tier>) subject",
          owed_kind(heal_email, "github-actions[bot]", "heal(regen): regenerate") == "heal"
          and owed_kind(heal_email, "github-actions[bot]", "heal(red): fix the lock") == "heal"
          and owed_kind(heal_email, "github-actions[bot]", "chore: regenerate") == ""
          and owed_kind(heal_email, "github-actions[bot]", "Merge 0a1b2c3d4e5f into renovate/x (heal: conflict)") == ""
          and owed_kind(heal_email, "github-actions[bot]", "x heal(regen): y") == ""
          and owed_kind(heal_email, "", "heal(regen): regenerate") == ""
          and owed_kind("99+other[bot]@users.noreply.github.com", "github-actions[bot]", "heal(regen): r") == ""
          and owed_kind(BOT_EMAIL, "renovate[bot]", "heal(regen): regenerate") == ""
          and owed_kind("person@example.com", "zer0bscured", "heal(regen): regenerate") == "hand")
    global gh
    # the gh shapes measured 11-27: a person's commit; Renovate's; a DRIFTED Renovate email (any
    # App noreply), an App login with a personal-looking email; a gone sha is HTTP 422, not 404.
    # 11-29: the heal ladder's commit (td b26f5878, measured), and the same identity on another subject
    answers = {"f1f2f445": "person@example.com\tzer0bscured\tchore: refreeze\n",
               "11111111": BOT_EMAIL + "\trenovate[bot]\tchore(deps): update x\n",
               "44444444": "99+renovate[bot]@users.noreply.github.com\t\t\n", "55555555": "bot@example.com\tx[bot]\t\n",
               "33333333": "\t\t\n", "66666666": None,
               "b26f5878": heal_email + "\tgithub-actions[bot]\theal(regen): regenerate\n",
               "88888888": heal_email + "\tgithub-actions[bot]\tci: bump the pin\n"}

    jqs: list[str] = []

    def fake_gh(*a: str, allow_404: bool = False) -> str | None:
        sha = a[1].rsplit("/", 1)[1]
        jqs.append(a[3])
        if sha == "deadbeef":
            raise Unqueried("gh api repos/o/r/commits/deadbeef: gh: No commit found for SHA: deadbeef (HTTP 422)")
        if sha == "77777777":
            raise Unqueried("gh api repos/o/r/commits/77777777: HTTP 502")
        return answers[sha]
    real_gh, gh = gh, fake_gh

    def blind(sha: str) -> bool:
        try:
            owed_commit("o/r", sha)
        except Unqueried:
            return True
        return False
    try:
        check("owed_commit: a person's commit is hand and the heal ladder's is heal; Renovate, a drifted bot "
              "email, a bot login, the heal bot on another subject, an empty answer, a 404 and a 422 gone "
              "sha are neither; a 502 is could-not-look",
              owed_commit("o/r", "f1f2f445") == "hand" and owed_commit("o/r", "b26f5878") == "heal"
              and all(owed_commit("o/r", s) == "" for s in
                      ("11111111", "44444444", "55555555", "33333333", "66666666", "deadbeef", "88888888"))
              and blind("77777777"))
        # fake_gh answers canned rows, so it cannot see a jq that stopped asking for a field
        check("owed_commit asks the commits API for the author email, the login AND the subject line",
              bool(jqs) and all(f in q for q in jqs for f in (".commit.author.email", ".author.login",
                                                                 ".commit.message")))
    finally:
        gh = real_gh
    # gh() over a scripted runner, BOTH directions: a read rides one 502; a write never repeats
    calls: list[list[str]] = []

    def blink_once(argv: list[str]) -> tuple[int, str, str]:
        calls.append(argv)
        return (1, "", "gh: Server Error (HTTP 502)") if len(calls) == 1 else (0, "ok", "")
    real_once, real_sleep = _gh_once, gh_net.SLEEP
    globals()["_gh_once"], gh_net.SLEEP = blink_once, (lambda s: None)
    try:
        try:
            got_read = gh("api", "--paginate", "repos/o/r/actions/runs")
        except Unqueried:
            got_read = None
        n_read, calls[:] = len(calls), []
        try:
            gh("variable", "set", VAR, "--body", "auto", "-R", "o/r")
            wrote = "landed"
        except Unqueried:
            wrote = "refused once"
    finally:
        globals()["_gh_once"], gh_net.SLEEP = real_once, real_sleep
    check("gh: a read rides one GitHub 502 (retried, answered); a write that 502s is NOT retried",
          got_read == "ok" and n_read == 2 and wrote == "refused once" and len(calls) == 1)
    check("a plain review reads reviewed; a read log with no gate line reads no review; None is unreadable",
          tier_of(reviewed) == "reviewed" and tier_of("") == "no review" and tier_of(None) == "unreadable")
    check("the skip line's step SOURCE is not a skip",
          tier_of('print(f"Review tier: skipped (version bump only, {len(bumps)} lines)")') == "no review")
    check("the refusal line's step SOURCE is not a refusal",
          tier_of('print(f"Review tier: bump skip NOT taken for {author} (x)")\n' + reviewed) == "reviewed")

    jobs = "\n".join(("7\tcancelled\t0\treviewer / review", "8\tfailure\t3\treview gate"))
    never, late = parse_gate_job(jobs), parse_gate_job(jobs.replace("\t0\t", "\t24\t"))
    asked: list[str] = []

    def read(text: str | None) -> Callable[[GateJob], str | None]:
        return lambda job: (asked.append(job.job_id), text)[1]

    check("the gate job is the called review job, not the aggregate that follows it",
          never == GateJob("7", False) and late == GateJob("7", True)
          and parse_gate_job("8\tfailure\t3\treview gate") == GateJob("8", True)
          and parse_gate_job("9\tsuccess\t4\tlint") is None and parse_gate_job("") is None)
    agg = "8\tfailure\t3\treview gate"
    check("the aggregate listed FIRST still loses to the called job",
          parse_gate_job(agg + "\n7\tsuccess\t24\treviewer / review\n") == GateJob("7", True))
    check("a renamed called job is unreadable: the aggregate never stands in for it",
          parse_gate_job(agg + "\n7\tsuccess\t24\treviewer / check") is None
          and parse_gate_job("7\tsuccess\t2\treviewer / record verdict\n" + agg) is None)
    check("only CANCELLED with zero steps is never-started: failure, skipped and null at zero steps are read",
          all(parse_gate_job(f"5\t{c}\t0\treview gate") == GateJob("5", True)
              for c in ("failure", "skipped", "null", "success"))
          and parse_gate_job("5\tcancelled\t1\treview gate") == GateJob("5", True)
          and parse_gate_job("5\tcancelled\t0\treview gate") == GateJob("5", False))

    def unqueried(text: str) -> bool:
        try:
            parse_gate_job(text)
        except Unqueried:
            return True
        return False
    check("a jobs line that is not four fields is could-not-look, never a crash or a guess",
          unqueried("7\tcancelled\treviewer / review") and unqueried("garbage")
          and not unqueried("\n7\tsuccess\t3\treview gate\r\n\n"))
    canned = {"1": never, "2": late, "3": None}
    check("the tally asks each run's job, then its log only when it started",
          tally_runs(["1", "2", "3"], canned.get, read(skip)) ==
          {**dict.fromkeys(TIERS, 0), "cancelled": 1, "skipped": 1, "unreadable": 1})
    asked.clear()
    check("the tally counts an owed refusal under its own column, hand and heal apart",
          tally_runs(["2"], canned.get, read(heal_ref + "\n" + reviewed), owed_is("heal"))["refused+heal"] == 1
          and tally_runs(["2"], canned.get, read(hand_ref + "\n" + reviewed), owed_is("hand"))["refused+hand"] == 1)
    asked.clear()
    asked_sha.clear()
    accepted = "Review tier: lockfile-only commits by another author accepted: 0a1b2c3d, 4e5f6a7b"
    check("a skip that accepted another author's lockfile commit is counted apart",
          tier_of(accepted + "\n" + skip) == "skipped+lock" and tier_of(accepted) == "no review"
          and tier_of('print(f"Review tier: lockfile-only commits by another author accepted: {x}")\n' + skip)
          == "skipped")
    check("a job cancelled before it started is cancelled, and its log is never asked for",
          run_tier(never, read(None)) == "cancelled" and asked == [])
    check("a job cancelled AFTER it started is read: a review it spent still counts",
          run_tier(late, read(refused + "\n" + reviewed)) == "NOT taken" and asked == ["7"])
    check("a started job with no log, and a run with no gate job, are unreadable",
          run_tier(late, read(None)) == "unreadable" and run_tier(None, read(skip)) == "unreadable")

    def tl(**kw: int) -> dict[str, int]:
        return {**dict.fromkeys(TIERS, 0), **kw}
    t = render_bumps({"app": tl(skipped=3, reviewed=2, **{"NOT taken": 1})})
    row1 = dict(zip(("repo", "runs", *TIERS), t.splitlines()[1].split(), strict=False))
    check("the bumps table totals the runs, each count under its own tier",
          (row1["repo"], row1["runs"], row1["skipped"], row1["NOT taken"], row1["reviewed"]) ==
          ("app", "6", "3", "1", "2"))
    check("all-unreadable is blind, some-unreadable is not, none is clean",
          bump_kinds(tl(unreadable=2)) == ["unqueried"] and bump_kinds(tl(unreadable=1, skipped=1)) == []
          and bump_kinds(tl()) == [])
    check("cancelled runs neither blind a row nor hide a blind one, and a refusal beside them pages",
          bump_kinds(tl(cancelled=5)) == [] and bump_kinds(tl(cancelled=5, skipped=1)) == []
          and bump_kinds(tl(cancelled=5, unreadable=1)) == ["unqueried"]
          and bump_kinds(tl(cancelled=5, **{"NOT taken": 1})) == ["bump-skip-refused"])
    global bump_tally
    real, fake = bump_tally, {"a/refused": tl(skipped=1, **{"NOT taken": 1}), "a/clean": tl(skipped=2),
                              "a/none": tl()}
    seen: list[str] = []

    def tally(slug: str, since: str) -> dict[str, int]:
        seen.append(since)
        if slug == "a/blind":
            raise Unqueried("gh api: HTTP 502")
        return fake[slug]
    bump_tally = tally
    now = dt.datetime(2026, 11, 11, 12, 0, tzinfo=dt.UTC)
    try:
        got = {r["repo"]: r["kinds"] for r in bump_rows(["a/refused", "a/clean", "a/none", "a/blind"], now)}
        blind = bump_rows(None, now)
    finally:
        bump_tally = real
    check("bump_rows: a refusal pages, a clean repo is ok, a repo with no Renovate runs has no row, "
          "a blind repo is unqueried", got == {"a/refused": ["bump-skip-refused"], "a/clean": [],
                                                "a/blind": ["unqueried"]})
    check("the window is 48h of TIME, twice the daily audit", set(seen) == {"2026-11-09T12:00:00Z"})
    check("an unreadable registry is a blind row, never zero rows",
          [r["kinds"] for r in blind] == [["unqueried"]])
    import contextlib
    import io
    import tempfile
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
        bare = Path(d) / "bare.txt"
        bare.write_text("app\n", encoding="utf-8")
        check("a command with no --repos-file is exit 2 (never an empty clean table)", main(["status"]) == 2)
        check("a bare NAME with no --owner is exit 2", main(["bumps", "--repos-file", str(bare)]) == 2)
        check("a --repo outside the registry is exit 2",
              main(["status", "--repos-file", str(bare), "--owner", "acme", "--repo", "other"]) == 2)
        check("an empty --repo is exit 2, never every repo",
              main(["set", "api", "--repos-file", str(bare), "--owner", "acme", "--repo"]) == 2
              and main(["status", "--repo", "", "--repos-file", str(bare), "--owner", "acme"]) == 2)
        check("_repos reads one owner's names", _repos(["acme/app", "acme/lib"], None) == ("acme", ["app", "lib"]))
    for f in fails:
        print(f"FAIL {f}")
    print(f"review_gate_auth selftest: {len(ran) - len(fails)}/{len(ran)} passed")
    return 1 if fails else 0


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    only, reg_args = None, {}
    for flag in ("--owner", "--repos-file"):
        if flag in argv:
            i = argv.index(flag)
            reg_args[flag] = argv[i + 1] if i + 1 < len(argv) else ""
            argv = argv[:i] + argv[i + 2:]
    if "--repo" in argv:
        i = argv.index("--repo")
        only = argv[i + 1] if i + 1 < len(argv) else ""
        if not only or only.startswith("--"):  # an empty --repo is bad arguments, never "every repo"
            print("--repo takes one repo NAME from the registry", file=sys.stderr)
            return 2
        argv = argv[:i] + argv[i + 2:]
    hours = BUMP_HOURS
    if "--hours" in argv:
        i = argv.index("--hours")
        nxt = argv[i + 1] if i + 1 < len(argv) else ""
        if not nxt.isdigit() or not 1 <= int(nxt) <= 24 * 90:
            print("--hours takes 1..2160 (Actions keeps logs 90 days)", file=sys.stderr)
            return 2
        hours, argv = int(nxt), argv[:i] + argv[i + 2:]
    try:
        if argv[:1] in (["bumps"], ["status"], ["set"]):
            if "--repos-file" not in reg_args:
                raise registry.RegistryError("no repo registry: pass --repos-file FILE (one repo a line, see "
                                             "ci_kit.ghplane.registry)")
            reg = registry.read(reg_args["--repos-file"], reg_args.get("--owner"))
        if argv[:1] == ["bumps"] and len(argv) == 1:
            return bumps(reg, only, hours)
        if argv[:1] == ["status"] and len(argv) == 1:
            return status(reg, only)
        if argv[:1] == ["set"] and len(argv) == 2:
            return set_mode(reg, argv[1], only)
    except (Unqueried, registry.RegistryError) as e:
        print(f"UNCHECKED: {e}", file=sys.stderr)
        return 2
    print(__doc__.split("Usage:")[1].split("Exit 2")[0].rstrip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
