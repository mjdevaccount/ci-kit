"""hosted_minutes' selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`hosted_minutes.selftest()` calls `run()`; the fixtures are module-level so every section reads the
same fleet: owner `o`, a pools repo, one external pool, and the 2026-11-06 billing day.
"""
from __future__ import annotations

import datetime as dt
import json

from ci_kit.ghplane import hosted_spend
from ci_kit.ghplane.hosted_minutes import (
    Config,
    gather,
    jobs_text,
    minutes_row,
    name_jobs,
    pool_map,
    queued_runs,
    render_paths,
    repo_pools,
    repo_row,
    runner_os,
    set_switches,
    top_jobs,
    with_external,
)

T = Config(owner="o", pools_repo="infra",
           external_pools={"CI_EXT_RUNNER": ("runner-host scripts/ext-runner.sh", {"tools"})})
NOW = dt.datetime(2026, 11, 7, 15, 10, tzinfo=dt.UTC)
DAY = dt.date(2026, 11, 6)


def it(repo, sku, q, net=0.0):
    return {"product": "actions", "sku": sku, "repositoryName": repo, "quantity": q, "netAmount": net}


def _ago(minutes: float) -> str:
    return (NOW - dt.timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")

# THE CASE: Nov 6, 1,918 hosted Linux minutes and $10.12 billed.
NOV6 = [it("app", "Actions Linux", 900, 5.0), it("lib-pub", "Actions Linux", 300),
        it("infra", "Actions Linux", 718, 5.12), it("tools", "Actions Windows", 132, 1.17),
        {"product": "actions", "sku": "Actions storage", "repositoryName": "x", "quantity": 9e9}]
HOME = {sw: ("host/ci-runners.json", {"app"}) for sw in ("CI_RUNNER", "CI_SEALED_WIN_RUNNER")}
# the map is DERIVED from the renders (review 927: a hand map missed CI_RUNNER_HEAVY/LIGHT/MAIN and
# matched the POOL name, app-heavy, against the repo): each pool's variable + gh_repo
RENDERS = {"host/ci-runners.json": {"pools": [
               {"repo": "app", "gh_repo": "app", "variable": "CI_RUNNER"},
               {"repo": "app-heavy", "gh_repo": "app", "variable": "CI_RUNNER_HEAVY"}]},
           "host/ci-runners-sealed.json": {"pools": [
               {"repo": "tools", "gh_repo": "tools", "variable": "CI_SEALED_RUNNER"}]},
           "host/ci-runners-sealed-win.json": {"pools": [
               {"repo": "tools", "gh_repo": "tools", "variable": "CI_SEALED_WIN_RUNNER"}]}}

# gather end to end over a stub: the stranded repo and the billing row both surface.
# the month read: 11-06 is yesterday; 11-03 sits in the spend window; 11-07 is today (partial)
_DATED = [{**i, "date": "2026-11-06T00:00:00Z"} for i in NOV6] + [
    {**it("app", "Actions Linux", 500), "grossAmount": 3.0, "date": "2026-11-03T00:00:00Z"},
    {**it("app", "Actions Linux", 9000), "grossAmount": 54.0, "date": "2026-11-07T00:00:00Z"}]
_TABLE = {"billing": json.dumps({"usageItems": _DATED}),
          "contents": json.dumps({"pools": [{"repo": "app", "gh_repo": "app",
                                              "variable": "CI_RUNNER"}]})}



def _stub(cmd, cwd=None):
    u = cmd[2]
    if "billing" in u:
        return 0, _TABLE["billing"] if "month=11" in u else '{"usageItems": []}'
    if u.endswith("contents/host"):
        return 0, '["ci-runners.json"]'
    if "contents" in u:
        return 0, _TABLE["contents"]
    if "variables" in u:
        return 0, ('["CI_RUNNER"]' if "ledger" in u else "[]")
    return 0, "[]"


def _rows() -> list[str]:
    """The billing row: minute budgets, the dollar line, public repos, an unread API."""
    f: list[str] = []
    day, nov6 = DAY, NOV6
    k = minutes_row(nov6, day)["kinds"]
    if not (len(k) == 2 and k[0].startswith("hosted-minutes OVER: 1918 Linux min on 2026-11-06 > 150/day")
            and "app 900" in k[0] and k[1].startswith("hosted-minutes OVER: 132 Windows")):
        f.append(f"Nov 6 was not OVER on both SKUs with app named: {k}")
    # 2026-11-10, the measured post-cutover remainder the MINUTE budgets are sized from: clean on
    # minutes, OVER on dollars: its private gross was $1.38 (billing API, reviewer 634), so the spend
    # line pages it -- tools Windows $0.66 + app image $0.37 alone pass $1.
    nov10 = [{**it("app", "Actions Linux", 62, 0.37), "grossAmount": 0.37},
             {**it("svc-b", "Actions Linux", 24), "grossAmount": 0.14},
             {**it("tools", "Actions Linux", 18), "grossAmount": 0.11},
             {**it("docs", "Actions Linux", 16), "grossAmount": 0.10},
             {**it("tools", "Actions Windows", 66, 0.66), "grossAmount": 0.66}]
    k10 = minutes_row(nov10, day)["kinds"]
    if [k for k in k10 if k.startswith("hosted-minutes")] or \
            not any(k.startswith("hosted-spend OVER: $1.38") for k in k10):
        f.append(f"the 11-10 remainder was not clean on minutes and OVER on $1.38: {k10}")
    if minutes_row([], day)["kinds"]:
        f.append("a day with no hosted minutes was reported")  # the goal state, not blindness
    # Public repos are free and hosted by design: never OVER on their minutes, still reported.
    pub = minutes_row([it("lib-pub", "Actions Linux", 560), it("app", "Actions Linux", 120, 1.5)],
                      day, {"lib-pub"})
    if pub["kinds"] or pub["evidence"].get("free_public") != {"lib-pub": 560}:
        f.append(f"a public repo's free minutes counted against the budget: {pub}")
    if not minutes_row([it("lib-pub", "Actions Linux", 560)], day, None)["kinds"]:
        f.append("unread visibility did not fall back to counting every repo")
    if minutes_row(None, day)["kinds"] != ["unqueried"]:
        f.append("an unreadable billing API was not unqueried")
    return f


def _stranded() -> list[str]:
    """STRANDED: a switch set with no pool of its kind, derived from the renders."""
    f: list[str] = []
    now, home, renders = NOW, HOME, RENDERS
    # STRANDED: a switch set with no pool OF ITS KIND; a pool with its switch set is fine; unset is fine.
    if "STRANDED: CI_RUNNER" not in " ".join(repo_row("o/ledger", {"CI_RUNNER"}, home, [], now)["kinds"]):
        f.append("CI_RUNNER set without a pool was not STRANDED")
    if repo_row("o/app", {"CI_RUNNER"}, home, [], now) is not None:
        f.append("a pooled repo with CI_RUNNER set was reported")
    if repo_row("o/lib-pub", set(), home, [], now) is not None:
        f.append("a repo with no variable and no pool was reported")
    # the map is DERIVED from the renders (review 927: a hand map missed CI_RUNNER_HEAVY/LIGHT/MAIN and
    # matched the POOL name, app-heavy, against the repo): each pool's variable + gh_repo
    derived, complete = pool_map(renders)
    if not complete or derived.get("CI_RUNNER_HEAVY") != ("host/ci-runners.json", {"app"}):
        f.append(f"a per-pool switch was not derived from its render's variable + gh_repo: {derived}")
    view = repo_pools({"CI_RUNNER_HEAVY"}, derived, complete)
    if repo_row("o/app", {"CI_RUNNER_HEAVY"}, view, [], now) is not None:
        f.append("app with CI_RUNNER_HEAVY and its heavy pool was reported")
    r = repo_row("o/tools", {"CI_RUNNER_HEAVY"}, repo_pools({"CI_RUNNER_HEAVY"}, derived, complete), [], now)
    if not r or not r["kinds"][0].startswith("ci-runner STRANDED: CI_RUNNER_HEAVY is set"):
        f.append(f"CI_RUNNER_HEAVY on a repo with no heavy pool was not STRANDED: {r}")
    # every switch is read against ITS render: tools has a sealed pool -> its sealed-win switch
    # with the sealed-win render naming another repo is STRANDED, naming that file
    other = pool_map(renders | {"host/ci-runners-sealed-win.json": {"pools": [
        {"repo": "x", "gh_repo": "app", "variable": "CI_SEALED_WIN_RUNNER"}]}})
    on = {"CI_SEALED_RUNNER", "CI_SEALED_WIN_RUNNER"}
    r = repo_row("o/tools", on, repo_pools(on, *other), [], now)
    if not r or len(r["kinds"]) != 1 or not r["kinds"][0].startswith("ci-runner STRANDED: CI_SEALED_WIN_RUNNER is set") \
            or "host/ci-runners-sealed-win.json" not in r["kinds"][0]:
        f.append(f"CI_SEALED_WIN_RUNNER with no sealed-win pool was not STRANDED by name: {r}")
    if repo_row("o/tools", on, repo_pools(on, derived, complete), [], now) is not None:
        f.append("a repo with its sealed + sealed-win pools was reported")
    return f


def _stranded_unread() -> list[str]:
    """An unnamed switch, the external pool, an unread render, a public repo."""
    f: list[str] = []
    now, home, renders = NOW, HOME, RENDERS
    derived, complete = pool_map(renders)
    # a switch NO render names: STRANDED when every render was read, unqueried when one was not
    r = repo_row("o/tools", {"CI_RUNNER_NEW"}, repo_pools({"CI_RUNNER_NEW"}, derived, True), [], now)
    if not r or "no pool uses that switch" not in r["kinds"][0]:
        f.append(f"a switch no render names was not STRANDED with every render read: {r}")
    # an runner-host pool (no render names it) is a pool for the repo it serves, and STRANDED for any other
    ext = with_external(derived, T.external_pools)
    if repo_row("o/tools", {"CI_EXT_RUNNER"}, repo_pools({"CI_EXT_RUNNER"}, ext, True), [], now) is not None:
        f.append("CI_EXT_RUNNER on tools (runner-host's pool) was reported")
    r = repo_row("o/app", {"CI_EXT_RUNNER"}, repo_pools({"CI_EXT_RUNNER"}, ext, True), [], now)
    if not r or "runner-host scripts/ext-runner.sh" not in r["kinds"][0]:
        f.append(f"CI_EXT_RUNNER on a repo runner-host does not serve was not STRANDED: {r}")
    half, ok = pool_map(renders | {"host/ci-runners-secure.json": None})
    if ok:
        f.append("an unread render read as complete")
    if (repo_row("o/x", {"CI_RUNNER_NEW"}, repo_pools({"CI_RUNNER_NEW"}, half, ok), [], now) or {}).get("kinds") != ["unqueried"]:
        f.append("a switch no READ render names was STRANDED while a render was unread")
    if repo_row("o/app", {"CI_RUNNER"}, repo_pools({"CI_RUNNER"}, half, ok), [], now) is not None:
        f.append("an unread render made a repo whose switch another render names unqueried")
    if pool_map({"host/ci-runners.json": {"pools": [{"repo": "app"}]}})[1]:
        f.append("a pool with no variable/gh_repo read as complete")
    # PUBLIC: any switch on a public repo is a finding, pooled or not; unread visibility is blindness
    r = repo_row("o/app", {"CI_RUNNER"}, home, [], now, public=True)
    if not r or not any(k.startswith("ci-runner PUBLIC: CI_RUNNER set on a PUBLIC repo") for k in r["kinds"]):
        f.append(f"a public repo with a pool switch was not PUBLIC: {r}")
    if repo_row("o/lib-pub", set(), home, [], now, public=True) is not None:
        f.append("a public repo with no switch was reported")
    return f


def _stuck_and_switches() -> list[str]:
    """STUCK queued runs, blindness, and the switch/render listings."""
    f: list[str] = []
    now, home = NOW, HOME
    # STUCK: 31 min queued is stuck, 29 is not; unparseable timestamps are ignored, not crashed on.
    old = (now - dt.timedelta(minutes=31)).isoformat().replace("+00:00", "Z")
    new = (now - dt.timedelta(minutes=29)).isoformat().replace("+00:00", "Z")
    r = repo_row("o/x", set(), {}, [new, old, "garbage"], now)
    if not r or not any(x.startswith("queued-runs STUCK: oldest queued run is 31 min old (2 queued)") for x in r["kinds"]):
        f.append(f"a 31-min queued run was not STUCK: {r}")
    if repo_row("o/x", set(), {}, [new], now) is not None:
        f.append("a 29-min queued run was reported")
    # Blindness is never clean: any unread input marks the row unqueried.
    for args in ((None, home, []), ({"CI_RUNNER"}, {"CI_RUNNER": None}, []), (set(), home, None)):
        r = repo_row("o/x", *args, now)
        if not r or "unqueried" not in r["kinds"]:
            f.append(f"an unread input {args} was not unqueried")
    # set_switches: ONE list read; ANY failure (404 too: the list is 200 + [] for no variables) =
    # unknown; a switch = a name a render uses, or a switch's shape -- never CI_RUNNER_IMAGE (928 M3/M4)
    if set_switches(lambda cmd: (1, "gh: Not Found (HTTP 404)"), "o/x") is not None:
        f.append("a 404 variables read was not unknown")
    if set_switches(lambda cmd: (0, "[]"), "o/x") != set():
        f.append("an empty variables list was not 'none set'")
    got = set_switches(lambda cmd: (0, '["CI_RUNNER_IMAGE","CI_RUNNERS_OFF","CI_RUNNER_HEAVY","CI_SECURE_RUNNER"]'),
                       "o/x", frozenset({"CI_RUNNER_HEAVY"}))
    if got != {"CI_RUNNER_HEAVY", "CI_SECURE_RUNNER"}:
        f.append(f"a non-switch read as a switch, or a render-named / shaped one missed: {got}")
    # PUBLIC unread with a switch set is blindness, never clean (928 M1)
    if (repo_row("o/app", {"CI_RUNNER"}, home, [], now, public=None) or {}).get("kinds") != ["unqueried"]:
        f.append("a switch on a repo of unread visibility was not unqueried")
    if repo_row("o/app", set(), home, [], now, public=None) is not None:
        f.append("unread visibility made a repo with no switch unqueried")
    # the renders are LISTED, not hand-kept (928 M2): a new one is read; a listing without the base
    # render, or an unread one, is no listing
    def lst(out):
        return lambda cmd, cwd=None: (0, out)
    if render_paths(lst('["ci-runners.json","ci-runners-new.json","README.md","ci-runners.yml"]'), T) \
            != ["host/ci-runners-new.json", "host/ci-runners.json"]:
        f.append("the host/ listing did not yield every ci-runners*.json (and only those)")
    if render_paths(lst('["ci-runners-secure.json"]'), T) is not None:
        f.append("a listing without host/ci-runners.json was taken as the pools")
    if render_paths(lambda cmd, cwd=None: (1, "HTTP 502"), T) is not None:
        f.append("an unread host/ listing was not None")
    if set_switches(lambda cmd: (1, "HTTP 403: rate limit"), "o/x") is not None:
        f.append("a 403 variables read was not unknown")
    if set_switches(lambda cmd: (0, '["CI_SEALED_WIN_RUNNER","OTHER"]\n'), "o/x") != {"CI_SEALED_WIN_RUNNER"}:
        f.append("a set switch read as unset, or a foreign variable read as a switch")
    if set_switches(lambda cmd: (0, "not json"), "o/x") is not None:
        f.append("an unparseable variables read was not unknown")
    return f


def _queued() -> list[str]:
    """Ghost queued runs, a failed re-read, and the bounded oldest-first re-read."""
    f: list[str] = []
    now, new = NOW, _ago(29)
    # GHOST: the queued LIST names an old run with no queued job -> not STUCK; a run with a queued
    # job is; a failed re-read is blindness (None), never "nothing queued".
    ghost_ts = (now - dt.timedelta(days=55)).isoformat().replace("+00:00", "Z")

    def qstub(status_rc, status):
        def s(cmd, cwd=None):
            if "status=queued" in cmd[2]:
                return 0, json.dumps([{"id": 1, "created_at": ghost_ts}, {"id": 2, "created_at": new}])
            return status_rc, status
        return s
    if queued_runs(qstub(0, "0\n"), "o/s", now) != [new]:
        f.append("a ghost queued run (no queued job) was counted")
    if sorted(queued_runs(qstub(0, "1\n"), "o/s", now) or []) != sorted([ghost_ts, new]):
        f.append("an old run that reads queued was dropped")
    if queued_runs(qstub(1, "HTTP 502"), "o/s", now) is not None:
        f.append("a failed re-read was not blindness")
    # bounded: three old runs, the oldest a ghost, the next real -> 2 job reads, not 3.
    calls: list[str] = []
    t1, t2, t3 = ((now - dt.timedelta(days=d)).isoformat().replace("+00:00", "Z") for d in (3, 2, 1))

    def bstub(cmd, cwd=None):
        calls.append(cmd[2])
        if "status=queued" in cmd[2]:
            return 0, json.dumps([{"id": 3, "created_at": t3}, {"id": 1, "created_at": t1},
                                  {"id": 2, "created_at": t2}])
        return 0, ("0" if "/runs/1/" in cmd[2] else "1")
    got = queued_runs(bstub, "o/s", now)
    if got is None or sorted(got) != sorted([t2, t3]) or len(calls) != 3:
        f.append(f"job re-reads were not oldest-first and stopped at the first real run: {got} {calls}")
    if not all("per_page=100" in c for c in calls[1:]):
        f.append("a /jobs read is not per_page=100")
    return f


def _gather() -> list[str]:
    """gather end to end over the stub: rows, the job split, the billing window, the bill line."""
    f: list[str] = []
    now = NOW
    stub = _stub
    seen: list[str] = []

    def stub2(cmd, cwd=None):
        seen.append(cmd[2])
        return stub(cmd, cwd)
    rows = gather(now, stub2, ["o/app", "o/ledger"], T)
    if [r["workflow"] for r in rows] != ["hosted-minutes", "ci-runner"] or rows[1]["repo"] != "o/ledger":
        f.append(f"gather over a stub did not yield the minutes row + ledger STRANDED: {rows}")
    # gather must CALL the job split (deleting the call left every other case green); the stub
    # serves no runs list, so it is named UNREAD on both OVER lines rather than missing
    if not (any("-- tools jobs UNREAD" in k for k in rows[0]["kinds"])
            and any("-- app jobs UNREAD" in k for k in rows[0]["kinds"])):
        f.append(f"gather did not run the job split on its OVER lines: {rows[0]['kinds']}")
    # the billing read covers the spend window's months (10-31..11-06 -> October AND November); the
    # minute budgets read YESTERDAY's slice only -- today's partial usage would read low, an older
    # day is not yesterday's verdict.
    bill = [u for u in seen if "billing" in u]
    if not (len(bill) == 2 and "year=2026&month=10" in bill[0] and "year=2026&month=11" in bill[1]):
        f.append(f"gather did not read the window's two months: {bill}")
    ev = rows[0]["evidence"]
    if ev.get("linux", {}).get("minutes") != 1918:
        f.append(f"the minute budgets did not read yesterday's slice alone: {ev.get('linux')}")
    # the bill line rides the same read (deleting the gather wiring must fail here, not only in
    # hosted_spend's own selftest): yesterday's net, every repo that billed, named
    if not any(k.startswith("billing NET: $11.29 net on 2026-11-06 (infra $5.12, app $5.00, "
                            "tools $1.17)") for k in rows[0]["kinds"]):
        f.append(f"gather did not put the billing NET line on the minutes row: {rows[0]['kinds']}")
    if sorted(ev.get("spend_over") or {}) != ["2026-11-03"]:  # 11-06 has no gross here
        f.append(f"the spend window missed an OVER day or read today's partial one: {ev.get('spend_over')}")
    return f


def _gather_blind() -> list[str]:
    """gather's blindness: unread billing, unread pool renders, an unreadable registry."""
    f: list[str] = []
    now = NOW
    stub = _stub
    # blindness: billing unreadable -> minutes row unqueried; pool file unreadable -> every repo
    # with the variable set is unqueried, never STRANDED.
    def fail_on(word):
        def s(cmd, cwd=None):
            return (1, "HTTP 502") if word in cmd[2] else stub(cmd, cwd)
        return s
    if gather(now, fail_on("billing"), ["o/app"], T)[0]["kinds"] != ["unqueried"]:
        f.append("an unreadable billing API did not make the minutes row unqueried")
    r = gather(now, fail_on("contents"), ["o/ledger"], T)
    if len(r) != 3 or r[2]["kinds"] != ["unqueried"]:
        f.append(f"an unreadable pool file was not unqueried (STRANDED would be a false page): {r}")
    # ... and the blindness itself is ONE named row, so a repo whose only switch is a suffix one
    # (known only from a render) cannot read clean when the renders are unread (review 929 G1)
    pools_rows = [x for x in r if x["repo"] == f"{T.owner}/{T.pools_repo}" and x["workflow"] == "ci-runner"]
    if len(pools_rows) != 1 or pools_rows[0]["kinds"] != ["unqueried"]:
        f.append(f"unread pool renders did not add ONE infra ci-runner unqueried row: {r}")
    if any(x["repo"] == f"{T.owner}/{T.pools_repo}" and x["workflow"] == "ci-runner"
           for x in gather(now, stub, ["o/ledger"], T)):
        f.append("readable pool renders still added the pools-unread row")
    if gather(now, stub, None, T)[-1]["kinds"] != ["unqueried"]:
        f.append("an unreadable registry was not unqueried")
    return f


def _job(name, secs, labels, run_id=0):
    a = dt.datetime(2026, 11, 6, 12, tzinfo=dt.UTC)
    return {"name": name, "labels": labels, "conclusion": "success",
            "started_at": a.isoformat(), "completed_at": (a + dt.timedelta(seconds=secs)).isoformat()}

_JOBS_OF = {
  1: [_job("powershell-lint", 600, ["windows-latest"]), _job("build", 300, ["ubuntu-latest"])],
             2: [_job("powershell-lint", 125, ["windows-latest"]),
                 _job("x", 900, ["self-hosted", "windows"])],   # self-hosted bills nothing
             3: [_job("census", 700, ["windows-2025"])]}

def _jobs_stub(calls: list[str], fail_job=None, fail_runs=False):
    def s(cmd, cwd=None):
        u = cmd[2]
        calls.append(u)
        if "/jobs" in u:
            rid = int(u.split("/runs/")[1].split("/")[0])
            return (1, "HTTP 502") if rid == fail_job else (0, json.dumps({"jobs": _JOBS_OF[rid]}))
        if fail_runs:
            return 1, "HTTP 502"
        return 0, json.dumps({"workflow_runs": [{"id": 1, "name": "CI"}, {"id": 2, "name": "CI"},
                                                {"id": 3, "name": "census-windows-nightly"}]})
    return s


def _jobs() -> list[str]:
    """The job split: names the job, bills it ci-minutes' way, and NAMES every gap."""
    f: list[str] = []
    day = DAY
    calls: list[str] = []

    def stub(fail_job=None, fail_runs=False):
        return _jobs_stub(calls, fail_job, fail_runs)
    split = top_jobs(stub(), "tools", day, "Windows")
    if split.get("top") != {"CI / powershell-lint": {"min": 13, "jobs": 2},
                            "census-windows-nightly / census": {"min": 12, "jobs": 1}} \
            or split.get("billed_min") != 25:
        f.append(f"the Windows split did not bill ceil-per-job, self-hosted and Linux apart: {split}")
    if not any("created=2026-11-06T00:00:00Z..2026-11-07T00:00:00Z" in c for c in calls):
        f.append(f"the split did not read exactly that UTC day's runs: {calls[:1]}")
    calls.clear()
    late = top_jobs(stub(), "tools", day, "Windows", budget_s=-1)
    if calls or "split budget ran out" not in jobs_text(late):
        f.append(f"a spent budget still called the API or did not say so: {calls} {late}")
    clock = iter([0.0, 0.0, 0.0, 99.0, 99.0, 99.0, 99.0])   # the budget runs out after the first jobs read
    calls.clear()
    half = top_jobs(stub(), "tools", day, "Windows", budget_s=10, clock=lambda: next(clock, 99.0))
    if half.get("unread_runs") != 2 or "2 run(s) unread" not in jobs_text(half) \
            or "split budget ran out" not in jobs_text(half) or sum("/jobs" in c for c in calls) != 1:
        f.append(f"a budget spent mid-split did not stop calling and name the rest unread: {half} {calls}")
    if "covers 25 of 218 billed min" not in jobs_text({**split, "of": 218}) \
            or "PARTIAL" in jobs_text({**split, "of": 26}):
        f.append("the split's coverage of the SKU's minutes is not said (or is said within tolerance)")
    part = top_jobs(stub(fail_job=3), "tools", day, "Windows")
    if part.get("unread_runs") != 1 or "[PARTIAL: 1 run(s) unread]" not in jobs_text(part):
        f.append(f"an unread jobs page was dropped, not named: {part}")
    # name_jobs: the OVER kind carries the split, the verdict survives an unreadable one, and a
    # clean day reads nothing
    over = minutes_row([{"product": "actions", "sku": "Actions Windows", "repositoryName": "tools",
                         "quantity": 218, "netAmount": 0, "grossAmount": 2.18}], day, set())
    name_jobs(over, stub())
    k = [x for x in over["kinds"] if x.startswith("hosted-minutes OVER")]
    if not (k and "-- tools jobs: CI / powershell-lint 13 min x2" in k[0]) or \
            not any(x.startswith("Windows 2026-11-06: tools jobs:") for x in over["evidence"].get("jobs_named", [])):
        f.append(f"the OVER kind / jobs_named did not name the job: {over['kinds']}")
    blind = minutes_row([{"product": "actions", "sku": "Actions Windows", "repositoryName": "tools",
                          "quantity": 218, "netAmount": 0}], day, set())
    name_jobs(blind, stub(fail_runs=True))
    if not any(x.startswith("hosted-minutes OVER: 218 Windows") and "jobs UNREAD (runs page 1 unread)" in x
               for x in blind["kinds"]):
        f.append(f"an unreadable split hid the OVER or said nothing: {blind['kinds']}")
    # under the 80-min budget but the dollar line OVER ($1.20): still split, the page needs it
    spend = minutes_row([{"product": "actions", "sku": "Actions Windows", "repositoryName": "tools",
                          "quantity": 70, "netAmount": 0, "grossAmount": 1.20}], day, set())
    name_jobs(spend, stub())
    if not spend["evidence"].get("jobs_named"):
        f.append("a spend-OVER day under the minute budget did not name the jobs for the page")
    calls.clear()
    clean = minutes_row([{"product": "actions", "sku": "Actions Windows", "repositoryName": "tools",
                          "quantity": 20, "netAmount": 0, "grossAmount": 0.30}], day, set())
    name_jobs(clean, stub())
    if calls or "jobs_named" in clean["evidence"]:
        f.append(f"a clean day read runs for a split: {calls}")
    if runner_os({"labels": ["windows-latest"]}) != "Windows" or runner_os({"labels": ["ubuntu-24.04"]}) != "Linux" \
            or runner_os({"labels": ["self-hosted", "windows"]}) is not None:
        f.append("runner_os misread a label set")
    return f


SECTIONS = (_rows, _stranded, _stranded_unread, _stuck_and_switches, _queued, _gather, _gather_blind, _jobs)


def run() -> list[str]:
    f: list[str] = []
    for s in SECTIONS:
        f += s()
    f += [f"spend: {x}" for x in hosted_spend.selftest()]
    return f
