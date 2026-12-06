"""Hosted-minutes watch -- GitHub-hosted CI minutes, and the jobs that would queue forever instead.

WHY THIS EXISTS. A hosted-Actions bill can reach most of its budget in a week, and the usual
answer -- self-hosted runner pools -- fails in two quiet directions:

  REGRESSION  a job falls back to `ubuntu-latest` (a variable unset, a new workflow written with a
              literal label, a pool removed) and the minutes come back. Nothing is red; the bill is.
  STRANDED    a repo has a pool switch (`CI_RUNNER`, `CI_RUNNER_HEAVY`, `CI_SECURE_RUNNER`,
              `CI_SEALED_WIN_RUNNER`, ...) set but no pool of that kind exists for it: its jobs ask for a
              runner nobody starts and wait in `queued` until GitHub drops them after 24h. Also not
              red, just never green. A queue-staleness alert on the pools only sees repos that HAVE one.

So three checks, as audit rows (the shape secret_wiring and security_alerts write):

  hosted-minutes OVER   yesterday's (UTC) hosted Linux or Windows minutes, owner-wide, from the
                        billing API, above the day budget (Config). Evidence names the top repos.
  ci-runner STRANDED    an audited repo with a pool switch set and no pool for it. A switch is a
                        variable some render names, or one shaped `CI_[X_]RUNNER`; which repos it
                        serves is DERIVED from every `ci-runners*.json` render (ci-kit `ci-runners`
                        writes them; each pool's `variable` + `gh_repo`) under Config.render_dir of
                        Config.pools_repo, plus Config.external_pools (pools no render names), so a new
                        render or a per-pool switch (CI_RUNNER_HEAVY/LIGHT/MAIN) needs no edit here.
  ci-runner PUBLIC      a PUBLIC repo with any pool switch set: a fork PR would run on a self-hosted
                        box (public repos never use self-hosted runners).
  queued-runs STUCK     an audited repo whose oldest `queued` run is older than queued_max_min.
  unqueried             the billing API, the pool file, a variable read or a runs list could not
                        be read: UNCHECKED, never clean.
  hosted-spend OVER     yesterday's GROSS hosted dollars on PRIVATE repos above the dollar budget --
                        the line that PAGES, for every such day in a 7-day window (hosted_spend says why).
  billing NET           yesterday billed any NET dollar (every product, the same billing/usage
                        source as GitHub's per-repo view): every repo that billed, the month-to-date
                        net per repo, and the gross-only $0-net repos that view also lists.
  ... -- <repo> jobs:   on an OVER day, WHICH JOBS spent the top repo's minutes (top_jobs, ci_minutes'
                        billing rule), on the minutes line AND in the spend page: the billing API
                        stops at the repo.

THE BUDGETS are a property of what is LEFT hosted on purpose, not a guess at "normal": measure the
remainder on a full UTC day and sit ~25% above it, so one repo falling back to hosted (hundreds of
minutes) trips at once. Re-measure and lower them when the remainder shrinks -- a budget that
outlives its reason lets the next regression hide under it.

Libraries / services checked: GitHub's own budget alerts (Billing > Budgets) email at 75/90/100% of
a dollar budget -- they stay; they cannot say WHICH repo regressed, nor see a stranded job (it costs
nothing). ci_minutes is the per-job decomposition for a manual dig; this is the daily verdict. The
billing API needs the `user` scope on the gh login (`gh auth refresh -s user` once, if it reads 404).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, fields

from ci_kit.ghplane import ci_minutes, hosted_spend

# The pool renders (ci-kit `ci-runners` writes them), found by LISTING Config.render_dir (a
# hand-kept tuple is how a new render goes unread). Each pool names its own switch (`variable`) and
# the repo it serves (`gh_repo`): the switch -> repos map is DERIVED from these, never hand-kept.
RENDER_RE = re.compile(r"^ci-runners[\w-]*\.json$")
# a switch no render names still counts when it has a switch's SHAPE (CI_RUNNER, CI_SEALED_RUNNER):
# a repo opted into a pool that does not exist yet. Not CI_RUNNER_IMAGE / CI_RUNNERS_OFF.
# TRADE-OFF: a SUFFIX switch (CI_RUNNER_HEAVY/LIGHT/MAIN) is known only from a render. If its pool
# is REMOVED from every render while a repo still sets it, the name falls out of `known`, the repo
# reads switch-less, and the stranded jobs surface as STUCK after queued_max_min -- not as an early
# STRANDED. Accepted: the shape regex cannot tell CI_RUNNER_HEAVY from an unrelated variable.
SWITCH_RE = re.compile(r"^CI_(?:[A-Z0-9]+_)*RUNNER$")


def with_external(derived: dict, external: Mapping[str, tuple[str, set[str]]] | None = None) -> dict:
    """The render-derived pools plus `external` (pools no render names: switch -> (the file that IS
    the pool, the repos it serves)); a render naming the same switch wins."""
    return {**(external or {}), **derived}

LINUX_DAY_BUDGET = 150    # default hosted Linux min/day, private repos -- see docstring
WINDOWS_DAY_BUDGET = 80   # default hosted Windows min/day (unmultiplied)
QUEUED_MAX_MIN = 30       # a run queued longer than any self-hosted pool's p99 wait, x10
TOP = 5
JOB_TOP = 3               # jobs named on an OVER line
JOB_RUNS_MAX = 500        # runs read for the job split; more is named `truncated`, never silently cut
JOB_WORKERS = 8
JOB_BUDGET_S = 120        # wall clock per split: ~180 runs read in ~20 s; a slow GitHub must not
                          # eat the audit's time before hosted_spend pages
JOB_COVER = 0.9           # a split billing under this share of the repo's SKU minutes says so

Run = Callable[..., "tuple[int, str]"]


@dataclass(frozen=True)
class Config:
    """The caller's values (all by NAME; nothing here names a host or a repo of its own)."""
    owner: str = ""                     # the account whose billing and repositories are read
    pools_repo: str | None = None       # the repo holding the ci-runners*.json renders; None = none
    render_dir: str = "host"
    base_render: str = "host/ci-runners.json"   # a listing without it is not a listing of the pools
    external_pools: Mapping[str, tuple[str, set[str]]] = field(default_factory=dict)
    linux_day_budget: int = LINUX_DAY_BUDGET
    windows_day_budget: int = WINDOWS_DAY_BUDGET
    queued_max_min: int = QUEUED_MAX_MIN
    spend_budget_usd: float = hosted_spend.DAY_BUDGET_USD

    @classmethod
    def from_dict(cls, d: dict) -> Config:
        """A JSON config object -> Config; unknown keys are refused (a typo must not read as a default)."""
        names = {f.name for f in fields(cls)}
        bad = sorted(set(d) - names)
        if bad:
            raise ValueError(f"hosted_minutes config: unknown key(s) {bad}")
        ext = {str(k): (str(v[0]), set(v[1])) for k, v in (d.get("external_pools") or {}).items()}
        return cls(**{**d, "external_pools": ext})


