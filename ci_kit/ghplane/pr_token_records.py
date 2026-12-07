"""PR-automation token records -- the `pr-token:` line ci-kit's token jobs print, and nothing read.

WHY THIS EXISTS, 2026-11-15. ci-kit v1.37.0 made every PR-automation token job (pr-autoupdate,
merge-train, ci-green, pr-heal's claim/push/report) mint a GitHub App token, fall back to the PAT,
and print ONE record of which it used -- as a `::notice` (or `::warning`/`::error`) titled
`pr-token` and in the step summary. The estate flips repos from `pat` to `app` one at a time, and
two of the record's states fail OPEN: `app=failed` in pat mode (the canary: the App key or its
installation is broken in that repo, a ::warning on a GREEN run, so the flip would break it) and
`reason=identity-unreadable` / `decide-crashed`. A warning on a green run is read by nobody. This
module reads every record and turns those into audit rows (workflow "pr-token"; the row shape of a
CI-schedule audit), exit 1 / 2 like every other row there.

THE CONTRACT -- and its reader -- are ci-kit's, not this file's (2026-11-28, ci-kit v1.53.0): the
record is written by `ci_kit.pr_token.line()` and read back by the same module's `parse()`,
`classify()`, `records_in_log()` and `records_in_annotations()` -- the same package as this reader,
so the two are always one version. The parse is STRICT: an unknown key, a missing or duplicated key, an
empty value, or a source / app / reason outside the pinned version's sets is a RecordError -- an
"unparseable record" finding, never a skip. That is why no contract re-read is needed (the old
`contract_drift()` read ci-kit's default branch by ast): a record a NEWER ci-kit writes with a
reason this reader does not know is refused the first time it is seen, and the fix is to
bump the consumer's ci-kit pin. Producer and reader can no longer disagree about a grammar they share one copy of.

WHERE THE LINE IS READ: the check run's ANNOTATIONS (`/check-runs/{job}/annotations`, title
`pr-token`). Not the raw log first: the runner echoes the composite's own shell script into the
log, and that script holds `rec="pr-token: source=none mode=${mode:-pat} reason=decide-crashed ..."`
-- a log grep reads a template as a decide-crashed record (app run 43749715479, line 86).
The LOG is the second witness only, read when a token job has NO record annotation, and only a
line anchored on `##[notice|warning|error]pr-token:` counts there; any line containing `${` is a
template and is rejected wherever it appears.

WHICH JOBS: discovered, not listed. A workflow is a token workflow when a step `uses:` ci-kit's
`.github/actions/pr-token` action, or when a job calls (transitively) a workflow that does, read
from every registry repo's default branch (secret_wiring's tree reader, shared with it through
memo_graphql so each tree is read once per audit). THE UNIT OF COVERAGE IS (repo, workflow, token
job): app's pr-autoupdate.yml runs ci-kit's `update armed PRs` AND, through pr-heal, its
claim/push/report jobs; merge-train.yml is a second workflow. One read job never hides another.

THE WALK asks GitHub for what it wants (reviewer 515 round 3): one page of JOBS_CAP runs per
non-skipped conclusion (`status=success|failure|cancelled|timed_out`, `created>=` the last read less
WALK_OVERLAP_H; the first read looks back one bound from first seen), merged newest first. Skipped
runs are only ever COUNTED (app merge-train.yml: ~625 runs a day, mostly skipped). The walk
stops when every expected token job is decided or JOBS_CAP jobs calls are spent: a job not reached
keeps its carried verdict or is "never run since first seen" -- it never forces a deeper walk.
A HELD window still makes progress (2026-11-27): runs an earlier audit read that started no token
job are carried per workflow (`clear`, keyed id:attempt, pruned to the window) and not read again,
so the next audit's calls reach further back until `unread` is 0 (read_workflow).
EACH REPO IS READ ON ITS OWN THREAD (2026-11-28, WORKERS; the trees too): serial, the 19 repos
took 260 s of the audit's 480 s budget (281 gh calls), so a busy day's deeper walks would not fit.
A repo's read touches only its own slice of the carried state (_part / _merge), rows stay in order.
A failure mid-walk keeps what was decided and advances walked_to to the newest run read. The
newest STARTED run of each token job decides it (job_verdict); a run that failed with no job, and
runs of a conclusion the API cannot filter (`startup_failure`), are no-record findings. Each
verdict is CARRIED in the state file while younger than its workflow's bound; a job the workflow
no longer runs is dropped; a timestamp in the future is a state error, walked again.

THE BOUND is per workflow, from its cadence (bound_h -- a due-window wider than the cadence that
samples it): the widest gap of its crons' firings (croniter) plus a day, never under 48h; an
unreadable schedule is a finding at 48h; event-only EVENT_MAX_H. A workflow
whose newest record is older is `stale` (a finding); one never read is `pending` until the bound
has passed since it was FIRST SEEN (a repo onboarded later is not instantly late).

FINDINGS, one row per repo with any (kinds are the text the brief prints):
  canary        app=failed -- the App mint failed (in pat mode the PAT still acted, green run).
  failed        reason in the failure class (mode-invalid, scope-invalid, mint-failed,
                identity-unreadable, decide-crashed) or a reason ci-kit's set does not hold.
  fallback      mode is app/app-required and the source is not the App (asked, did not get it).
  no-record     a token step RAN and neither its annotations nor its log hold a record line; or a
                token job STARTED and died before its token step (ci-kit run 43749593043: Set up
                job could not resolve pr-token@v1).
  cancelled     a token step cancelled mid-run: which token acted is unknown (its own kind).
  unparseable   a record line that breaks the grammar.
  stale         a token workflow whose newest record is past its cadence bound, or never read
                that long after it was first seen. NOT for an IDLE repo (2026-11-23): an
                event-only token workflow past EVENT_MAX_H whose repo ran NO workflow at all since
                that newest record had no event to use the token -- coverage `idle`, no finding
                (plugins, vault-api: a quiet week read as a broken token). One run of ANY
                workflow since then and it is `stale` again: the token was due and nothing read it.
                NOR for a STOOD-DOWN one (2026-12-04): every run of THIS workflow in the window
                SKIPPED (Mergify repos skip pr-autoupdate / merge-train on every firing), so no
                job started and no token was used -- coverage `idle`, no finding.
                NOR for an UNUSED one (2026-11-23): its workflow RAN green and its token job was
                skipped -- the job's own `if:` (relock's push when uv.lock was already fresh) or its
                token step's -- so the token was not needed; coverage `unused`, no finding. Only a
                run that concluded `success` says so, only when the walk left NO run unread (one
                skipped job says nothing of an unread run where it ran), and a live real record
                always wins over it. An unused job is still listed `unexercised`.
  unqueried     exit 2, DID NOT LOOK: a tree, run, job, annotation or log read failed; GitHub
                returned no run at all; a token job ran steps and none is a known token step
                (renamed); and on the summary row an empty registry, a discovery that found no
                caller, or the audit's wall-clock budget spent
                (Budget; the status is still written). The repo's summary entry says `blind`.
Not findings: `app=absent` in pat mode (the caller passes no key yet: app today), and
`login=unknown` OUTSIDE the identity scopes, which ci-kit itself only warns about (its record
says so, and no tool in that job trusts a marker with it).

THE STATE per repo carries the CANARY: `pat` (the PAT acts, the App never tried: app=absent),
`pat+canary` (the App token minted beside it), `pat+canary-FAILED`, `app`, `mixed`, `pending`,
`blind`. THIS AUDIT IS A CANARY, NEVER A PROOF (reviewer 515 round 4): it samples, caps, carries
verdicts, and says what it did not read (`unread_runs`; a job it did not find under the cap is
"not looked for", never "never run"). It never says READY. Whether ONE repo may flip its token
source is ci_kit.ghplane.pr_token_gate's question: it reads no carried verdict and judges every run
in a stated window.

THE CARRIED STATE lives in its OWN file (the caller's path, load_state): per job verdicts,
per workflow first_seen/walked_to, per repo last known state, and named changes (kept
CHANGE_KEEP_H so the logon catch-up's second run cannot erase one). Every audit that could not
look (gh unauthenticated, registry unreadable, gather crashed) leaves it untouched; the caller
writes it atomically (ci-kit ghplane.hosted_spend.save_json: temp + os.replace), so pat -> (blind) -> app is a change.

THE SUMMARY ROW (repo "OWNER/*", no kinds unless it could not look or its state file was unreadable)
carries `sources`, `changed`, `coverage` ({workflows, read, unread: {"<repo>/<wf>": state}} -- the
unread ones NAMED), per-repo `detail` and the one-line `summary`. A consumer's brief line should
speak on a finding, a change, or while any token workflow is unread -- never "12 repos pat" on a
healthy day.

Libraries checked (2026-11-15): actionlint / zizmor read workflow files, not run annotations; the
GitHub CLI has no annotation reader (`gh run view` prints them for one run, unparsed). gh api +
PyYAML (secret_wiring's tree reader) are the integration; the record parser is ci-kit's
(ci_kit.pr_token, 2026-11-28). What is here is the walk, coverage and state.
"""
from __future__ import annotations

