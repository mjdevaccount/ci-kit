"""The flip gate: is ONE repo ready to move its PR-automation token from the PAT to the App (mode=app)?

WHY A SECOND INSTRUMENT (reviewer 515, round 4). The daily audit (ci_kit.ghplane.pr_token_records) samples,
caps and carries; it is a canary, honest about what it did not read, and a canary is not a proof.
This gate reads NO carried verdict, writes NO state, and walks the repo's token workflows itself.

THE RULE (round 5): an option may only make the gate STRICTER or more expensive; no flag reduces
the evidence it reads; anything it cannot account for is exit 2.

WHAT IT PROVES: mode=app only (the PAT stays as the fallback). `--for app-required` (the PAT
removable) is NOT implemented: proving no consumer reads the PAT needs an estate-wide check (the
token is shared across repos; a two-hop rename and a `toJSON(secrets)` read both escaped a per-repo
reader), so it exits 2 and says so -- a separate change.

THE MODEL, per workflow of the repo GitHub can trigger: every job the run can show, NAMED as GitHub
names it ("caller job / callee job", a matrix suffix " (..)" -- or " (.. 4..." when GitHub TRUNCATES a
long one, dropping its ")": app heal legs, 2026-11-28), walked through `uses:` at the ref EACH
CALLER PINS (@v1, a SHA -- never ci-kit's default branch: what runs is what the caller pins), each
callee file read at that ref (contents API; unreadable = exit 2). A token job = a job with a step
using the pr-token action. A job in a walked run that the model cannot name is exit 2 (a renamed or
matrix job carrying a record must never be skipped as "not a token job"). A reusable outside the
owner is not read: a job running inside one is exit 2.

THE WINDOW, per token workflow: runs CREATED in [until - W, until], until = now - SETTLE_MIN. W is the
default -- the cadence bound (pr_token_records.bound_h) for a scheduled workflow, WINDOW_EVENT_H for an
event-only one -- and `--window-h` may only WIDEN it (below the default = a usage error, exit 2; a
narrowed window walked past a bad record, round 5). Never before CONTRACT_SINCE (no record can predate
ci-kit v1.37.0); a clipped window says so. An unreadable schedule is exit 2 (the default is unknown).

THE WALK lists EVERY run of each conclusion that can hold a job (status-filtered; the runs API
answers at most SEARCH_MAX per `created` query, and a filtered total_count stops at COUNT_CAP, so an
over-full range is SPLIT in halves -- one path for both -- and every part walked; past the ceiling
GitHub answers 200 with total_count 0, so a listing is held to its FIRST page's count), reads every
ATTEMPT's jobs (`filter=all`), judges every token job EXECUTION (run + attempt + job, at the job's own
started_at / completed_at), and reads a SKIPPED run's jobs when it was re-run (run_attempt > 1: an
earlier attempt can hold records). No cap: a time budget, GATE_BUDGET_S, and spending it is exit 2.
A job `name:` holding an expression is never a wildcard: an unknown job beside one is exit 2, naming it.

READY (exit 0) means, for every token workflow in its window:
  - every token job ran (`--allow-unexercised` waives one with NO run in the window, named as
    "waived: no run in window"; a job that ran is never waived; never with no token job run at all);
  - EVERY record of EVERY run says app=minted (the canary: key + installation + repo-in-installation
    proven -- NOT the job's permission set) or source=app, and no finding stands: app=failed, a
    fallback, a token step that ran with no record (fewer records than token steps that ran, after the
    log is read too), a cancel DURING the token step, a run that failed with no job, an unfilterable
    conclusion (startup_failure), a run in flight;
  - an EXECUTION with no record whose token step was never entered (died in "Set up job" or an earlier
    step, `steps: []` with a non-success conclusion, cancelled before the step) is cleared ONLY by a
    good record of the SAME job (full name: one matrix leg never clears another) whose job STARTED after
    that execution's job ENDED -- named on the answer; otherwise it blocks. No readable time = exit 2.
    One stopped WHILE its token step ran (step cancelled, or no conclusion in a job that ended) is never
    cleared (round 6, findings 1-3, 8);
  - every caller job on the path to a token job passes the App key, `app-private-key` or its deprecated
    alias (pr_token.DEPRECATED), by name or `secrets: inherit` (else file:line).
The READY line states the window, runs walked, per-job run counts, what was cleared or waived, and
what the API cannot show (LIMITS). COULD NOT LOOK (exit 2): anything unread, a record the pinned
ci-kit cannot parse (a newer producer), the budget, bad arguments, a crash -- printing included.

Libraries checked (2026-11-15): argparse is the CLI; gh api + ci-kit's ghplane.secret_wiring (`read_json`, the tree
query, `_triggers`) and PyYAML do the reading; croniter via bound_h. actionlint / zizmor lint workflow
files and do not read runs. The model and the judging are this module's.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable

from ci_kit.ghplane import pr_token_records as R
from ci_kit.ghplane import registry as registry_file  # the CLI's repo list
from ci_kit.ghplane import secret_wiring  # the workflow-tree reader

SETTLE_MIN = 30        # a run created this recently may still be running: the window ends before it
WINDOW_EVENT_H = 24    # an event-only token workflow's default window (and the smallest default)
WINDOW_MAX_H = 24 * 60
GATE_BUDGET_S = 600    # the gate's wall clock; spent = COULD NOT LOOK
PAGE = 100             # runs / jobs per page (the API's maximum)
SEARCH_MAX = 1000      # the runs API's ceiling for a `created` query (REST docs): split, never shrink
COUNT_CAP = 2500       # a status-filtered total_count stops here (read live, reviewer 515 R6-6): split too
WORKERS = 8            # runs read in parallel (gh subprocesses)
NEST_MAX = 10          # GitHub's reusable-workflow nesting limit is 4 levels; deeper = a cycle
MODES = ("app",)
NOT_IMPLEMENTED = "not implemented: PAT-deletion proof needs an estate-wide consumer check; separate change"
USAGE = ("usage: python -m ci_kit.ghplane.pr_token_gate --gate OWNER/NAME --repos-file FILE [--owner O] [--for app] "
         "[--allow-unexercised] "
         f"[--window-h N, widen only: >= each workflow's default, <= {WINDOW_MAX_H}]")
LIMITS = ("not read: a re-run inside the window of a run CREATED before it (the runs API filters on "
          "creation time); a callee pinned by a moving ref (@v1) is read as that ref is NOW, not as each run "
          "ran it (a job renamed since reads COULD NOT LOOK; a token step added or removed since is judged by "
          "today's file)")
GATE_RULE = ("READY for mode=app = inside each token workflow's stated window every token job ran, and EVERY "
             "record of EVERY run says app=minted (the canary: key + installation + repo-in-installation "
             "proven -- NOT the job's permission set) or source=app; no pr-token finding; a job that never "
             "reached its token step is cleared only by a fitting record of the same job that STARTED after it "
             "ended; one stopped during its token step never is; no unread, "
             f"unaccounted or in-flight run; every caller job on the path passes {R.APP_KEY}. The PAT stays as "
             "the fallback. --allow-unexercised waives only a token job with no run in the window.")
_USES = re.compile(r"^([\w.-]+)/([\w.-]+)/\.github/workflows/([\w.-]+\.ya?ml)@(\S+)$")
_SLUG = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*")
Blind = R.Blind


class Drift(Exception):
    """A record the pinned ci-kit reader cannot judge (a newer producer): it cannot judge -> exit 2."""


class ArgError(Exception):
    """Bad arguments -> exit 2, before any read where the argument alone says so."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse would sys.exit(2) mid-call; the gate answers COULD NOT LOOK
        raise ArgError(message)


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, str]:
    ap = _Parser(prog="pr_token_gate", allow_abbrev=False, add_help=False)
    ap.add_argument("--gate", required=True, metavar="OWNER/NAME")
    ap.add_argument("--repos-file", default=None, metavar="FILE")  # the CLI's registry: ci_kit.ghplane.registry
    ap.add_argument("--owner", default=None)  # a bare NAME in --repos-file is this owner's
    ap.add_argument("--for", dest="mode", choices=(*MODES, "app-required"), default="app")
    ap.add_argument("--allow-unexercised", action="store_true")
    ap.add_argument("--window-h", type=int, default=None)
    a = ap.parse_args(argv)
    slug = a.gate
    if not _SLUG.fullmatch(slug) or ".." in slug:
        raise ArgError(f"bad repo {a.gate!r}")
    if a.window_h is not None and not WINDOW_EVENT_H <= a.window_h <= WINDOW_MAX_H:
        raise ArgError(f"--window-h {a.window_h} is outside {WINDOW_EVENT_H}..{WINDOW_MAX_H}: it may only WIDEN the "
                       f"default window, and no default is under {WINDOW_EVENT_H}h")
    return a, slug