DEFAULT = Config()


def _row(repo: str, workflow: str, kinds: list[str], evidence: dict | None = None) -> dict:
    return {"repo": repo, "workflow": workflow, "state": "active", "kinds": kinds,
            "streak": None, "streak_is_floor": False, "last_run_at": None,
            "last_success_at": None, "last_conclusion": None, "overdue_h": None,
            "evidence": evidence or {}}


def _utc(iso: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def minutes_row(items: list[dict] | None, day: dt.date, public: set[str] | None = frozenset(),
                cfg: Config = DEFAULT) -> dict:
    """The billing API's usageItems for ONE day -> the estate row. Pure.

    `public`: the owner's PUBLIC repos. Their hosted minutes are free (net $0 on the bill) and stay
    hosted by design, so they are reported under `free_public` and never counted against a budget:
    counted, two busy public repos alone can hold the row OVER every day, whatever the private
    repos do. None = visibility unread: everything counts and the row says so."""
    row = _row(f"{cfg.owner}/*", "hosted-minutes", [])
    if items is None:
        row["kinds"].append("unqueried")
        return row
    by: dict[str, dict[str, float]] = {"Actions Linux": {}, "Actions Windows": {}}
    free: dict[str, float] = {}
    billed = 0.0
    for it in items:
        sku = it.get("sku")
        if it.get("product") != "actions" or sku not in by:
            continue
        repo = str(it.get("repositoryName") or "?")
        billed += float(it.get("netAmount") or 0)
        if public and repo in public:
            free[repo] = free.get(repo, 0.0) + float(it.get("quantity") or 0)
            continue
        by[sku][repo] = by[sku].get(repo, 0.0) + float(it.get("quantity") or 0)
    spend, spend_kind = hosted_spend.over_kind(items, day, public, cfg.spend_budget_usd)
    ev: dict = {"day": day.isoformat(), "billed_usd": round(billed, 2), "private_gross_usd": spend,
                "free_public": {r: round(m) for r, m in sorted(free.items())}}
    if public is None:
        ev["public_unknown"] = True
    for sku, budget, label in (("Actions Linux", cfg.linux_day_budget, "Linux"),
                               ("Actions Windows", cfg.windows_day_budget, "Windows")):
        total = round(sum(by[sku].values()))
        top = sorted(by[sku].items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]
        ev[label.lower()] = {"minutes": total, "budget": budget,
                             "top": {r: round(m) for r, m in top}}
        if total > budget:
            who = ", ".join(f"{r} {round(m)}" for r, m in top)
            row["kinds"].append(f"hosted-minutes OVER: {total} {label} min on {day} > {budget}/day "
                                f"({who}; ${billed:.2f} billed that day)")
    if spend_kind:
        row["kinds"].append(spend_kind)
    row["evidence"] = ev
    return row


def runner_os(job: dict) -> str | None:
    """The billing SKU's label a job ran under: Windows / macOS / Linux, None when self-hosted."""
    labels = [str(x).lower() for x in job.get("labels") or []]
    if "self-hosted" in labels:
        return None
    if any(x.startswith("windows") for x in labels):
        return "Windows"
    if any(x.startswith("macos") for x in labels):
        return "macOS"
    return "Linux"


def top_jobs(run: Run, repo: str, day: dt.date, label: str,  # noqa: PLR0913
             budget_s: float = JOB_BUDGET_S, clock: Callable[[], float] = time.monotonic,
             owner: str = "") -> dict:
    """WHICH JOBS spent one repo's `label` minutes on `day` (a row saying "<repo> 218 Windows min"
    otherwise takes a hand dig through 100+ runs). Billed min per `workflow / job`, ci_minutes' rule. An unread page or run is NAMED in the
    result (`unread_runs`, `error`), never dropped: a partial split must not read as the whole.
    BOUNDED: past `budget_s` no further call is made and every run not yet read counts unread."""
    deadline = clock() + budget_s
    since, until = f"{day}T00:00:00Z", f"{day + dt.timedelta(days=1)}T00:00:00Z"
    runs: list[dict] = []
    page = 0
    while len(runs) < JOB_RUNS_MAX:
        if clock() > deadline:
            return {"repo": repo, "error": f"runs page {page + 1} not read: the {budget_s:g} s split budget ran out"}
        page += 1
        d = _json(run, ["gh", "api", f"repos/{owner}/{repo}/actions/runs?created={since}..{until}"
                                      f"&per_page=100&page={page}"])
        if not isinstance(d, dict):
            return {"repo": repo, "error": f"runs page {page} unread"}
        got = d.get("workflow_runs") or []
        runs += got
        if len(got) < 100:
            break

    def jobs(r: dict):
        if clock() > deadline:
            return r, None
        d = _json(run, ["gh", "api", f"repos/{owner}/{repo}/actions/runs/{r.get('id')}/jobs"
                                      "?filter=all&per_page=100"])
        return r, (d.get("jobs") if isinstance(d, dict) and isinstance(d.get("jobs"), list) else None)
    with ThreadPoolExecutor(max_workers=JOB_WORKERS) as ex:
        pairs = list(ex.map(jobs, runs[:JOB_RUNS_MAX]))
    rep = ci_minutes.aggregate([(r, [j for j in js if runner_os(j) == label])
                                   for r, js in pairs if js is not None])
    top = sorted(rep["by_job"].items(), key=lambda kv: (-kv[1]["min"], kv[0]))[:JOB_TOP]
    return {"repo": repo, "billed_min": rep["billable_min"], "runs": len(pairs),
            "unread_runs": sum(1 for _, js in pairs if js is None),
            "truncated": len(runs) >= JOB_RUNS_MAX, "out_of_time": clock() > deadline,
            "top": {k: {"min": v["min"], "jobs": v["jobs"]} for k, v in top}}


def jobs_text(split: dict) -> str:
    """One clause for the OVER line. Pure."""
    if "error" in split:
        return f"{split['repo']} jobs UNREAD ({split['error']})"
    parts = ", ".join(f"{k} {v['min']} min x{v['jobs']}" for k, v in split["top"].items()) or "none billed"
    gaps = [f"{split['unread_runs']} run(s) unread"] if split["unread_runs"] else []
    gaps += [f"first {split['runs']} runs only"] if split["truncated"] else []
    gaps += ["the split budget ran out"] if split.get("out_of_time") else []
    # a re-run keeps its run's created_at: re-runs of an older day's runs bill today and are missed
    of = split.get("of")
    if isinstance(of, (int, float)) and of > 0 and split["billed_min"] < JOB_COVER * of:
        gaps.append(f"covers {split['billed_min']} of {of} billed min")
    return f"{split['repo']} jobs: {parts}" + (f" [PARTIAL: {'; '.join(gaps)}]" if gaps else "")


def name_jobs(row: dict, run: Run, owner: str = "") -> None:
    """For each SKU over its minute budget -- or any SKU with minutes on a day the dollar line is
    OVER, which can trip under the minute budgets -- name the top repo's top jobs: on the minutes
    OVER kind, in the SKU's evidence, and in `jobs_named`, which the spend PAGE carries
    (hosted_spend.page). Only on an OVER day (a jobs read per run); a crash never blinds the verdict."""
    ev = row.get("evidence") or {}
    spend_over = any(k.startswith("hosted-spend OVER") for k in row["kinds"])
    named: list[str] = []
    # ONE budget for the whole call, both SKUs: a spend-OVER day must not get 2x (reviewer, 11-27).
    # SHARED FAIRLY, Windows first (2x the price): each SKU gets the time left / the SKUs left, so
    # one repo's 1,000+ Linux runs cannot starve the Windows split
    ends = time.monotonic() + JOB_BUDGET_S
    due = [lb for lb in ("Windows", "Linux")
           if (ev.get(lb.lower()) or {}).get("top")
           and (spend_over or ev[lb.lower()].get("minutes", 0) > ev[lb.lower()].get("budget", 0))]
    for i, label in enumerate(due):
        sku = ev[label.lower()]
        repo = next(iter(sku["top"]))
        try:
            split = top_jobs(run, repo, dt.date.fromisoformat(ev["day"]), label,
                             budget_s=(ends - time.monotonic()) / (len(due) - i), owner=owner)
        except Exception as e:  # noqa: BLE001 -- the OVER stands; the split says it could not look
            split = {"repo": repo, "error": f"{type(e).__name__}: {e}"[:120]}
        split["of"] = sku["top"][repo]
        sku["jobs"] = split
        named.append(f"{label} {ev['day']}: {jobs_text(split)}")
        prefix = f"hosted-minutes OVER: {sku['minutes']} {label} min"
        row["kinds"] = [f"{k} -- {jobs_text(split)}" if k.startswith(prefix) else k for k in row["kinds"]]
    if named:
        ev["jobs_named"] = named


def repo_row(slug: str, switches: set[str] | None, pools: dict[str, set[str] | None],  # noqa: PLR0913
             queued: list[str] | None, now: dt.datetime, public: bool | None = False,
             queued_max_min: int = QUEUED_MAX_MIN) -> dict | None:
    """One repo's stranded/public/stuck verdict -> a row, or None when it is clean. Pure.

    switches: the pool switches set on the repo (None = unread); pools: switch -> (the render that
    names it, the gh_repos it serves), None = cannot say (a render unread), ("", set()) = no render
    names that switch at all; public: None = visibility unread."""
    kinds: list[str] = []
    name = slug.split("/", 1)[-1]
    on = sorted(switches or ())
    # a switch on a repo whose visibility is unread may be the PUBLIC case: that is blindness
    if switches is None or queued is None or any(pools.get(sw) is None for sw in on) \
            or (on and public is None):
        kinds.append("unqueried")
    if on and public:
        kinds.append(f"ci-runner PUBLIC: {', '.join(on)} set on a PUBLIC repo -- a fork PR would run "
                     "on a self-hosted box; unset it (public repos never use self-hosted runners)")
    for sw in on:
        have = pools.get(sw)
        if have is not None and name not in have[1]:
            where = have[0] or "any host/ci-runners*.json render (no pool uses that switch)"
            kinds.append(f"ci-runner STRANDED: {sw} is set and no pool serves it in "
                         f"{where} -- its self-hosted jobs queue until GitHub drops them (add "
                         "a ci/runners.yml pool or unset the variable)")
    ages = [now - t for t in (_utc(s) for s in queued or []) if t is not None]
    oldest = max(ages, default=dt.timedelta(0))
    if oldest > dt.timedelta(minutes=queued_max_min):
        kinds.append(f"queued-runs STUCK: oldest queued run is {int(oldest.total_seconds() // 60)} min "
                     f"old ({len(ages)} queued{'; switches ' + ', '.join(on) if on else ''})")
    if not kinds:
        return None
    return _row(slug, "ci-runner", kinds, {"switches_set": on if switches is not None else None,
                                           "queued": len(ages),
                                           "oldest_queued_min": int(oldest.total_seconds() // 60)})


def _json(run: Run, cmd: list[str]):
    rc, out = run(cmd)
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def pool_map(cfgs: dict[str, object]) -> tuple[dict[str, tuple[str, set[str]]], bool]:
    """Render path -> its parsed JSON (None = unread) => (switch -> (render, gh_repos), complete). Pure.

    A pool with no `variable` or `gh_repo` is a render this reader cannot use: not complete."""
    out: dict[str, tuple[str, set[str]]] = {}
    complete = True
    for path, cfg in cfgs.items():
        pools = cfg.get("pools") if isinstance(cfg, dict) else None
        if not isinstance(pools, list):
            complete = False
            continue
        for p in pools:
            sw, repo = (p.get("variable"), p.get("gh_repo")) if isinstance(p, dict) else (None, None)
            if not (isinstance(sw, str) and isinstance(repo, str)):
                complete = False
                continue
            _, repos = out.setdefault(sw, (path, set()))
            repos.add(repo)
    return out, complete


def repo_pools(on: set[str] | None, derived: dict[str, tuple[str, set[str]]], complete: bool) -> dict:
    """The pools view repo_row needs for one repo's switches: a switch no render names is ("", set())
    -- STRANDED -- only when every render was read; otherwise None (a missing render may name it)."""
    return {sw: derived.get(sw, ("", set()) if complete else None) for sw in (on or ())}


def render_paths(run: Run, cfg: Config = DEFAULT) -> list[str] | None:
    """Every `<render_dir>/ci-runners*.json` on the pools repo's default branch, ONE listing; None
    when it cannot be read or does not hold the base render (a listing that lost it is no listing of
    the pools). No pools repo configured: [] (no renders, every pool is external)."""
    if not cfg.pools_repo:
        return []
    names = _json(run, ["gh", "api", f"repos/{cfg.owner}/{cfg.pools_repo}/contents/{cfg.render_dir}",
                        "--jq", "[.[].name]"])
    if not isinstance(names, list):
        return None
    paths = sorted(f"{cfg.render_dir}/{n}" for n in names if isinstance(n, str) and RENDER_RE.match(n))
    return paths if cfg.base_render in paths else None


def set_switches(run: Run, slug: str, known: frozenset[str] = frozenset()) -> set[str] | None:
    """The pool switches set (non-empty) on the repo -- a name some render uses (`known`) or one with
    a switch's shape (SWITCH_RE) -- ONE list call; None when unreadable.

    The list answers 200 with an empty list for a repo with no variables, so ANY failure, 404
    included (a renamed or unreachable repo), is unknown, never "unset"."""
    rc, out = run(["gh", "api", f"repos/{slug}/actions/variables?per_page=100",
                   "--jq", '[.variables[] | select(.value != "") | .name]'])
    if rc != 0:
        return None
    try:
        names = json.loads(out)
    except ValueError:
        return None
    if not isinstance(names, list):
        return None
    return {str(n) for n in names if str(n) in known or SWITCH_RE.match(str(n))}


def queued_runs(run: Run, slug: str, now: dt.datetime, queued_max_min: int = QUEUED_MAX_MIN) -> list[str] | None:
    """created_at of each run that is really queued; None when that could not be read.

    The `status=queued` LIST can hold a GHOST: a scheduled run seen reading `queued` for two months
    with ZERO jobs that refuses cancel -- nothing in it waits for a runner. So every listed run old enough to matter is
    kept only if one of its JOBS is queued; younger ones cannot be STUCK and cost no call. Old ones
    are read OLDEST FIRST and the reads stop at the first real one -- STUCK needs only the oldest,
    and a downed pool (dozens of old queued runs) must not cost a call each (calls <= ghosts + 1).
    Limit: a run with one job started reads `in_progress`, so a stranded job in a mixed run is not
    seen here; for a repo WITH a pool that is the pool's own queue alert, for one without, STRANDED.
    """
    listed = _json(run, ["gh", "api", f"repos/{slug}/actions/runs?status=queued&per_page=100",
                         "--jq", "[.workflow_runs[] | {id, created_at}]"])
    if not isinstance(listed, list):
        return None
    out: list[str] = []
    old: list[tuple[dt.datetime, str, object]] = []
    for item in listed:
        created = item.get("created_at") if isinstance(item, dict) else None
        t = _utc(created) if isinstance(created, str) else None
        if t is None or now - t <= dt.timedelta(minutes=queued_max_min):
            out.append(created if isinstance(created, str) else "")
        else:
            old.append((t, created, item.get("id")))
    old.sort(key=lambda o: o[0])
    for i, (_, _created, run_id) in enumerate(old):
        rc, waiting = run(["gh", "api", f"repos/{slug}/actions/runs/{run_id}/jobs?per_page=100",
                           "--jq", '[.jobs[] | select(.status == "queued")] | length'])
        if rc != 0 or not waiting.strip().isdigit():
            return None
        if int(waiting) > 0:
            return out + [c for _, c, _ in old[i:]]   # younger old runs: counted, not re-read
    return out


def gather(now: dt.datetime, run: Run, slugs: list[str] | None, cfg: Config = DEFAULT) -> list[dict]:
    """The minutes row (+ the spend window, the NET line, the job split) and one ci-runner row per
    audited slug that is stranded / public / stuck. `slugs` None = the caller's repo list was unread."""
    day = (now - dt.timedelta(days=1)).date()
    # the spend line's whole window, month queries (items carry their date); yesterday is a slice
    items = hosted_spend.read_window(lambda path: _json(run, ["gh", "api", path]), cfg.owner, day)
    pub = _json(run, ["gh", "repo", "list", cfg.owner, "--visibility", "public", "--limit", "200",
                      "--json", "name"])
    public = {str(r.get("name")) for r in pub} if isinstance(pub, list) else None
    rows = [minutes_row(None if items is None else hosted_spend.on_day(items, day), day, public, cfg)]
    rows[0]["evidence"]["spend_over"] = None if items is None else \
        hosted_spend.over_days(items, day, public, cfg.spend_budget_usd)
    if items is not None:   # unread billing is already `unqueried` on this row
        rows[0]["evidence"]["billing"], net = hosted_spend.net_view(items, day, public)
        if net:
            rows[0]["kinds"].append(net)
    name_jobs(rows[0], run, cfg.owner)
    paths = render_paths(run, cfg)
    derived, complete = pool_map({path: _json(run, ["gh", "api", f"repos/{cfg.owner}/{cfg.pools_repo}/contents/{path}",
                                                    "-H", "Accept: application/vnd.github.raw"])
                                  for path in paths or ()})
    complete = complete and paths is not None
    derived = with_external(derived, cfg.external_pools)
    known = frozenset(derived)
    if slugs is None:
        rows.append(_row(f"{cfg.owner}/*", "ci-runner", ["unqueried"], {"error": "the repository list is unreadable"}))
        return rows
    if not complete:
        # Suffix switches (CI_RUNNER_HEAVY ...) are known ONLY from a render, so an unread render
        # filters them out of every repo below and those repos read clean. Say the blindness ONCE
        # here, so a dead listing is never a quiet all-clear.
        rows.append(_row(f"{cfg.owner}/{cfg.pools_repo}", "ci-runner", ["unqueried"],
                         {"error": "pool renders unread" if paths is None else "a pool render unread or unusable",
                          "renders": paths}))
    for slug in slugs:
        on = set_switches(run, slug, known)
        r = repo_row(slug, on, repo_pools(on, derived, complete),
                     queued_runs(run, slug, now, cfg.queued_max_min), now,
                     None if public is None else slug.split("/", 1)[-1] in public, cfg.queued_max_min)
        if r:
            rows.append(r)
    return rows


def selftest() -> list[str]:
    """Every rule above, over stubbed reads (ci_kit/ghplane/hosted_minutes_selftest.py)."""
    from ci_kit.ghplane import hosted_minutes_selftest

    return hosted_minutes_selftest.run()


if __name__ == "__main__":
    import sys
    fails = selftest()
    print("\n".join(fails) or "hosted_minutes selftest OK")
    sys.exit(1 if fails else 0)