import copy
import datetime as dt
import functools
import json
import pathlib
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

from ci_kit import pr_token  # the record grammar: written by ci_kit.pr_token.line(), read here
from ci_kit.ghplane import secret_wiring  # the workflow-tree reader

WORKFLOW = "pr-token"
KIT = "mjdevaccount/ci-kit"  # ci-kit itself: where the token reusables and the pr-token action live
# ci-kit v1.37.0 (ci-kit#103) merged: a run created before this cannot carry a record, so a
# workflow whose newest run predates it is PENDING (coverage), never "no record".
CONTRACT_SINCE = "2026-11-15T18:56:44Z"
EVENT_MAX_H = 7 * 24   # an event-only token workflow with no record this long is stale (no cron to derive from)
CHANGE_KEEP_H = 48     # a named source change survives the logon catch-up's re-runs this long
WALK_OVERLAP_H = 6     # re-read behind the last read: a run created earlier, completed later
JOBS_CAP = 12          # jobs calls per workflow walk: the newest non-skipped runs, then stop
LOOKUP_CAP = 3         # ... then this many more per token job still undecided (aimed by trigger)
WORKERS = 6           # repos read in parallel, each its own gh subprocesses (pr_token_gate reads runs on 8)
CONCLUSIONS = ("success", "failure", "cancelled", "timed_out")  # the runs API filters ONE per call
FUTURE_SKEW_MIN = 10   # a state timestamp later than now + this is a state error
CRON_HORIZON_D = 400   # croniter samples a year and a bit: a yearly cron's gap is seen
CRON_MAX_FIRES = 6000  # ... but never more firings than this (an every-minute cron's gap is known early)
APP_KEY = "app-private-key"  # the secret a caller passes so the token step can mint the App token
#: the names a caller may pass the key under: the canonical one, and the deprecated alias v1 still reads
APP_KEYS = frozenset({APP_KEY.upper(), pr_token.DEPRECATED["DEPRECATED_PRIVATE_KEY"][0].upper()})

_ACTION = re.compile(r"(?:^|/)\.github/actions/pr-token(?:@\S+)?$")
_CALL = re.compile(r"^([\w.-]+)/([\w.-]+)/\.github/workflows/([\w.-]+\.ya?ml)@\S+$")

Run = Callable[..., "tuple[int, str]"]
Blind = secret_wiring.Blind


# ── the record (parsed and classified by ci_kit.pr_token) ─────────────────────────────────────
def judge_job(slug: str, where: str, records: list[str]) -> tuple[list[str], list[dict]]:
    """A token job that RAN -> (findings, parsed records). Pure. No record = a finding."""
    if not records:
        return [f"{where}: the token step ran and printed NO pr-token record (annotations and log) - "
                "did not say which token acted"], []
    K = pr_token
    f, ok = [], []
    for text in records:
        try:
            rec = K.parse(text)
        except K.RecordError as e:
            f.append(f"{where}: unparseable record ({e}): {text[:160]}")
            continue
        ok.append(rec.asdict())
        f += [f"{where}: {x}" for x in K.classify(rec, slug)]
    return f, ok


# ── discovery ────────────────────────────────────────────────────────────────────────────────
class Discovery(NamedTuple):
    """token_workflows()'s answer. callers: {slug: {caller workflow: the token JOB names it runs}};
    unresolved: {slug: {caller workflow: [callee it reaches whose tree was NOT read]}} -- a token
    job may hide there, so that caller is did-not-look, never "not a token workflow";
    wiring: {slug: {caller workflow: [a job on its path to a token job that does not pass the App
    key]}}, each {repo, file, job, callee}."""
    callers: dict[str, dict[str, set[str]]]
    step_names: set[str]
    job_names: set[str]
    unresolved: dict[str, dict[str, list[str]]]
    wiring: dict[str, dict[str, list[dict]]]


def _callee(slug: str, uses: str) -> tuple[str, str] | None:
    if uses.startswith("./.github/workflows/"):
        return slug.lower(), uses.rsplit("/", 1)[-1].split("@")[0]
    if (m := _CALL.match(uses)):
        return f"{m.group(1)}/{m.group(2)}".lower(), m.group(3)
    return None


def _passes_key(job: dict) -> bool:
    sec = job.get("secrets")
    return sec == "inherit" or (isinstance(sec, dict) and any(str(k).upper() in APP_KEYS for k in sec))


def _close(direct: dict, calls: dict) -> dict:
    """Propagate each file's own set to every file that calls it (transitively). Pure."""
    out = {k: set(v) for k, v in direct.items()}
    grew = True
    while grew:
        grew = False
        for key, callees in calls.items():
            for c in callees:
                extra = out.get(c, set()) - out[key]
                if extra:
                    out[key] |= extra
                    grew = True
    return out


def token_workflows(trees: dict[str, dict[str, dict]]) -> Discovery:
    """Which workflows run a pr-token job, which job, and what could not be followed. Pure.

    Base: a job with a step using the pr-token action (its name, or its id, is the token job name).
    Closed over job-level `uses:` calls (cross-repo and `./`), so app's pr-autoupdate.yml
    runs ci-kit's `update armed PRs` AND -- through its `heal` job -- pr-heal's claim/push/report.
    A call into an owner `trees` holds a repo of (ci-kit's own, the registry's) whose tree is not in
    `trees` (or a file it lacks) is UNRESOLVED and
    propagates the same way: a caller reaching ci-kit through a third repo's wrapper must never
    read as "no token job" because the wrapper was not loaded (reviewer 515 R3-2). Only files
    GitHub can trigger on their own are callers."""
    names: set[str] = set()
    own: dict[tuple[str, str], set[str]] = {}
    calls: dict[tuple[str, str], set[tuple[str, str]]] = {}
    missing: dict[tuple[str, str], set[str]] = {}
    edges: dict[tuple[str, str], list[tuple[str, dict, tuple[str, str], str]]] = {}
    known = {(s.lower(), f) for s, docs in trees.items() for f in docs}
    owners = {s.split("/")[0].lower() for s in trees}  # the owners whose trees were read
    for slug, docs in trees.items():
        for fname, doc in docs.items():
            key = (slug.lower(), fname)
            calls[key], own[key], missing[key], edges[key] = set(), set(), set(), []
            for jid, job in (doc.get("jobs") or {}).items() if isinstance(doc.get("jobs"), dict) else []:
                if not isinstance(job, dict):
                    continue
                uses = job.get("uses")
                if isinstance(uses, str) and (c := _callee(slug, uses)):
                    if c in known:
                        calls[key].add(c)
                        edges[key].append((str(jid), job, c, uses))
                    elif c[0].split("/")[0] in owners:
                        missing[key].add(f"{c[0]}/{c[1]}")
                for step in job.get("steps") or []:
                    if isinstance(step, dict) and isinstance(step.get("uses"), str) and _ACTION.search(step["uses"]):
                        own[key].add(str(job.get("name") or jid))
                        names.add(str(step.get("name") or f"Run {step['uses']}"))
    jobs_of = _close(own, calls)
    unres_of = _close(missing, calls)
    bad: dict[tuple[str, str], set[tuple]] = {
        key: {(key[0], key[1], jid, uses) for jid, job, c, uses in es if jobs_of.get(c) and not _passes_key(job)}
        for key, es in edges.items()}
    wiring_of = _close(bad, calls)
    callers: dict[str, dict[str, set[str]]] = {}
    unresolved: dict[str, dict[str, list[str]]] = {}
    wiring: dict[str, dict[str, list[dict]]] = {}
    for slug, docs in trees.items():
        for fname, doc in docs.items():
            key = (slug.lower(), fname)
            if not set(secret_wiring.triggers(doc)) - {"workflow_call"}:
                continue
            if unres_of[key]:
                unresolved.setdefault(slug, {})[fname] = sorted(unres_of[key])
            if jobs_of[key]:
                callers.setdefault(slug, {})[fname] = jobs_of[key]
                wiring.setdefault(slug, {})[fname] = [
                    {"repo": r, "file": f, "job": j, "callee": u} for r, f, j, u in sorted(wiring_of[key])]
    return Discovery(callers, names, set().union(*own.values()) if own else set(), unresolved, wiring)