# ── the model: every job a workflow's run can show, at the refs its callers pin ──────────────
def _parse(where: str, text: str) -> dict:
    import yaml  # lazy, as secret_wiring: a missing PyYAML is COULD NOT LOOK, not a crash at import
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise Blind(f"{where}: YAML does not parse: {e}") from e
    if not isinstance(doc, dict):
        raise Blind(f"{where}: not a workflow mapping - NOT READ")
    return doc


def _heads(run: R.Run, slug: str) -> dict[str, str]:
    """{file: text} of the repo's workflows on its default branch (one GraphQL tree read)."""
    owner, name = slug.split("/")
    got = secret_wiring.read_json(run, ["gh", "api", "graphql", "-f", f"query={secret_wiring.TREE_QUERY}",
                                    "-F", f"o={owner}", "-F", f"n={name}"])
    repo = (got.get("data") or {}).get("repository")
    if repo is None:
        raise Blind(f"{slug}: repository not readable ({got.get('errors')})")
    out: dict[str, str] = {}
    for e in (repo.get("object") or {}).get("entries") or []:
        fname = str(e.get("name", ""))
        if fname.endswith((".yml", ".yaml")):
            text = (e.get("object") or {}).get("text")
            if text is None:
                raise Blind(f"{slug}/{fname}: blob text not returned - NOT READ")
            out[fname] = text
    return out


