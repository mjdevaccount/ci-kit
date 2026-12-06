#!/usr/bin/env python3
"""Estimate billable GitHub Actions minutes per workflow and per JOB, from job timings.

WHY THIS EXISTS, measured 2026-09-27. A month's Actions bill was $60 net and one repo was
8,187 of the billed minutes (63%). The billing API (`users/<u>/settings/billing/usage`) answers
"how much" per REPO and needs the `user` scope; it cannot say WHICH JOB. A job-level sample did:
~23% of app's minutes were per-job ROUNDING on tiny jobs (`detect`, gitleaks, image
promote/cleanup, pr-autoupdate, each ~1 billed minute for a few seconds of work, 240+ times).
That is invisible at the repo level and obvious here.

THE RULE IT ENCODES: GitHub-hosted runners bill each JOB rounded UP to the whole minute. So
`ceil(completed_at - started_at)` per job, summed. A skipped job has no runner and bills 0; a job
with no start/finish (queued, cancelled before a runner) bills 0 here too. Self-hosted runners
bill nothing -- jobs whose labels include `self-hosted` are counted separately, never in the
billable total, so the number stays honest once self-hosted runners carry part of the load.

THIS IS AN ESTIMATE, and it says what of: Linux-hosted minutes at the 1x multiplier. Windows (2x)
and macOS (10x) jobs are reported under their label, unmultiplied. The billed number lives in the
billing API; this is the per-job decomposition of it.

WINDOWS. The runs list filtered by `created=` returns at most 1,000 runs per query, so the window
is fetched ONE DAY AT A TIME; a day that itself holds 1,000 runs is reported as truncated (exit 2)
rather than silently undercounted.

EXIT: 0 measured; 2 did not finish looking (a runs page or a jobs page failed, or a day hit the
1,000 cap). A partial number is printed either way, labelled INCOMPLETE -- never as a clean one.

    ci-gh-minutes --repo OWNER/app --since 2026-09-24T00:00Z --until 2026-09-27T12:00Z
    ci-gh-minutes --repo OWNER/app --days 3.5                  # ending now
    ci-gh-minutes --repo OWNER/app --days 3.5 --jobs 25 --json
    ci-gh-minutes --selftest
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

RUNS_CAP = 1000  # GitHub's ceiling on a created=-filtered runs listing


def parse_ts(s: str) -> datetime:
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def billed_minutes(job: dict) -> int:
    """Minutes GitHub bills for one job: whole minutes, rounded UP; 0 if it never ran."""
    if job.get("conclusion") == "skipped":
        return 0
    a, b = job.get("started_at"), job.get("completed_at")
    if not a or not b:
        return 0
    secs = (parse_ts(b) - parse_ts(a)).total_seconds()
    return math.ceil(secs / 60) if secs > 0 else 0


def is_self_hosted(job: dict) -> bool:
    return "self-hosted" in (job.get("labels") or [])


def aggregate(runs_with_jobs: list[tuple[dict, list[dict]]]) -> dict:
    """Pure: fold (run, jobs) pairs into the report dict. No I/O, so the selftest reaches it."""
    wf = collections.defaultdict(lambda: {"runs": 0, "min": 0})
    job = collections.defaultdict(lambda: {"jobs": 0, "min": 0, "secs": 0.0})
    event = collections.Counter()
    label = collections.Counter()
    total = self_hosted = 0
    for run, jobs in runs_with_jobs:
        name = run.get("name") or "?"
        wf[name]["runs"] += 1
        for j in jobs:
            m = billed_minutes(j)
            if m == 0:
                continue
            if is_self_hosted(j):
                self_hosted += m
                continue
            secs = (parse_ts(j["completed_at"]) - parse_ts(j["started_at"])).total_seconds()
            wf[name]["min"] += m
            key = f"{name} / {j.get('name') or '?'}"
            job[key]["jobs"] += 1
            job[key]["min"] += m
            job[key]["secs"] += secs
            event[run.get("event") or "?"] += m
            label[",".join(j.get("labels") or []) or "?"] += m
            total += m
    # rounding loss: billed minus actual runtime, the thing folding tiny jobs recovers
    rounding = sum(v["min"] - v["secs"] / 60 for v in job.values())
    return {
        "runs": sum(v["runs"] for v in wf.values()),
        "billable_min": total,
        "self_hosted_min": self_hosted,
        "rounding_min": round(rounding),
        "by_workflow": dict(wf),
        "by_job": {k: {**v, "secs": round(v["secs"])} for k, v in job.items()},
        "by_event": dict(event),
        "by_label": dict(label),
    }


def gh_json(path: str) -> dict | None:
    r = subprocess.run(["gh", "api", path], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def day_slices(since: datetime, until: datetime):
    t = since
    while t < until:
        u = min(t + timedelta(days=1), until)
        yield t, u
        t = u


def iso(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_runs(repo: str, since: datetime, until: datetime, problems: list[str]) -> list[dict]:
    runs: dict[int, dict] = {}
    for a, b in day_slices(since, until):
        got = page = 0
        while True:
            page += 1
            d = gh_json(f"repos/{repo}/actions/runs?created={iso(a)}..{iso(b)}"
                        f"&per_page=100&page={page}")
            if d is None:
                problems.append(f"runs page {page} for {iso(a)}..{iso(b)} failed")
                break
            rs = d.get("workflow_runs", [])
            for r in rs:
                # a run created exactly on a slice boundary appears in both slices
                if since <= parse_ts(r["created_at"]) < until:
                    runs[r["id"]] = r
            got += len(rs)
            if len(rs) < 100:
                break
        if got >= RUNS_CAP:
            problems.append(f"{iso(a)}..{iso(b)} hit the {RUNS_CAP}-run listing cap: undercounted")
    return list(runs.values())


def fetch_jobs(repo: str, run: dict) -> tuple[dict, list[dict] | None]:
    jobs: list[dict] = []
    page = 0
    while True:
        page += 1
        # filter=all: a re-run's earlier attempts were billed too
        d = gh_json(f"repos/{repo}/actions/runs/{run['id']}/jobs"
                    f"?filter=all&per_page=100&page={page}")
        if d is None:
            return run, None
        js = d.get("jobs", [])
        jobs += js
        if len(js) < 100:
            return run, jobs


def measure(repo: str, since: datetime, until: datetime, workers: int) -> tuple[dict, list[str]]:
    problems: list[str] = []
    runs = fetch_runs(repo, since, until, problems)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        pairs = list(ex.map(lambda r: fetch_jobs(repo, r), runs))
    failed = [r["id"] for r, js in pairs if js is None]
    if failed:
        problems.append(f"{len(failed)} run(s) whose jobs could not be read, e.g. {failed[:3]}")
    rep = aggregate([(r, js) for r, js in pairs if js is not None])
    days = (until - since).total_seconds() / 86400
    rep.update(repo=repo, since=iso(since), until=iso(until), days=round(days, 3),
               min_per_day=round(rep["billable_min"] / days, 1) if days else None)
    return rep, problems


def render(rep: dict, top_jobs: int, problems: list[str]) -> str:
    out = []
    tag = "INCOMPLETE " if problems else ""
    out.append(f"{tag}{rep['repo']}: {rep['billable_min']} billable min (hosted, ceil per job) · "
               f"{rep['runs']} runs · {rep['days']} d = {rep['min_per_day']} min/day · "
               f"rounding ~{rep['rounding_min']} min · self-hosted {rep['self_hosted_min']} min")
    out.append(f"  window {rep['since']} .. {rep['until']}")
    out.append("  by workflow:")
    for k, v in sorted(rep["by_workflow"].items(), key=lambda x: -x[1]["min"]):
        out.append(f"    {v['min']:6d} min  {v['runs']:4d} runs  {k}")
    out.append(f"  by job (top {top_jobs}; billed / jobs / actual):")
    for k, v in sorted(rep["by_job"].items(), key=lambda x: -x[1]["min"])[:top_jobs]:
        out.append(f"    {v['min']:6d} min  {v['jobs']:4d} jobs  {v['secs'] / 60:7.1f} actual  {k}")
    out.append("  by event: " + ", ".join(f"{k} {v}" for k, v in
                                          sorted(rep["by_event"].items(), key=lambda x: -x[1])))
    out.append("  by runner: " + ", ".join(f"{k} {v}" for k, v in
                                           sorted(rep["by_label"].items(), key=lambda x: -x[1])))
    for p in problems:
        out.append(f"  BLIND: {p}")
    return "\n".join(out)


def selftest() -> int:
    def j(name, secs, **kw):
        a = datetime(2026, 9, 27, 12, 0, tzinfo=UTC)
        return {"name": name, "started_at": iso(a),
                "completed_at": iso(a + timedelta(seconds=secs)), **kw}

    fails = []

    def check(what, got, want):
        if got != want:
            fails.append(f"{what}: got {got!r}, want {want!r}")

    check("4s job bills 1 min", billed_minutes(j("x", 4)), 1)
    check("60s job bills 1 min", billed_minutes(j("x", 60)), 1)
    check("61s job bills 2 min", billed_minutes(j("x", 61)), 2)
    check("skipped bills 0", billed_minutes(j("x", 30, conclusion="skipped")), 0)
    check("never started bills 0", billed_minutes({"name": "x", "started_at": None}), 0)
    check("zero-length bills 0", billed_minutes(j("x", 0)), 0)
    rep = aggregate([
        ({"name": "CI", "event": "pull_request"},
         [j("detect", 5, labels=["ubuntu-latest"]), j("unit tests", 200, labels=["ubuntu-latest"])]),
        ({"name": "CI", "event": "push"}, [j("unit tests", 170, labels=["ubuntu-latest"])]),
        ({"name": "image", "event": "workflow_run"},
         [j("build-push", 90, labels=["self-hosted", "box2"])]),
    ])
    check("total excludes self-hosted", rep["billable_min"], 1 + 4 + 3)
    check("self-hosted counted apart", rep["self_hosted_min"], 2)
    check("runs counted", rep["runs"], 3)
    check("per-job key", rep["by_job"]["CI / unit tests"]["min"], 7)
    check("per-job count", rep["by_job"]["CI / unit tests"]["jobs"], 2)
    check("by event", rep["by_event"], {"pull_request": 5, "push": 3})
    # rounding: detect 1 - 5/60, unit 4 - 200/60 + 3 - 170/60
    check("rounding loss", rep["rounding_min"], round(8 - 375 / 60))
    check("slice boundaries", [(iso(a), iso(b)) for a, b in day_slices(
        parse_ts("2026-09-24T00:00Z"), parse_ts("2026-09-25T12:00Z"))],
        [("2026-09-24T00:00:00Z", "2026-09-25T00:00:00Z"),
         ("2026-09-25T00:00:00Z", "2026-09-25T12:00:00Z")])
    check("naive ts is UTC", parse_ts("2026-09-24T00:00").tzinfo, UTC)
    for f in fails:
        print(f"FAIL {f}")
    print(f"selftest: {'FAIL' if fails else 'OK'} ({len(fails)} failure(s))")
    return 1 if fails else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", action="append", help="OWNER/NAME slug (repeatable)")
    ap.add_argument("--since", help="window start, ISO (UTC if no offset)")
    ap.add_argument("--until", help="window end, ISO (default now)")
    ap.add_argument("--days", type=float, help="window length; with --since or ending --until/now")
    ap.add_argument("--jobs", type=int, default=15, help="top N jobs to print")
    ap.add_argument("--workers", type=int, default=16, help="parallel jobs-page fetches")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not a.repo:
        ap.error("--repo is required")
    bad = [r for r in a.repo if r.count("/") != 1]
    if bad:
        ap.error(f"--repo takes OWNER/NAME slugs, got {bad}")
    until = parse_ts(a.until) if a.until else datetime.now(UTC)
    if a.since:
        since = parse_ts(a.since)
        if a.days and not a.until:
            until = since + timedelta(days=a.days)
    elif a.days:
        since = until - timedelta(days=a.days)
    else:
        ap.error("give --since or --days")
    rc = 0
    reports = []
    for repo in a.repo:
        rep, problems = measure(repo, since, until, a.workers)
        rep["problems"] = problems
        reports.append(rep)
        if problems:
            rc = 2
        if not a.json:
            print(render(rep, a.jobs, problems))
    if a.json:
        print(json.dumps(reports, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