_SETUP, _FRAME = "Set up job", ("Set up job", "Complete job")
_RAN = ("success", "failure")


def job_verdict(job: dict, step_names: set[str], job_names: set[str]) -> tuple[str, str] | None:
    """One job of a token workflow's run -> (verdict, token job name) or None. Pure.

    None          not a token job, never started (skipped / cancelled while queued), or a green
                  job whose token step its own `if:` skipped (no token was needed).
    ran           its token step ran (success or failure): it MUST hold a record.
    cancelled     cancelled mid-run before or during its token step: which token acted is unknown.
    died          it started and never reached its token step -- `Set up job` failed (ci-kit run
                  43749593043: "Can't find 'action.yml' ... pr-token@v1") or an earlier step did.
    unrecognised  a token-NAMED job ran steps and none carries a known token step name: renamed
                  (callers run @v1, the names come from ci-kit's default branch) -- did-not-look."""
    if not isinstance(job, dict) or job.get("conclusion") == "skipped":
        return None
    steps = [s for s in job.get("steps") or [] if isinstance(s, dict)]
    name = str(job.get("name") or "")
    key = next((n for n in sorted(job_names, key=len, reverse=True) if name == n or name.endswith(" / " + n)), None)
    tok = [s for s in steps if s.get("name") in step_names]
    if any(s.get("conclusion") in _RAN for s in tok):
        return "ran", key or name
    if any(s.get("conclusion") == "cancelled" for s in tok):
        return "cancelled", key or name
    if not any(s.get("name") == _SETUP and s.get("conclusion") not in (None, "skipped") for s in steps):
        return None
    concl = job.get("conclusion")
    if tok:  # listed and never ran
        if concl == "success":
            return None
        return ("cancelled" if concl == "cancelled" else "died"), key or name
    if key is None:
        return None
    if any(s.get("name") not in _FRAME and s.get("conclusion") not in (None, "skipped") for s in steps):
        return "unrecognised", key
    return ("cancelled" if concl == "cancelled" else "died"), key


def job_unused(job: dict, step_names: set[str], job_names: set[str], run_concl: str | None) -> str | None:
    """A token job that a GREEN run reached and did not need -> its name, else None. Pure.

    Two shapes, both only in a run that concluded `success` (a failed run's skipped job may have
    been skipped by the failure, not by need): the job itself `skipped` (relock's `push` job when
    uv.lock was already fresh -- app, ledger 2026-11-23: green relock runs for 8d, no
    record, read as stale), or a green job whose every token step was skipped by its own `if:`."""
    if run_concl != "success" or not isinstance(job, dict):
        return None
    name = str(job.get("name") or "")
    key = next((n for n in sorted(job_names, key=len, reverse=True) if name == n or name.endswith(" / " + n)), None)
    if key is None:
        return None
    if job.get("conclusion") == "skipped":
        return key
    tok = [s for s in job.get("steps") or [] if isinstance(s, dict) and s.get("name") in step_names]
    if job.get("conclusion") == "success" and tok and all(s.get("conclusion") in (None, "skipped") for s in tok):
        return key
    return None


@functools.lru_cache(maxsize=256)
def cron_gap_h(exprs: tuple[str, ...]) -> tuple[float | None, str | None]:
    """The WIDEST gap, in hours, between consecutive firings of the union of these GitHub crons
    over a year (croniter, UTC like GitHub), or (None, why). Every expression must be exactly five
    fields and parse; one that does not is named, never skipped into a longer bound."""
    try:
        from croniter import croniter
    except ImportError:
        return None, "croniter is not installed (ci-kit[ghplane])"
    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    end = base + dt.timedelta(days=CRON_HORIZON_D)
    fires: set[dt.datetime] = set()
    cut = end  # the union is only known up to the EARLIEST point any expression stopped sampling
    for e in exprs:
        if len(e.split()) != 5:
            return None, f"cron {e!r} is not five fields"
        try:
            it = croniter(e, base)
            last = None
            for _ in range(CRON_MAX_FIRES):
                t = it.get_next(dt.datetime)
                if t > end:
                    last = None
                    break
                fires.add(t)
                last = t
            if last is not None:  # CRON_MAX_FIRES ran out before `end`: this one is sampled to `last`
                cut = min(cut, last)
        except (ValueError, KeyError, TypeError) as err:
            return None, f"cron {e!r} does not parse: {err}"
    # reviewer 515 R4-7: past an every-5-minutes cron's 6000th firing (~21 days) a union read on
    # to a year sees only the weekly one -- `*/5 * * * *` + `0 9 * * 1` read as 192h, not 48h
    ts = sorted(t for t in fires if t <= cut)
    if not ts:
        return None, "no cron fires within a year"
    span = max([(b - a).total_seconds() / 3600 for a, b in zip(ts, ts[1:], strict=False)] + [(ts[0] - base).total_seconds() / 3600])
    return span, None


def bound_h(doc: dict) -> tuple[int, str | None]:
    """(hours a workflow's newest record may age before that is a finding, problem). A due-window
    wider than the cadence that samples it: the widest gap between the union of its crons'
    firings plus a day, never under 48h; event-only -> EVENT_MAX_H. A `schedule` that yields no
    parseable cron is a PROBLEM (a finding) with the 48h bound -- never the longer one (R3-6:
    `0 0 */2 * *` read as monthly was 768h)."""
    trig = secret_wiring.triggers(doc)
    if "schedule" not in trig:
        return EVENT_MAX_H, None
    sched = trig.get("schedule")
    crons = [str(x.get("cron")) for x in sched if isinstance(x, dict) and x.get("cron")] if isinstance(sched, list) else []
    if not crons:
        return 48, f"its `schedule` holds no cron this reader can read ({str(sched)[:80]}) - bound 48h"
    gap, why = cron_gap_h(tuple(crons))
    if gap is None:
        return 48, f"{why} - bound 48h"
    return max(48, int(gap + 24 + 0.999)), None


# ── the summary ──────────────────────────────────────────────────────────────────────────────
def summarize_sources(state: dict[str, str]) -> str:
    """{slug: 'pat' | 'pat+canary' | 'app' | 'mixed' | 'pending' | 'blind' ...} -> one line. Pure.
    The majority bucket is counted; every other names its repos, so a flip is visible."""
    buckets: dict[str, list[str]] = {}
    for slug, v in sorted(state.items()):
        buckets.setdefault(v, []).append(slug.split("/")[-1])
    if not buckets:
        return "no repo runs a pr-token job"
    big = max(buckets, key=lambda b: (len(buckets[b]), b == "pat"))
    parts = [f"{len(buckets[big])} repos {big}"]
    parts += [f"{len(v)} {b} ({', '.join(v)})" for b, v in sorted(buckets.items()) if b != big]
    return ", ".join(parts)