def _file(run: R.Run, repo: str, fname: str, ref: str, cache: dict) -> tuple[dict, list[str]]:
    key = (repo.lower(), fname, ref)
    if key not in cache:
        got = R._api(run, f"repos/{repo}/contents/.github/workflows/{fname}?ref={ref}")
        try:
            text = base64.b64decode(str(got.get("content") or "")).decode("utf-8")
        except ValueError as e:
            raise Blind(f"{repo}/{fname}@{ref}: content not decodable - NOT READ") from e
        if not text.strip():
            raise Blind(f"{repo}/{fname}@{ref}: empty - NOT READ")
        cache[key] = (_parse(f"{repo}/{fname}@{ref}", text), text.splitlines())
    return cache[key]


def _name_re(disp: str) -> str | None:
    """A job's display name as GitHub shows it, or None when it holds an expression: what that renders
    cannot be matched statically, and a wildcard would account for ANY unknown job (reviewer 515 R6-4)."""
    return None if "${{" in disp else re.escape(disp)


# A matrix job's suffix as GitHub shows it: " (values)", or TRUNCATED (" (3241, f612..., unit tests, 4...")
# when the values are long -- the closing paren is cut with the rest. Both are the SAME declared job.
# The suffix never crosses a " / " (the next level's separator): a greedy `.*` did, so a caller-alone
# row swallowed any "caller (a) / callee (renamed)" and two levels' patterns matched one name
# (reviewer, gate matrix fix F1/F2). A matrix VALUE holding " / " is then unmatched: exit 2, not READY.
_SEG = r"(?:(?! / ).)*"
_MATRIX = rf"(?: \((?:{_SEG}\)|{_SEG}\.\.\.))?"
_WHOLE = rf"(?: \({_SEG}\))?"  # the same suffix, never truncated: a name only _MATRIX matches WAS cut


def _rx(s: str | None) -> re.Pattern | None:
    return None if s is None else re.compile(s, re.S)


def _entries(run: R.Run, repo: str, fname: str, ref: str, cache: dict, pre_re: str | None = "", pre: str = "",
             path: tuple = (), depth: int = 0, pre_whole: str | None = "") -> list[dict]:
    """Every job `fname`@`ref` can show in a run -> [{re, whole, label, token, steps, nokey, uses}]. whole:
    `re` with every matrix suffix whole (never truncated), so a name `re` matches and `whole` does not
    is one GitHub cut -- decided from the DECLARED matrix, never from a name's look (F3). token:
    True (a pr-token step), False (a known job without one), None (inside a reusable outside the
    owner: not read). nokey: the first caller job on the path that does not pass the App key. re is
    None for a name holding an expression (or under one): it matches NO job, and is named when a job
    goes unaccounted (R6-4)."""
    if depth > NEST_MAX:
        raise Blind(f"{repo}/{fname}@{ref}: reusable workflows nested past {NEST_MAX} - a cycle? NOT READ")
    doc, lines = _file(run, repo, fname, ref, cache)
    jobs = doc.get("jobs")
    out: list[dict] = []
    for jid, job in (jobs.items() if isinstance(jobs, dict) else ()):
        if not isinstance(job, dict):
            continue
        disp = str(job.get("name") or jid)
        own = _name_re(disp)
        rx = None if pre_re is None or own is None else \
            pre_re + own + (_MATRIX if job.get("strategy") else "")
        rxw = None if pre_whole is None or own is None else \
            pre_whole + own + (_WHOLE if job.get("strategy") else "")
        label = pre + disp
        uses = job.get("uses")
        if not isinstance(uses, str):
            toks = [s for s in job.get("steps") or [] if isinstance(s, dict) and isinstance(s.get("uses"), str)
                    and R._ACTION.search(s["uses"])]
            out.append({"re": _rx(rx), "whole": _rx(rxw), "label": label, "src": f"{repo}/{fname} job '{jid}'",
                        "token": bool(toks), "uses": None,
                        "steps": {str(s.get("name") or f"Run {s['uses']}") for s in toks},
                        "nokey": next((p for p in path if not p[4]), None)})
            continue
        # a skipped call shows as the caller job alone
        out.append({"re": _rx(rx), "whole": _rx(rxw), "label": label, "src": f"{repo}/{fname} job '{jid}'",
                    "token": False, "steps": set(), "nokey": None, "uses": uses})
        link = (repo, fname, str(jid), uses, R._passes_key(job), lines)
        # followed: reusables of the gated repo's owner and of ci-kit itself; any other owner's is not read
        followed = {(path[0][0] if path else repo).split("/")[0].lower(), R.KIT.split("/")[0].lower()}
        if uses.startswith("./.github/workflows/"):
            c = (repo, uses.rsplit("/", 1)[-1].split("@")[0], ref)
        elif (m := _USES.match(uses)):
            c = (f"{m.group(1)}/{m.group(2)}", m.group(3), m.group(4))
        else:
            c = None
        if c is None or c[0].split("/")[0].lower() not in followed:
            out.append({"re": _rx(None if rx is None else rx + " / .+"), "whole": _rx(None if rxw is None else rxw + " / .+"),
                        "label": label + " / *", "src": f"{repo}/{fname} job '{jid}'", "token": None,
                        "steps": set(), "nokey": None, "uses": uses})
            continue
        out += _entries(run, c[0], c[1], c[2], cache, None if rx is None else rx + " / ", label + " / ",
                        path + (link,), depth + 1, None if rxw is None else rxw + " / ")
    return out