def label(r: dict) -> str:
    """One record's state. The CANARY is part of it: `pat` = the PAT acts and the App was never
    tried (app=absent: the caller passes no key), `pat+canary` = the App token minted beside it
    (key + installation + repo-in-installation proven; NOT the job's permission set -- the pat-mode
    canary asks for metadata:read only), `pat+canary-FAILED`. Pure."""
    if r["mode"] in ("app", "app-required") and r["source"] != "app":
        return f"{r['source']}(mode={r['mode']})"
    if r["source"] == "pat":
        return {"minted": "pat+canary", "failed": "pat+canary-FAILED"}.get(r["app"], "pat")
    return r["source"]


def source_of(recs: list[dict]) -> str:
    vals = {label(r) for r in recs}
    return vals.pop() if len(vals) == 1 else "mixed"


def changes(prev: dict[str, dict], now: dict[str, dict]) -> list[str]:
    """Repos whose last KNOWN state moved. Pure. Both maps are {slug: {source, at}}, carried in the
    state file through every audit that could not read the repo, so pat -> (blind) -> app is a
    change. A repo with no previous known state changes nothing (the first read is not a flip)."""
    return [f"{s.split('/')[-1]} {prev[s]['source']}->{v['source']}" for s, v in sorted(now.items())
            if s in prev and prev[s].get("source") and prev[s].get("source") != v.get("source")]


def row(slug: str, kinds: list[str], evidence: dict) -> dict:
    """A the CI-schedule audit row (the keys its render() and the brief read)."""
    return {"repo": slug, "workflow": WORKFLOW, "state": "active", "kinds": kinds, "streak": None,
            "streak_is_floor": False, "last_run_at": evidence.get("run_at"), "last_success_at": None,
            "last_conclusion": None, "overdue_h": None, "evidence": evidence}


def _utc(iso) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _age_h(iso, now: dt.datetime) -> float | None:
    t = _utc(iso)
    return None if t is None else (now - t).total_seconds() / 3600


# ── the carried state (its own file, so no blind audit can erase it) ─────────────────────────
def empty_state() -> dict:
    """keys: '<slug>|<workflow>|<job>' -> the newest verdict of that token job (at, run, records,
    findings); it counts while younger than its workflow's bound, and is dropped when the job is
    no longer one the workflow runs. workflows: '<slug>|<workflow>' -> first_seen (aging starts
    there), walked_to (where the next walk starts, less WALK_OVERLAP_H), odd (runs of a
    conclusion the API cannot filter). repos: last known state. changed: named moves."""
    return {"version": 1, "keys": {}, "workflows": {}, "repos": {}, "changed": []}


def _keep_corrupt(path: pathlib.Path) -> str:
    """Copy a bad state file aside as <name>.corrupt-<stamp>, unless an identical copy exists; the
    bad file STAYS (a crash before the next save must leave the next audit loud too)."""
    try:
        data = path.read_bytes()
    except OSError as e:
        return f" (no copy kept: {e})"
    for old in sorted(path.parent.glob(path.name + ".corrupt-*")):
        try:
            if old.read_bytes() == data:
                return f" (kept as {old.name})"
        except OSError:
            continue
    stamp = time.strftime("%Y%m%dT%H%M%S")
    aside = next(c for i in range(1000) if not (c := path.with_name(f"{path.name}.corrupt-{stamp}-{i}")).exists())
    try:
        with open(aside, "xb") as fh:  # exclusive: an earlier copy is never overwritten
            fh.write(data)
    except OSError as e:
        return f" (no copy kept: {e})"
    return f" (kept as {aside.name})"


def load_state(path: pathlib.Path, keep: bool = True) -> tuple[dict, str | None]:
    """(state, error). Missing = a fresh state, no error. Unreadable = a fresh state AND the error;
    `keep` copies the bad bytes aside (timestamped, never overwriting an earlier copy). The bad
    file is left in place: only a gather that RETURNED replaces it, so the reset stays loud until
    then -- never a silent reset."""
    if not path.exists():
        return empty_state(), None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or d.get("version") != 1 or not all(
                isinstance(d.get(k), dict) for k in ("keys", "workflows", "repos")) or not isinstance(d.get("changed"), list):
            raise ValueError("not a version-1 pr-token state")
    except (OSError, ValueError) as e:
        return empty_state(), f"{type(e).__name__}: {str(e)[:120]}" + (_keep_corrupt(path) if keep else "")
    return d, None


def memo_graphql(run: Run) -> Run:
    """`run`, remembering successful `gh api graphql` answers by argv. the CI-schedule audit hands the
    SAME wrapped runner to secret_wiring and to this module, so the workflow-tree reads are paid
    once per audit, not twice. Read-only queries only; a failure is never cached."""
    seen: dict[tuple, tuple[int, str]] = {}

    def wrapped(cmd: list[str]) -> tuple[int, str]:
        if cmd[:3] != ["gh", "api", "graphql"]:
            return run(cmd)
        key = tuple(cmd)
        if key not in seen:
            got = run(cmd)
            if got[0] != 0:
                return got
            seen[key] = got
        return seen[key]
    return wrapped


class Budget(secret_wiring.Blind):
    """The audit's wall-clock budget is spent: what is left is NOT READ (exit 2), and the status
    is still written -- a task killed at its TimeLimit writes nothing and the old file reads as
    current for up to 48h."""


def budgeted(run: Run, deadline: float, clock: Callable[[], float] = time.monotonic) -> Run:
    def wrapped(cmd: list[str]) -> tuple[int, str]:
        if clock() > deadline:
            raise Budget("the audit's time budget is spent - not read")
        return run(cmd)
    return wrapped


# ── the live read ────────────────────────────────────────────────────────────────────────────
def _api(run: Run, path: str):
    return secret_wiring.read_json(run, ["gh", "api", path])


def _compact(r: dict) -> dict:
    return {k: r[k] for k in ("source", "mode", "reason", "app", "login")}


def _count(run: Run, base: str, q: str, status: str | None) -> int:
    """total_count of the runs matching `q` (and `status`; None = every status, unfiltered)."""
    n = _api(run, f"{base}?" + (f"status={status}&" if status else "") + f"{q}&per_page=1").get("total_count")
    if not isinstance(n, int):
        raise Blind(f"{base}: no total_count for status={status or 'any'} - not read")
    return n


def _completed(run: Run, base: str, q: str, fname: str) -> tuple[int, int]:
    """(completed, every) runs in the window. status=completed answering 0 -- or more than the
    unfiltered count -- while runs exist is a filter this reader cannot trust: did not look
    (reviewer 515 R4-9; an unknown status value answers 0, measured, so a 0 proves nothing)."""
    done, every = _count(run, base, q, "completed"), _count(run, base, q, None)
    if done > every or (done == 0 and every > 0):
        raise Blind(f"{fname}: status=completed answered {done} of {every} run(s) in the window - the filter "
                    "is not trusted, NOT READ")
    return done, every


ANN_PAGE = 100


def annotations(run: Run, slug: str, job_id, where: str) -> list[dict]:
    """EVERY annotation of a job's check run (paged: a job with two token steps past the first
    page would lose its second record, reviewer 515 R5-9). A body that is not a list is NOT READ
    (R5-7) -- never "no annotations", which would send the reader on to the log as if clean."""
    out: list[dict] = []
    page = 1
    while True:
        got = _api(run, f"repos/{slug}/check-runs/{job_id}/annotations?per_page={ANN_PAGE}&page={page}")
        if not isinstance(got, list):
            raise Blind(f"{where}: annotations answered {type(got).__name__}, not a list - NOT READ")
        out += got
        if len(got) < ANN_PAGE:
            return out
        page += 1