def _line(link: tuple) -> str:
    repo, fname, jid, _, _, lines = link
    n = next((i for i, ln in enumerate(lines, 1) if re.match(rf"^\s{{2}}{re.escape(jid)}\s*:", ln)), None)
    return f"{repo}/.github/workflows/{fname}" + (f":{n}" if n else "")


# ── reading runs ─────────────────────────────────────────────────────────────────────────────
def _all(run: R.Run, path: str, key: str) -> list:
    """Every page of a listing that carries total_count. Short = did not look. The FIRST page's count is
    the claim: past the runs API's ceiling GitHub answers 200 with total_count 0 and no runs (read live,
    R6-5), so a later page's count is never trusted to lower it."""
    out: list = []
    page, first = 1, None
    while True:
        got = R._api(run, f"{path}&per_page={PAGE}&page={page}")
        n, batch = got.get("total_count"), got.get(key)
        if not isinstance(n, int) or not isinstance(batch, list):
            raise Blind(f"{path}: no total_count / {key} - not read")
        first = n if first is None else first
        out += batch
        if len(out) >= first or not batch:
            break
        page += 1
    if len(out) < first:
        raise Blind(f"{path}: listed {len(out)} of {first} (page {page} answered total_count {n}) - not read")
    return out


_FULL = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?")


def _utc(iso) -> dt.datetime | None:
    """A FULL date-time (seconds included) -> aware UTC, else None = unreadable (R7-F6: a date alone
    parsed as midnight). The callers turn an unreadable time into exit 2."""
    return R._utc(iso) if isinstance(iso, str) and _FULL.fullmatch(iso) else None


def _halves(what: str, since: dt.datetime, until: dt.datetime) -> tuple[tuple, tuple]:
    """[since, until] -> two closed halves; under two seconds there is nothing left to split."""
    if (until - since).total_seconds() < 2:
        raise Blind(f"{what}, within one second - it cannot be split further, NOT READ")
    mid = since + dt.timedelta(seconds=(until - since).total_seconds() // 2)
    return (since, mid), (mid + dt.timedelta(seconds=1), until)


def _runs(run: R.Run, base: str, status: str, since: dt.datetime, until: dt.datetime) -> list:
    """EVERY run of `status` created in [since, until]. Over SEARCH_MAX the range is split in halves and
    each walked (round 5: the gate never asks the operator to narrow its evidence)."""
    q = f"created={R._iso(since)}..{R._iso(until)}"
    n = R._count(run, base, q, status)
    if n > SEARCH_MAX:
        a, b = _halves(f"{base}: {n} {status} runs created (over the API's {SEARCH_MAX})", since, until)
        return _runs(run, base, status, *a) + _runs(run, base, status, *b)
    return _all(run, f"{base}?status={status}&{q}", "workflow_runs") if n else []


def execution(j: dict, names: set[str], where: str) -> tuple[str, str] | None:
    """One EXECUTION of a token job (run id + attempt + job) -> (kind, finding) or None. Pure.

    None    no token needed: the job was skipped, or it went green with its token step skipped by its own `if:`.
    ran     its token step ran (success / failure): it holds records -- good or bad, judged by them.
    never   NO record, and the job never entered its token step: it died before it (`Set up job`, an
            earlier step), concluded non-success with `steps: []`, or was cancelled first. Clearable.
    during  NO record, and the job stopped WHILE its token step ran (the step cancelled, or left with no
            conclusion in a job that ended): which token acted is unknown. Never clearable.
    A job that went green with NO step listed cannot be told, and a token-named job that ran steps of
    which none is its token step is renamed: both raise Blind (R6-1/2/3), as does a job with NO
    conclusion (R7-F3). ANY stopped token step makes it `during`, whatever its other steps did (R7-F2)."""
    concl = j.get("conclusion")
    if concl == "skipped":
        return None
    if concl is None:  # R7-F3: its run completed, the job says nothing -- it cannot be judged
        raise Blind(f"{where}: the job has no conclusion in a completed run - NOT READ")
    steps = [s for s in j.get("steps") or [] if isinstance(s, dict)]
    tok = [s for s in steps if s.get("name") in names]
    # R7-F2: decided BEFORE `ran` -- a stopped token step makes the job `during` whatever its others did
    stopped = [s.get("conclusion") for s in tok if s.get("conclusion") not in (*R._RAN, "skipped")]
    if not stopped and any(s.get("conclusion") in R._RAN for s in tok):
        return "ran", ""
    if stopped:
        return "during", (f"{where}: token job CANCELLED during its token step - which token acted is unknown"
                          if "cancelled" in stopped else
                          f"{where}: the job ended ({concl}) while its token step was running (step conclusion "
                          f"{stopped[0]}) - NO pr-token record, never cleared")
    if not steps:
        if concl == "success":
            raise Blind(f"{where}: the job went green with no step listed - whether its token step ran cannot "
                        "be told, NOT READ")
        return "never", (f"{where}: the job concluded {concl} with no step listed - it never reached its token "
                         "step, NO pr-token record")
    if tok and concl == "success":
        return None
    if not tok and any(s.get("name") not in R._FRAME and s.get("conclusion") not in (None, "skipped") for s in steps):
        raise Blind(f"{where}: a token job ran steps and none is a known token step - renamed? NOT READ")
    bad = next((s.get("name") for s in steps if s.get("conclusion") == "failure"), concl)
    return "never", (f"{where}: the job started and never reached its token step (stopped in '{bad}') - NO "
                     "pr-token record")


def read_run(run: R.Run, slug: str, fname: str, r: dict, entries: list[dict]) -> tuple[list[tuple[str, dict]], str | None]:
    """One run -> ([(token job label, event)] for EVERY job of EVERY attempt, a run-level finding or
    None). A job the model cannot name is COULD NOT LOOK (round 5, finding 5). Each event carries its
    JOB's own times (started_at / completed_at), never the run's creation (R6-1)."""
    url, at = r.get("html_url"), r.get("created_at")
    js = _all(run, f"repos/{slug}/actions/runs/{r['id']}/jobs?filter=all", "jobs")
    if not js and r.get("conclusion") == "failure":
        return [], f"{fname} {url}: run failed with no job - no token job could start, NO pr-token record"
    dyn = sorted({f"{e['src']} ({e['label']!r})" for e in entries if e["re"] is None})
    out = []
    for j in js:
        name = str(j.get("name") or "")
        hits = [e for e in entries if e["re"] is not None and e["re"].fullmatch(name)]
        tok = [e for e in hits if e["token"]]
        if not tok and not any(e["token"] is False for e in hits):
            inside = next((e["uses"] for e in hits if e["token"] is None), None)
            raise Blind(f"{fname} {url}: job '{name}' is not a job this workflow can show at the refs it pins"
                        + (f" (it ran inside {inside}, which this gate does not read)" if inside else "")
                        + (f" ({'; '.join(dyn)}: named by an expression, which cannot be "
                           "matched statically)" if dyn else "") + " - COULD NOT LOOK")
        if not tok:
            alone = [e for e in hits if e["token"] is False]
            if all(e["uses"] for e in alone) and any(s.get("name") not in R._FRAME and s.get("conclusion")
                                                     not in (None, "skipped") for s in j.get("steps") or []):
                raise Blind(f"{fname} {url}: job '{name}' ran steps, and the only job it can be is a reusable "
                            "call shown as its caller alone (a skipped call runs none) - a callee job renamed? "
                            "COULD NOT LOOK")
            continue
        if len({(e["label"], e["src"]) for e in tok}) > 1:
            raise Blind(f"{fname} {url}: job '{name}' matches {len(tok)} token jobs "
                        f"({'; '.join(sorted(e['src'] for e in tok))}) - which one ran cannot be told, COULD NOT LOOK")
        e = tok[0]
        where = f"{fname} job '{name}' {url}"
        v = execution(j, e["steps"], where)
        if not v:
            continue
        start, end = _utc(j.get("started_at")), _utc(j.get("completed_at"))  # None when unreadable
        if v[0] == "ran":
            steps = [s for s in j.get("steps") or [] if isinstance(s, dict) and s.get("name") in e["steps"]]
            d = _all_records(run, slug, j, R.judge_one(run, slug, fname, j, "ran", url, at),
                             sum(1 for s in steps if s.get("conclusion") in R._RAN), where)
        else:
            if start is None and end is None:
                raise Blind(f"{where}: no record and no readable started_at / completed_at - it cannot be ordered "
                            "against a newer record, NOT READ")
            d = {"at": at, "run": url, "records": [], "drift": [], "findings": [v[1]]}
        out.append((e["label"], {**d, "run_id": r["id"], "attempt": int(j.get("run_attempt") or 1), "job": name,
                                 "kind": v[0], "start": start, "end": end,
                                 "truncated": e["whole"] is None or not e["whole"].fullmatch(name)}))
    return out, None


def _all_records(run: R.Run, slug: str, j: dict, d: dict, ran: int, where: str) -> dict:
    """A job whose token step ran N times holds N records: fewer in the annotations -> the log too;
    still fewer -> a token step ran with NO record (round 5, finding 9)."""
    if len(d["records"]) >= ran:
        return d
    rc, log = run(["gh", "run", "view", "-R", slug, "--job", str(j["id"]), "--log"])
    if rc != 0:
        raise Blind(f"{where}: {ran} token step(s) ran, {len(d['records'])} record annotation(s), and the log is "
                    f"unreadable: {log.strip()[:120]}")
    jf, jr = R.judge_job(slug, where, R.pr_token.records_in_log(log))
    if len(jr) > len(d["records"]):
        d = {**d, "findings": jf, "records": [R._compact(x) for x in jr], "drift": R.drift_of(jf)}
    if len(d["records"]) < ran:
        d = {**d, "findings": d["findings"] + [f"{where}: {ran} token step(s) ran, {len(d['records'])} record(s) - a "
                                               "token step ran with NO pr-token record"]}
    return d


def _each(fn: Callable, items: list) -> list:
    """fn over items on WORKERS threads, results in order. The first failure cancels what has not
    started and is raised -- a Budget or Blind in one run is the gate's answer, never a partial READY.
    The pool is pr_token_records.each, the one the audit reads its repos on (2026-11-28)."""
    return R.each(fn, items, WORKERS)


def _tally(run: R.Run, base: str, fname: str, since: dt.datetime, until: dt.datetime) -> tuple:
    """[since, until] -> (runs, skipped runs, completed runs no filter lists, runs in flight, every run).
    A status-filtered total_count stops at COUNT_CAP (R6-6): a part counting at the cap is SPLIT in
    halves by the same path as the listing's ceiling, until each part counts under it; a count that
    still disagrees with what was listed is a count that moved."""
    done, every = R._completed(run, base, f"created={R._iso(since)}..{R._iso(until)}", fname)
    if max(done, every) >= COUNT_CAP:
        a, b = _halves(f"{fname}: {max(done, every)} runs created (the API counts no more than {COUNT_CAP}): the "
                       "window holds more runs than the API will count", since, until)
        x, y = _tally(run, base, fname, *a), _tally(run, base, fname, *b)
        return tuple(p + q for p, q in zip(x, y, strict=True))
    runs: list[dict] = []
    for c in R.CONCLUSIONS:
        runs += _runs(run, base, c, since, until)
    skipped = _runs(run, base, "skipped", since, until)
    odd = done - len(runs) - len(skipped)
    if odd < 0:
        raise Blind(f"{fname}: the window's counts moved during the walk ({done} completed, {len(runs)} listed + "
                    f"{len(skipped)} skipped) - run the gate again")
    return runs, skipped, odd, every - done, every


def walk(run: R.Run, slug: str, fname: str, entries: list[dict], since: dt.datetime, until: dt.datetime) -> dict:
    """EVERY run of `fname` created in [since, until] -> {walked, skipped, reread, events: {token job:
    [event]}, general: [findings not of one job]}. Raises Blind on anything unread."""
    base = f"repos/{slug}/actions/workflows/{fname}/runs"
    runs, skipped, odd, inflight, every = _tally(run, base, fname, since, until)
    if every == 0 and not R._count(run, base, "exclude_pull_requests=true", "completed"):
        raise Blind(f"{fname}: GitHub returned no completed run at all - nothing to read")
    reread = [r for r in skipped if int(r.get("run_attempt") or 1) > 1]  # an earlier attempt may hold records
    order = sorted(runs + reread, key=lambda x: str(x.get("created_at")), reverse=True)
    events: dict[str, list[dict]] = {}
    general: list[str] = []
    for (judged, nojob) in _each(lambda r: read_run(run, slug, fname, r, entries), order):
        if nojob:
            general.append(nojob)
        for n, d in judged:
            events.setdefault(n, []).append(d)
    if odd:
        general.append(f"{fname}: {odd} completed run(s) in the window ended with a conclusion the runs API cannot "
                       "filter (startup_failure?) - unread, and no token job starts in one")
    if inflight:
        general.append(f"{fname}: {inflight} run(s) created in the window are still in flight - unread; "
                       "run the gate again once they complete")
    return {"walked": len(runs), "skipped": len(skipped), "reread": len(reread), "events": events, "general": general}


# ── judging ──────────────────────────────────────────────────────────────────────────────────
def fits(r: dict) -> bool:
    """One record against mode=app: the canary minted, or the job acted as the App. Pure."""
    return r.get("app") == "minted" or r.get("source") == "app"


_EPOCH = dt.datetime.min.replace(tzinfo=dt.UTC)


def _when(e: dict) -> tuple:
    """An execution's place in time: its JOB's start (else its end), never the run's creation."""
    return (e["start"] or e["end"] or _EPOCH, e["end"] or e["start"] or _EPOCH, e["run_id"], e["attempt"])


def judge_job(evs: list[dict]) -> tuple[list[str], list[dict], list[dict], list[str]]:
    """One token job's executions, oldest first by JOB time -> (findings, records not fitting, records,
    cleared). A `never` execution (no record, its token step never entered) is cleared ONLY by a GOOD
    execution (ran, records, all fitting, no finding) of the SAME job -- the same full name, so one
    matrix leg never clears another (R6-8) -- whose job STARTED after it ended (its start when the end is
    unreadable). A good one whose start is unreadable cannot be ordered: Blind. Every other finding
    stands whatever came after (round 5 D4, R6-1/2/3). A job whose matrix name GitHub TRUNCATED is
    never cleared: the shown name no longer says which leg it is. Pure."""
    order = sorted(evs, key=_when)
    good = [e for e in order if e["kind"] == "ran" and not e["findings"] and e["records"]
            and all(fits(r) for r in e["records"])]
    fs: list[str] = []
    cleared: list[str] = []
    for e in order:
        if e["kind"] != "never":
            fs += e["findings"]
            continue
        if e.get("truncated"):
            fs += [f"{x} - its matrix name is TRUNCATED by GitHub, so no record can be shown to be the SAME leg: "
                   "never cleared" for x in e["findings"]]
            continue
        same = [g for g in good if g["job"] == e["job"]]
        ref = max(t for t in (e["end"], e["start"]) if t)  # R7-F1: the LATEST readable (end < start seen live)
        later = [g for g in same if g["start"] is not None and g["start"] > ref]
        if later:
            cleared.append(f"run {e['run_id']} never reached the token step, cleared by newer run {later[0]['run_id']} "
                           f"(job started {R._iso(later[0]['start'])}, after {R._iso(ref)})")
        elif any(g["start"] is None for g in same):
            raise Blind(f"{e['findings'][0]}; a good record of job '{e['job']}' has no readable started_at - it "
                        "cannot be ordered against it, NOT READ")
        else:
            fs += e["findings"]
    recs = [r for e in order for r in e["records"]]
    return fs, [r for r in recs if not fits(r)], recs, cleared


def _judge_flow(fname: str, es: list[dict], events: dict[str, list[dict]], why: list[str], cleared: list[str],
                never: list[str]) -> list[str]:
    """One workflow's token jobs, judged: findings into `why`, cleared notes into `cleared`, jobs with no run
    in the window into `never`. Returns 'job xN' for every job that ran."""
    per = []
    for n in sorted({e["label"] for e in es if e["token"]}):
        evs = events.get(n, [])
        fs, bad, recs, cl = judge_job(evs)
        why += fs[:3] + ([f"{fname} job '{n}': +{len(fs) - 3} more finding(s) like these"] if len(fs) > 3 else [])
        cleared += [f"{fname} job '{n}': {x}" for x in cl]
        if bad:
            r0 = bad[-1]
            why.append(f"{fname} job '{n}': {len(bad)} of {len(recs)} record(s) do not fit mode=app (newest: "
                       f"source={r0.get('source')} mode={r0.get('mode')} app={r0.get('app')}) - the App canary has "
                       f"not minted (does the caller pass {R.APP_KEY}?)")
        runs_n = len({d["run_id"] for d in evs})
        if runs_n:
            per.append(f"{n} x{runs_n}")
        else:
            never.append(f"{fname}:{n}")
    return per


def prove(run: R.Run, slug: str, allow_unexercised: bool, window_h: int | None,
          now: dt.datetime) -> tuple[int, list[str]]:
    """One repo -> (0 READY | 1 NOT READY, lines). Raises Blind / Drift / ArgError for exit 2."""
    name = slug.split("/")[-1]
    heads = _heads(run, slug)
    cache = {(slug.lower(), f, "HEAD"): (_parse(f"{slug}/{f}", t), t.splitlines()) for f, t in heads.items()}
    flows: dict[str, tuple[dict, list[dict]]] = {}
    for fname in sorted(heads):
        doc = cache[(slug.lower(), fname, "HEAD")][0]
        if set(secret_wiring.triggers(doc)) - {"workflow_call"}:
            es = _entries(run, slug, fname, "HEAD", cache)
            if any(e["token"] for e in es):
                flows[fname] = (doc, es)
    if not flows:
        raise Blind(f"no workflow of {slug} reaches a pr-token step at the refs it pins - nothing to prove (the "
                    "action path renamed?)")
    why: list[str] = []
    for link in sorted({e["nokey"][:4]: e["nokey"] for _, es in flows.values() for e in es
                        if e["token"] and e["nokey"]}.values(), key=lambda x: x[:3]):
        why.append(f"{_line(link)} job '{link[2]}' calls {link[3]} without passing {R.APP_KEY} - the App key never "
                   "reaches the token step")
    until = now - dt.timedelta(minutes=SETTLE_MIN)
    floor = _utc(R.CONTRACT_SINCE)
    heads_out, never, cleared, starts = [], [], [], []
    ran_any, walked, skipped, reread = False, 0, 0, 0
    for fname, (doc, es) in sorted(flows.items()):
        b, problem = R.bound_h(doc)
        if problem:
            raise Blind(f"{fname}: {problem} - its default window is unknown")
        default = b if "schedule" in secret_wiring.triggers(doc) else WINDOW_EVENT_H
        if window_h is not None and window_h < default:
            raise ArgError(f"--window-h {window_h} is below {fname}'s default {default}h - the window only widens")
        win = max(default, window_h or 0)
        since = max(until - dt.timedelta(hours=win), floor)
        starts.append(since)
        got = walk(run, slug, fname, es, since, until) if since < until else \
            {"walked": 0, "skipped": 0, "reread": 0, "events": {}, "general": []}
        drifted = [x for evs in got["events"].values() for d in evs for x in d["drift"]]
        if drifted:
            raise Drift(f"{len(drifted)} record(s) this gate cannot judge, e.g. {drifted[0][:200]}")
        walked, skipped, reread = walked + got["walked"], skipped + got["skipped"], reread + got["reread"]
        why += got["general"]
        per = _judge_flow(fname, es, got["events"], why, cleared, never)
        ran_any = ran_any or bool(per)
        clipped = " (clipped to the contract start)" if since > until - dt.timedelta(hours=win) else ""
        heads_out.append(f"{fname} [{win}h{clipped}]: {', '.join(per) or 'no token job ran'}")
    if never and (not allow_unexercised or not ran_any):
        why.append(f"unexercised (did not run in the window): {', '.join(never)}")
    window = (f"window {R._iso(min(starts))}..{R._iso(until)}, {walked} run(s) walked (+{skipped} skipped, counted"
              + (f"; {reread} re-run skipped run(s) read" if reread else "") + ")")
    if why:
        return 1, [f"NOT READY for mode=app {name} ({window})", *[f"  - {x}" for x in why]]
    tail = (f"; {'; '.join(cleared)}" if cleared else "") + \
           (f"; waived: no run in window: {', '.join(never)}" if never else "")
    return 0, [f"READY for mode=app (PAT fallback stays) {name}: {window}; every record app=minted or source=app - "
               + "; ".join(heads_out) + f" - key+installation proven by canary, permission set NOT proven{tail}; {LIMITS}"]


# ── the CLI ──────────────────────────────────────────────────────────────────────────────────
def _gh(cmd: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=45, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return p.returncode, p.stdout if p.returncode == 0 else (p.stderr or p.stdout)


def repos_file(path: str, owner: str | None = None) -> list[str]:
    """The CLI's registry (ci_kit.ghplane.registry: one repo a line, `#` comments, `-` = stdin). A
    RegistryError (a ValueError) is bad arguments, exit 2."""
    return registry_file.read(path, owner)


def gate_main(argv: list[str], run: R.Run | None = None, registry: Callable[[], list[str] | None] | None = None,
              now: dt.datetime | None = None, clock: Callable[[], float] = time.monotonic,
              out: Callable[[str], None] = print) -> int:
    """The CLI. Never reads or writes pr_token_records' state file. EVERYTHING, printing included,
    is inside the guard: a line the console cannot encode is printed escaped; a crash is exit 2."""
    def emit(x: str) -> None:
        try:
            out(x)
        except UnicodeError:
            out(x.encode("ascii", "backslashreplace").decode("ascii"))
    try:
        return _gate(argv, run, registry, now, clock, emit)
    except Exception as e:  # noqa: BLE001 - a crashed gate must not say READY, nor exit 1
        try:
            emit(f"COULD NOT LOOK: CRASHED {type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001, S110 - nothing left to print with; the exit code still says it
            pass
        return 2


def _gate(argv: list[str], run: R.Run | None, registry: Callable[[], list[str] | None] | None,
          now: dt.datetime | None, clock: Callable[[], float], emit: Callable[[str], None]) -> int:
    try:
        a, slug = parse_args(argv)
        if a.mode == "app-required":
            emit(NOT_IMPLEMENTED)
            return 2
        if registry is None and a.repos_file is None:
            raise ArgError("no repo registry: pass --repos-file FILE (every repo whose workflows can reach the token)")
        reg = registry() if registry is not None else repos_file(a.repos_file, a.owner)
        if not reg:
            raise ArgError("the repo registry is unreadable or lists no repo")
        if slug.lower() not in {str(s).lower() for s in reg}:
            raise ArgError(f"{slug} is not in the repo registry")
    except (ArgError, OSError, ValueError) as e:
        emit(f"COULD NOT LOOK: bad arguments {argv}: {e} ({USAGE})")
        return 2
    t0, calls, lock = clock(), [0], threading.Lock()
    base = run or _gh

    def counted(cmd: list[str]) -> tuple[int, str]:
        with lock:
            calls[0] += 1
        return base(cmd)
    name = slug.split("/")[-1]
    try:
        rc, lines = prove(R.budgeted(counted, t0 + GATE_BUDGET_S, clock), slug, a.allow_unexercised, a.window_h,
                          now or dt.datetime.now(dt.UTC))
    except ArgError as e:
        rc, lines = 2, [f"COULD NOT LOOK: bad arguments {argv}: {e} ({USAGE})"]
    except Drift as e:
        rc, lines = 2, [f"COULD NOT LOOK {name}: a pr-token record the pinned ci-kit cannot read - {e}"]
    except Blind as e:  # Budget is a Blind: a spent budget is never a partial READY
        rc, lines = 2, [f"COULD NOT LOOK {name}: {type(e).__name__}: {e}"]
    except Exception as e:  # noqa: BLE001 - a crashed gate must not say READY
        rc, lines = 2, [f"COULD NOT LOOK {name}: CRASHED {type(e).__name__}: {e}"]
    for x in lines:
        emit(x)
    emit(f"  rule: {GATE_RULE}")
    emit(f"  read: {calls[0]} gh call(s) in {clock() - t0:.0f}s")
    return rc


def selftest() -> list[str]:
    """The cases live in pr_token_gate_selftest.py (over pr_token_records' fake GitHub)."""
    from ci_kit.ghplane import pr_token_gate_selftest

    return pr_token_gate_selftest.cases()


def main(argv: list[str], **kw) -> int:
    """`--selftest`, or the gate. Ctrl-C is COULD NOT LOOK, exit 2 -- never 1 (NOT READY)."""
    try:
        if argv == ["--selftest"]:
            fails = selftest()
            for x in fails:
                print(f"  SELFTEST FAIL: {x}")
            print(f"pr_token_gate: selftest {'FAILED' if fails else 'OK'}")
            return 1 if fails else 0
        return gate_main(argv, **kw)
    except KeyboardInterrupt:
        print("pr_token_gate: COULD NOT LOOK: CRASHED KeyboardInterrupt", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