def judge_one(run: Run, slug: str, fname: str, j: dict, kind: str, url: str, at: str) -> dict:
    """One token job of one run (job_verdict said `kind`) -> {at, run, findings, records, drift}.
    Reads its annotations, and its log only when they hold no record. `drift` = record lines this
    file cannot judge (unparseable -- a key or value the pinned ci-kit does not know -- or a mode
    outside its set): the producer moved past the pin. Shared by the audit's walk and the gate's (pr_token_gate.py)."""
    where = f"{fname} job '{j.get('name')}' {url}"
    if kind == "unrecognised":
        raise Blind(f"{where}: a token job ran steps and none is a known token step - renamed? NOT READ")
    if kind == "cancelled":
        return {"at": at, "run": url, "records": [], "drift": [],
                "findings": [f"{where}: token job CANCELLED before its record - which token acted is unknown"]}
    if kind == "died":
        bad = next((s.get("name") for s in j.get("steps") or [] if s.get("conclusion") == "failure"), "an earlier step")
        return {"at": at, "run": url, "records": [], "drift": [], "findings": [
            f"{where}: the job started and never reached its token step (failed in '{bad}') - NO pr-token record"]}
    lines = pr_token.records_in_annotations(annotations(run, slug, j["id"], where))
    if not lines:  # the second witness: the job log, anchored lines only
        rc, log = run(["gh", "run", "view", "-R", slug, "--job", str(j["id"]), "--log"])
        if rc != 0:
            raise Blind(f"{where}: no record annotation, and its log is unreadable: {log.strip()[:120]}")
        lines = pr_token.records_in_log(log)
    jf, jr = judge_job(slug, where, lines)
    return {"at": at, "run": url, "findings": jf, "records": [_compact(x) for x in jr], "drift": drift_of(jf)}


def drift_of(findings: list[str]) -> list[str]:
    """The findings that say a record could not be judged at all: its producer moved past the pinned reader."""
    return [x for x in findings if "unparseable record" in x or ("mode=" in x and "is not one of" in x)]


def merge_verdict(into: dict | None, d: dict) -> dict:
    """Two jobs of ONE run keyed to the same token job (a matrix caller with a static `name:`):
    both are judged and merged -- the first never hides the second (reviewer 515 R4-4)."""
    if into is None:
        return {**d, "findings": list(d["findings"]), "records": list(d["records"]), "drift": list(d.get("drift") or [])}
    into["findings"] += d["findings"]
    into["records"] += d["records"]
    into["drift"] = (into.get("drift") or []) + list(d.get("drift") or [])
    return into


def run_key(r: dict) -> str:
    """A run AS READ: its id and attempt. A re-run keeps the id and gets a new attempt (and new
    jobs), so a run cleared at attempt 1 is read again at attempt 2."""
    return f"{r.get('id')}:{r.get('run_attempt') or 1}"


def read_workflow(run: Run, slug: str, fname: str, expected: set[str], step_names: set[str],  # noqa: PLR0913, PLR0915
                  job_names: set[str], since: dt.datetime, walked: bool, now: dt.datetime,
                  triggers: tuple[str, ...] = (), clear: dict[str, dict] | None = None) -> dict:
    """The newest non-skipped runs of `fname` created since `since` -> {decided, walked_to, odd,
    read, unread, cleared, error}. Raises Blind only when NOTHING was read; a failure mid-walk
    returns what was decided with `error` set (partial results are kept, reviewer 515 R3-1).

    GitHub is ASKED for what is wanted (reviewer 515 round 3; REST "List workflow runs for a
    workflow": `status` takes ONE status or conclusion -- completed, action_required, cancelled,
    failure, neutral, skipped, stale, success, timed_out, ...; measured 2026-11-15 on app:
    pr-autoupdate.yml 256 completed in 24h = 156 success + 16 failure + 31 cancelled + 53 skipped,
    merge-train.yml 267 = 38 + 1 + 3 + 225 skipped; an unknown value -- `bogus`, `success,failure`
    -- answers 0, not an error, so a completed count of 0 is cross-checked against the unfiltered
    count). One page of JOBS_CAP per conclusion in CONCLUSIONS, merged newest first, never a
    skipped run. The walk stops when every expected token job is decided or JOBS_CAP jobs calls
    are spent. THIS IS A CANARY, NOT A PROOF (reviewer 515 round 4): `unread` counts the
    non-skipped runs in the window it did not read, and while an expected job is undecided
    `walked_to` does NOT move past them (None = keep the old one) -- the window is floored at one
    bound back by the caller, so holding it never grows the read. `startup_failure` is not a
    documented filter: completed minus every counted conclusion is `odd`.

    A HELD WINDOW MAKES PROGRESS (2026-11-27). `clear` is the caller's carried {run_key: {at, run,
    unused}} of runs an EARLIER audit read in which no expected token job started. Such a run is
    not read again: it is SEEN (it counts against `unread`, and the `unused` jobs it witnessed are
    re-applied, newest first, as if read) and the walk spends its jobs calls further back, paging
    past the first page when every listed run is seen. `cleared` returns the same map for every
    run READ this walk that started no expected job, for the caller to carry. Before it, a window
    holding more non-skipped runs than the cap was read from the same newest end on every audit,
    so `unread` never reached 0, an `unused` job was never believed, and `walked_to` never moved:
    app relock.yml, 17 green runs in its window, its token job skipped in every one, read
    13 and held for 11 days as "no pr-token record read since first seen". A run counts as seen
    only when GitHub LISTED it this walk under the same attempt -- a carried key alone never
    lowers `unread`."""
    base = f"repos/{slug}/actions/workflows/{fname}/runs"
    q = f"created=%3E%3D{_iso(since)}"
    clear = clear or {}
    total, _every = _completed(run, base, q, fname)
    if total == 0:
        if not walked and not _count(run, base, "exclude_pull_requests=true", "completed"):
            raise Blind(f"{fname}: GitHub returned no completed run at all - nothing to read")
        return {"decided": {}, "walked_to": _iso(now), "odd": 0, "read": 0, "unread": 0, "cleared": {}, "error": None,
                "stood_down": False}
    counted, runs, per_c = 0, {}, {}
    for c in CONCLUSIONS:
        got = _api(run, f"{base}?status={c}&{q}&per_page={JOBS_CAP}")
        per_c[c] = int(got.get("total_count") or 0)
        counted += per_c[c]
        for r in got.get("workflow_runs") or []:
            runs[r.get("id")] = r
    odd = total - counted - _count(run, base, q, "skipped")
    pool = sorted(runs.values(), key=lambda r: str(r.get("created_at")), reverse=True)
    decided: dict[str, dict] = {}
    unused: dict[str, dict] = {}  # token jobs a green run did not need: used only where nothing RAN
    cleared: dict[str, dict] = {}  # runs READ here that started no expected job (the caller carries them)
    seen: set = set()
    known = 0  # runs seen from `clear`: listed by GitHub this walk, read by an earlier audit
    # reads of a run `counted` holds: an aimed startup_failure / action_required run is READ but is in
    # no conclusion `counted` summed, so it must not lower `unread` (reviewer 2026-11-27, F2)
    read_counted = 0
    newest, read, error, extra, stopped = None, 0, None, 0, False

    def one(r: dict) -> bool:
        """Read one run's jobs into `decided`; True = a run that failed with no job (stop)."""
        nonlocal read, read_counted
        url, at = r.get("html_url"), r.get("created_at")
        seen.add(r.get("id"))
        jobs = _api(run, f"repos/{slug}/actions/runs/{r['id']}/jobs?per_page=100").get("jobs") or []
        read += 1
        read_counted += r.get("conclusion") in CONCLUSIONS
        if not jobs and r.get("conclusion") == "failure":
            why = f"{fname} {url}: run failed with no job - no token job could start, NO pr-token record"
            for n in sorted(expected - set(decided)):
                decided[n] = {"at": at, "run": url, "findings": [why], "records": []}
            return True
        here: dict[str, dict] = {}
        started, witnessed = set(), []
        for j in jobs:
            if (u := job_unused(j, step_names, job_names, r.get("conclusion"))) and u in expected:
                witnessed.append(u)
                if u not in unused:
                    unused[u] = {"at": at, "run": url, "findings": [], "records": [], "unused": True}
            v = job_verdict(j, step_names, job_names)
            if v:
                started.add(v[1])
            if not v or v[1] in decided:  # decided by a NEWER run; same-run twins merge below
                continue
            here[v[1]] = merge_verdict(here.get(v[1]), judge_one(run, slug, fname, j, v[0], url, at))
        decided.update(here)
        # NO token job of ANY name started: a token step under a name `expected` does not hold (a
        # matrix suffix) is a run to read again, never one to clear (reviewer 2026-11-27, F1)
        if not started:
            cleared[run_key(r)] = {"at": at, "run": url, "unused": sorted(set(witnessed))}
        return False

    def known_run(r: dict) -> bool:
        """A run an earlier audit read and cleared: SEEN without a jobs call, its `unused` re-applied."""
        nonlocal known
        c = clear.get(run_key(r))
        # a conclusion `counted` does not hold (an aimed startup_failure) is never SEEN from here: it
        # is read, and a read of it does not lower `unread` either (read_counted)
        if not isinstance(c, dict) or r.get("id") in seen or r.get("conclusion") not in CONCLUSIONS:
            return False
        seen.add(r.get("id"))
        known += 1
        for u in (c.get("unused") if isinstance(c.get("unused"), list) else []):
            if u in expected and u not in unused:
                unused[u] = {"at": c.get("at") or r.get("created_at"), "run": c.get("run") or r.get("html_url"),
                             "findings": [], "records": [], "unused": True}
        cleared[run_key(r)] = c  # still in the window: carried on
        return True

    pages = dict.fromkeys(CONCLUSIONS, 1)

    def next_pages() -> list[dict]:
        """The next page of every conclusion that has one -- older runs, newest first."""
        got_runs: list[dict] = []
        for c in CONCLUSIONS:
            if per_c[c] > pages[c] * JOBS_CAP:
                pages[c] += 1
                got = _api(run, f"{base}?status={c}&{q}&per_page={JOBS_CAP}&page={pages[c]}")
                got_runs += [r for r in got.get("workflow_runs") or [] if r.get("id") not in runs]
        for r in got_runs:
            runs[r.get("id")] = r
        return sorted(got_runs, key=lambda r: str(r.get("created_at")), reverse=True)

    try:
        i = 0
        while not ((expected and set(decided) >= expected) or read >= JOBS_CAP):
            if i >= len(pool):  # only once known runs were skipped: a full first page spends the cap
                if not (older := next_pages()):
                    break
                pool += older
            r, i = pool[i], i + 1
            newest = newest or r.get("created_at")
            if known_run(r):
                continue
            if one(r):
                stopped = True
                break
        # reviewer 515 R5-8: a rare job (heal's claim/push/report) never lands in the newest
        # JOBS_CAP runs on a busy repo, so the canary was permanently dark for it. Each undecided
        # job gets LOOKUP_CAP more reads, aimed first at runs of a TRIGGER no read run had (a
        # rare job comes from a rare trigger: runs list `event=`), then the next-newest unread,
        # paging back once every listed run is seen. Still unseen = "not seen in N runs" upstream,
        # never clean. walked_to is not moved by these reads: they are older than the newest one.
        undecided = expected - set(decided)
        if undecided and (read or known) and not stopped:
            had = {r.get("event") for r in pool if r.get("id") in seen}
            aimed: list[dict] = []
            for ev in sorted(set(triggers) - had - {"workflow_call"}):
                got = _api(run, f"{base}?event={ev}&{q}&per_page={LOOKUP_CAP}")
                aimed += [r for r in got.get("workflow_runs") or [] if r.get("conclusion") not in (None, "skipped")]
            queue, i = aimed + pool, 0
            while (expected - set(decided)) and extra < LOOKUP_CAP * len(undecided):
                if i >= len(queue):
                    if not (older := next_pages()):
                        break
                    pool += older
                    queue += older
                r, i = queue[i], i + 1
                if r.get("id") in seen or known_run(r):
                    continue
                extra += 1
                if one(r):
                    break
    except Blind as e:
        error = f"{type(e).__name__}: {e}"
    unread = max(counted - read_counted - known, 0)
    held = bool(expected - set(decided)) and unread > 0
    # the ratchet: the next walk starts at the newest run READ (or now, when there was nothing to
    # read) -- unless an expected job is still undecided with runs left unread: then those runs
    # stay in the next window (R4-1), never passed over silently
    walked_to = None if held else (newest or (None if error else _iso(now)))
    # AFTER `held`, and only when every run in the window was READ (reviewer F1): one green run that
    # skipped a job says nothing about an unread run where it RAN and failed -- like `idle`
    for n, d in (unused.items() if not unread else ()):
        decided.setdefault(n, d)
    # STOOD DOWN (2026-12-04): runs completed in the window and EVERY one was skipped -- no job started,
    # so no token was used and there is nothing to read (a Mergify repo's pr-autoupdate / merge-train
    # skip every firing). Judged from the per-conclusion counts, never status=skipped's total_count,
    # which GitHub caps at 2500 (merge-train skips ~625 a day).
    return {"decided": decided, "walked_to": walked_to, "odd": max(odd, 0), "read": read, "unread": unread,
            "cleared": cleared, "error": error, "stood_down": counted == 0 and odd <= 0}


def judge_workflow(keys: dict[str, dict], first_seen: dt.datetime, bound: int, now: dt.datetime,
                   fname: str) -> tuple[str, list[str], dict[str, dict]]:
    """A workflow's carried job verdicts -> (coverage, findings, the LIVE verdicts). Pure. A job's
    verdict counts while younger than the bound (its findings expire with it). `read` = some job
    has a live verdict; `unused` = every live verdict is a token job a green run did not need;
    `pending` = never read and first seen inside the bound; `stale` = the
    newest verdict is past the bound, or nothing read that long after first seen (a finding)."""
    live = {n: d for n, d in keys.items() if (a := _age_h(d.get("at"), now)) is not None and a <= bound}
    f = [x for d in live.values() for x in d.get("findings") or []]
    if live:
        return ("unused" if all(d.get("unused") for d in live.values()) else "read"), f, live
    ats = [t for d in keys.values() if (t := _utc(d.get("at")))]
    if not ats:
        age = (now - first_seen).total_seconds() / 3600
        if age <= bound:
            return "pending", f, live
        return "stale", [f"{fname}: no pr-token record read in {age / 24:.0f}d since this workflow was first "
                         f"seen (bound {bound}h from its cadence) - its token jobs are unwatched"], live
    age = (now - max(ats)).total_seconds() / 3600
    return "stale", [f"{fname}: the newest pr-token record is {age / 24:.1f}d old (bound {bound}h from "
                     "its cadence) - what the token does now is unread"], live


def repo_quiet_since(run: Run, slug: str, at: dt.datetime) -> bool:
    """True when `slug` created NO workflow run at all (any workflow, any status) after `at` --
    the newest pr-token record's run. An event-only token workflow is fired by pushes, PRs and
    other workflows' runs; a repo that ran nothing had no event to use its token, so its newest
    record is old because the repo is quiet, not because a token use went unread. Raises Blind
    when GitHub gives no count (the caller says did-not-look, never idle)."""
    base, q = f"repos/{slug}/actions/runs", f"created=%3E%3D{_iso(at + dt.timedelta(seconds=1))}"
    every, skipped = _count(run, base, q, None), _count(run, base, q, "skipped")
    # A SKIPPED run starts no job, so it cannot use the token (reviewer, vault-api 2026-11-23: a
    # push's ci run fires pr-autoupdate again via workflow_run, skipped, AFTER the record). Every
    # other run -- in flight included -- counts. More skipped than every is a filter not trusted.
    if skipped > every:
        raise Blind(f"{base}: status=skipped answered {skipped} of {every} run(s) - the filter is not trusted")
    return every - skipped == 0


def _sanitize(new: dict, wkey: str, now: dt.datetime) -> str | None:
    """A first_seen / walked_to / verdict `at` in the FUTURE would suppress every live read (R3-5):
    a state error -- the workflow walks again from first seen and the summary says so."""
    w = new["workflows"][wkey]
    lim = now + dt.timedelta(minutes=FUTURE_SKEW_MIN)
    future = [k for k, d in new["keys"].items() if k.startswith(wkey + "|") and (t := _utc(d.get("at"))) and t > lim]
    bad = [x for x in ("first_seen", "walked_to") if (t := _utc(w.get(x))) and t > lim]
    if not future and not bad:
        return None
    for k in future:
        del new["keys"][k]
    if "first_seen" in bad:
        w["first_seen"] = _iso(now)
    w["walked_to"] = None
    return f"pr-token state held a FUTURE timestamp for {wkey.replace('|', '/')} ({', '.join(bad + future)}) - walked again from first seen"


def note_odd(w: dict, n: int, since: dt.datetime, bound: int, now: dt.datetime) -> None:
    """Carry runs of an unfilterable conclusion (startup_failure) as a finding aged from when they
    were FIRST counted (reviewer 515 R4-9): a re-count inside the overlap keeps the old `at`, so
    it expires one bound after detection. A later clean read does NOT clear it -- the runs still
    happened, with no record; they leave the window as the finding expires."""
    old = w.get("odd")
    live = isinstance(old, dict) and (a := _age_h(old.get("at"), now)) is not None and a <= bound
    if n and live:
        old["n"] = max(int(old.get("n") or 0), n)
    elif n:
        w["odd"] = {"n": n, "at": _iso(now), "since": _iso(since)}
    elif old and not live:
        w.pop("odd", None)


def _prune(new: dict, slug: str, flows: dict[str, set[str]]) -> None:
    """Drop the carried state of workflows the repo no longer runs as token callers, and of jobs a
    workflow no longer runs (renamed in ci-kit): a finding for a job that does not exist could
    never clear (R3-4)."""
    for wkey in [k for k in new["workflows"] if k.split("|")[0] == slug and k.split("|")[1] not in flows]:
        del new["workflows"][wkey]
    for k in list(new["keys"]):
        s, f, j = (k.split("|", 2) + ["", ""])[:3]
        if s == slug and (f not in flows or j not in flows[f]):
            del new["keys"][k]


def load_discovery(run: Run, slugs: list[str], targets: list[str]) -> tuple[dict, dict[str, str], Discovery]:
    """(trees, {slug: why} for trees that could not be read, Discovery) over EVERY registry repo
    plus ci-kit plus the targets -- the audit and the gate find callers the same way (R3-2)."""
    trees: dict[str, dict[str, dict]] = {}
    blind: dict[str, str] = {}
    def one(slug: str) -> tuple[dict | None, str | None]:
        owner, name = slug.split("/")
        try:
            return secret_wiring.workflow_tree(run, owner, name), None
        except (Blind, ImportError) as e:
            return None, f"{type(e).__name__}: {e}"
    every = sorted(set(slugs) | {KIT} | set(targets))
    for slug, (tree, why) in zip(every, each(one, every), strict=True):
        if why is None:
            trees[slug] = tree
        else:
            blind[slug] = why
    return trees, blind, token_workflows(trees)


def _part(state: dict, slug: str) -> dict:
    """The slice of the carried state ONE repo's read touches: its "<slug>|..." keys and workflows.
    Each repo is read on its own thread (WORKERS) against its own slice; _merge puts it back."""
    return {t: {k: v for k, v in state[t].items() if k.split("|", 1)[0] == slug} for t in ("keys", "workflows")}


def _merge(state: dict, slug: str, part: dict) -> None:
    for t in ("keys", "workflows"):
        for k in [k for k in state[t] if k.split("|", 1)[0] == slug]:
            del state[t][k]
        state[t].update(part[t])


def each(fn: Callable, items: list, workers: int | None = None) -> list:
    """fn over items on `workers` threads, results in order (pr_token_gate's rule, shared). The first
    failure cancels what has not started and is raised: a crash is the audit's unqueried, never a
    partial read passed off as whole. One item runs inline (the selftests' ordered stand-ins).
    `workers` None = WORKERS, read at CALL time (a selftest sets it)."""
    workers = WORKERS if workers is None else workers
    if len(items) <= 1 or workers <= 1:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(min(workers, len(items)), thread_name_prefix="pr-token") as ex:
        futs = [ex.submit(fn, x) for x in items]
        try:
            return [f.result() for f in futs]
        except BaseException:
            for f in futs:
                f.cancel()
            raise


def _read_repo(run: Run, slug: str, part: dict, trees: dict[str, dict[str, dict]], disc: Discovery,  # noqa: PLR0915
               now: dt.datetime) -> dict:
    """ONE repo's token workflows -> {rows, coverage, unread_runs, not_seen, detail, state, notes},
    its verdicts written into `part` (_part: that repo's slice of the carried state, nothing else's).
    gather() runs one per repo on WORKERS threads: serial, 19 repos took 260 s of the audit's 480
    (measured 2026-11-28, 281 gh calls) and a busy day's deeper walks would not fit."""
    callers, step_names, job_names = disc.callers, disc.step_names, disc.job_names
    rows: list[dict] = []
    coverage: dict[str, str] = {}
    unread_runs: dict[str, int] = {}
    not_seen: dict[str, dict] = {}
    notes: list[str] = []
    f: list[str] = []
    blind: list[str] = [f"{fname}: reaches {', '.join(c)} whose workflow tree was NOT read - its token jobs are unknown"
                        for fname, c in sorted(disc.unresolved.get(slug, {}).items())]
    ev: dict = {}
    flows = callers.get(slug, {})
    if not disc.unresolved.get(slug):  # an unloaded callee hides workflows: prune nothing then
        _prune(part, slug, flows)
    for fname, expected in sorted(flows.items()):
        wkey = f"{slug}|{fname}"
        b, problem = bound_h(trees[slug][fname])
        w = part["workflows"].setdefault(wkey, {"first_seen": _iso(now), "walked_to": None})
        if (note := _sanitize(part, wkey, now)):
            notes.append(note)
        walked = _utc(w.get("walked_to"))
        first = _utc(w.get("first_seen")) or now
        # the first read looks back one bound from first seen (never before the contract);
        # later reads start at the last read, less the overlap -- and never more than one bound
        # back (a verdict older than that would expire anyway), so a HELD walked_to costs nothing
        start = walked - dt.timedelta(hours=WALK_OVERLAP_H) if walked else first - dt.timedelta(hours=b)
        since = max(start, now - dt.timedelta(hours=b), _utc(CONTRACT_SINCE))
        wiring = disc.wiring.get(slug, {}).get(fname, [])
        # the runs earlier audits READ and cleared (read_workflow: a held window makes progress),
        # for THIS set of token jobs only: a job added since was not looked for in them
        prior = w.get("clear") if isinstance(w.get("clear"), dict) else {}
        clear = prior.get("runs") if prior.get("jobs") == sorted(expected) and isinstance(prior.get("runs"), dict) else {}
        clear = {k: c for k, c in clear.items() if isinstance(c, dict) and (t := _utc(c.get("at"))) and since <= t <= now}
        try:
            got = read_workflow(run, slug, fname, expected, step_names, job_names, since, bool(walked), now,
                                tuple(secret_wiring.triggers(trees[slug][fname])), clear)
        except Blind as e:
            coverage[f"{slug}/{fname}"] = "blind"
            blind.append(f"{fname}: {type(e).__name__}: {e}")
            ev[fname] = {"coverage": "blind", "bound_h": b, "wiring": wiring}
            continue
        if got["walked_to"]:
            w["walked_to"] = got["walked_to"]
        # carried: every in-window run already cleared, plus those cleared now -- a run the walk did
        # not LIST this time stays cleared, so paging deeper is never undone by a busy newest end
        w["clear"] = {"jobs": sorted(expected), "runs": {**clear, **got["cleared"]}}
        note_odd(w, got["odd"], since, b, now)
        for n, d in got["decided"].items():
            old_d = part["keys"].get(f"{wkey}|{n}") or {}
            if d.get("unused") and old_d and not old_d.get("unused") \
                    and (a := _age_h(old_d.get("at"), now)) is not None and a <= b:
                continue  # a live real record says more than "not needed since"
            part["keys"][f"{wkey}|{n}"] = d
        keys = {k[len(wkey) + 1:]: d for k, d in part["keys"].items() if k.startswith(wkey + "|")}
        if got["unread"]:  # a carried `unused` is not evidence while runs went unread (reviewer F1)
            keys = {n: d for n, d in keys.items() if not d.get("unused")}
        cov, wf, live = judge_workflow(keys, first, b, now, fname)
        ats = [t for d in keys.values() if (t := _utc(d.get("at")))]
        if cov == "stale" and b == EVENT_MAX_H and not problem and ats \
                and "schedule" not in secret_wiring.triggers(trees[slug][fname]) \
                and not got["error"] and not got["unread"]:
            try:
                if repo_quiet_since(run, slug, max(ats)):
                    cov, wf = "idle", []      # nothing fired: no token use to read (docstring: stale)
            except Blind as e:
                coverage[f"{slug}/{fname}"] = "blind"
                blind.append(f"{fname}: idle check: {type(e).__name__}: {e}")
                ev[fname] = {"coverage": "blind", "bound_h": b, "wiring": wiring}
                continue
        if cov == "stale" and not problem and ats and not got["error"] and got.get("stood_down"):
            cov, wf = "idle", []      # every run of THIS workflow in the window skipped: no token use to read
        if problem:
            wf.append(f"{fname}: {problem}")
        if (odd := w.get("odd")) and (a := _age_h(odd.get("at"), now)) is not None and a <= b:
            wf.append(f"{fname}: {odd.get('n')} completed run(s) since {odd.get('since')} ended with a conclusion "
                      "the runs API cannot filter (startup_failure?) - no token job starts in one, NO pr-token record")
        if got["error"]:
            undecided = sorted(expected - {n for n, d in got["decided"].items() if not d.get("unused")})
            blind.append(f"{fname}: read {got['read']} run(s), then {got['error']} - undecided: {', '.join(undecided) or 'none'}")
            cov = "blind"
        coverage[f"{slug}/{fname}"] = cov
        if got["unread"]:
            unread_runs[f"{slug}/{fname}"] = got["unread"]
        f += wf
        # a job with no live verdict is "never run" ONLY when every run in the window was read;
        # otherwise it was not looked for in the runs the cap left unread (R4-1)
        missing = sorted(expected - {n for n, d in live.items() if not d.get("unused")})
        if got["unread"] and missing:  # R5-8: the brief names it per repo, never a clean pat+canary
            not_seen[f"{slug}/{fname}"] = {"jobs": missing, "read": got["read"], "unread": got["unread"]}
        ev[fname] = {"coverage": cov, "bound_h": b, "wiring": wiring, "unread_runs": got["unread"],
                     "runs_read": got["read"], "unexercised": [] if got["unread"] else missing,
                     "not_looked_for": missing if got["unread"] else [],
                     "jobs": {n: {k: d.get(k) for k in ("at", "run", "records")} for n, d in sorted(live.items())}}
    if blind:
        rows.append(row(slug, ["unqueried", *f], {"workflows": ev, "error": "; ".join(blind)}))
        for fname in disc.unresolved.get(slug, {}):
            coverage[f"{slug}/{fname}"] = "blind"
    elif f:
        rows.append(row(slug, f, {"workflows": ev}))
    recs = [r for k, d in part["keys"].items() if k.startswith(slug + "|")
            for r in d.get("records") or [] if (a := _age_h(d.get("at"), now)) is not None
            and a <= ev.get(k.split("|")[1], {}).get("bound_h", EVENT_MAX_H)]
    # a workflow not read this audit makes the repo blind: its carried known source stands
    return {"rows": rows, "coverage": coverage, "unread_runs": unread_runs, "not_seen": not_seen, "detail": ev,
            "state": "blind" if blind else (source_of(recs) if recs else "pending"), "notes": notes}


def gather(run: Run, slugs: list[str] | None, state: dict | None, now: dt.datetime | None = None,
           deadline: float | None = None, state_error: str | None = None,
           only: str | None = None, *, owner: str) -> tuple[list[dict], dict]:
    """Every registry repo's token jobs -> (rows, the new carried state). `owner` names the summary
    row ("<owner>/*"). `slugs` None = the registry was unreadable. `only` reads runs for that one repo while discovery still loads EVERY
    registry tree (the gate: a caller reaching ci-kit through a third repo's wrapper is found the
    same way the audit finds it). The input state is never mutated: a caller that crashes before
    it saves the returned one keeps the old."""
    now = now or dt.datetime.now(dt.UTC)
    old = state if isinstance(state, dict) else empty_state()
    if slugs is None or not slugs:
        why = "stack registry unreadable" if slugs is None else "the stack registry lists NO repo - nothing was read"
        return [row(f"{owner}/*", ["unqueried"], {"error": why + (f"; state: {state_error}" if state_error else "")})], old
    new = copy.deepcopy(old)
    if deadline is not None:
        run = budgeted(run, deadline)
    summary_kinds: list[str] = []
    errors: list[str] = []
    if state_error:
        summary_kinds.append(f"pr-token state file unreadable ({state_error}) - carried sources and changes RESET")
    targets = [only] if only else list(slugs)
    trees, blind_trees, disc = load_discovery(run, slugs, targets)
    callers, step_names, job_names = disc.callers, disc.step_names, disc.job_names
    rows: list[dict] = []
    state_of: dict[str, str] = {}
    coverage: dict[str, str] = {}
    unread_runs: dict[str, int] = {}
    not_seen: dict[str, dict] = {}
    for slug, err in blind_trees.items():
        if slug in targets:
            state_of[slug] = "blind"
            coverage[f"{slug}/*"] = "blind"
            rows.append(row(slug, ["unqueried"], {"error": f"workflow tree unreadable: {err}"}))
    if KIT in blind_trees or not callers or not step_names:
        # without ci-kit's reusables nothing names a token job; a discovery that found NO caller
        # (the action path renamed?) would otherwise read as "no repo runs a token job": clean
        summary_kinds += [] if "unqueried" in summary_kinds else ["unqueried"]
        errors.append("discovery found no pr-token caller or token step - nothing was read")
    detail: dict[str, dict] = {}
    readable = sorted(s for s in targets if s in callers or s in disc.unresolved)
    parts = {s: _part(new, s) for s in readable}
    for slug, got in zip(readable, each(lambda s: _read_repo(run, s, parts[s], trees, disc, now), readable), strict=True):
        _merge(new, slug, parts[slug])
        rows += got["rows"]
        coverage.update(got["coverage"])
        unread_runs.update(got["unread_runs"])
        not_seen.update(got["not_seen"])
        summary_kinds += got["notes"]
        detail[slug] = got["detail"]
        state_of[slug] = got["state"]
    known = {s: {"source": v, "at": _iso(now)} for s, v in state_of.items() if v not in ("blind", "pending")}
    moved = changes(old["repos"], known)
    new["repos"].update(known)
    new["changed"] = [c for c in old["changed"] if isinstance(c, dict) and (t := _utc(c.get("at")))
                      and (now - t).total_seconds() / 3600 <= CHANGE_KEEP_H] + [{"what": m, "at": _iso(now)} for m in moved]
    # `idle` is not unread: nothing used the token, so there is nothing to read (reviewer A2 -- the
    # brief's coverage line must stay SILENT on a quiet repo, not print it every morning)
    unread = {k: v for k, v in coverage.items() if v not in ("read", "idle", "unused")}
    rows.append(row(f"{owner}/*", summary_kinds, {
        "sources": state_of, "summary": summarize_sources(state_of), "changed": new["changed"],
        "coverage": {"workflows": len(coverage), "read": len(coverage) - len(unread), "unread": unread,
                     "unread_runs": unread_runs, "not_seen": not_seen},
        "detail": detail, "step_names": sorted(step_names), "job_names": sorted(job_names),
        **({"error": "; ".join(errors)} if errors else {})}))
    return rows, new


def selftest() -> list[str]:
    """Every rule above, over a fake GitHub (ci_kit/ghplane/pr_token_records_selftest.py)."""
    from ci_kit.ghplane import pr_token_records_selftest

    return pr_token_records_selftest.selftest()


if __name__ == "__main__":
    import sys

    fails = selftest()
    for x in fails:
        print(f"  SELFTEST FAIL: {x}")
    print(f"pr_token_records: selftest {'FAILED' if fails else 'OK'}")
    sys.exit(1 if fails else 0)
