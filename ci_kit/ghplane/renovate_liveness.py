"""Renovate liveness -- the dependency bot that goes quiet without one failed run anywhere.

WHY THIS EXISTS, measured 2026-10-24 (stack#515, "is renovate even working?"). Renovate is
the Mend GitHub App: it has no workflow, no run list and no red check, so the CI-schedule audit's
REGISTRY could never see it. Three ways it went quiet that week, none of which failed anything:

  * svc-q was onboarded 10-10 and opened ZERO PRs in two weeks. Mend runs a repo that has
    never merged a Renovate PR ("cold") about once a day, the preset's schedule was two 13-hour
    weekend mornings, and no daily run landed inside one. No merge kept it cold. Its Dependency
    Dashboard said "Awaiting Schedule" the whole time -- true, and the same words a healthy repo
    shows on a Tuesday. (shared-ci#41 widened the window.)
  * tools's svc-b pin (git-refs) sat in "Pending Status Checks" from 10-18: a
    git-refs release has no timestamp, and minimumReleaseAge's default treats that as "not old
    enough" FOREVER. No branch, no PR, nothing red.
  * svc-b's dotnet base-image major sat there from 10-11 for the same reason
    (mcr.microsoft.com publishes no timestamps).

So the dashboard is the evidence, read for what it cannot say about itself:

  renovate SILENT   updates are WAITING on the dashboard (awaiting schedule / pending / rate
                    limited / errored) and no Renovate PR has opened in SILENT_D days. The window
                    is weekly, so one missed weekend plus margin; a repo with nothing waiting is
                    quiet, not silent. LOCK FILE MAINTENANCE is not waiting once Renovate has
                    run in-window inside SILENT_D days: it sits under "Awaiting Schedule" every
                    weekday in every repo with a lock file, whether or not the lock would move.
                    vault-api read SILENT 17d on it alone (2026-11-04) while its dashboard's
                    own history shows the in-window runs (10-24, 10-31: moved to "Other
                    Branches", no branch pushed -- the lock was current). An in-window run is a
                    dashboard version within SILENT_D days that does NOT list it as awaiting.
  renovate STUCK    one branch has sat in "Pending Status Checks" for STUCK_D days. The age wait
                    is 3 days; past a week it is a wait that will not end (no timestamp, or a
                    floating tag re-pushed faster than the wait). Read from the dashboard's own
                    edit history, so the "since" is a GitHub record, not a guess.
  renovate HELD     NOT a finding: every "Pending Approval" line (ci-kit's database-image major
                    hold, 2026-11-26) with its age from the edit history, in the row's `note` and
                    `evidence.held`. A held update has no wait to run out, so STUCK cannot see it,
                    and a branch that moved from "Pending Status Checks" to approval left STUCK
                    for good -- this is what still says how long the hold has lasted.
  renovate HELD GATE MET  a held branch whose RELEASE CONDITION is a readable fact has come true:
                    a database-server major (`renovate/major-database-server-images`, "to vN")
                    once Docker Hub lists a `timescale/timescaledb-ha` pgN tag -- the image that
                    ships every extension the cluster loads, built for that major. The dba's
                    next act is the upgrade plan, then the tick. An unreadable Docker Hub is
                    unqueried, never "not yet".
  renovate ERRORED  the dashboard lists errored branches, or an ERROR under Repository Problems,
                    or the one WARN that means a lock was skipped (`pip-compile error`).
  renovate CONFIG ERROR  Renovate opened "Action Required: Fix Renovate Configuration" and stopped
                    every PR (lib-pub#24: a public repo extending a private preset). Named before
                    UNWIRED, which would say nothing runs without saying why.
  renovate UNWIRED  a repo carries a Renovate config on its default branch and has NO
                    Dependency Dashboard: the config exists and nothing runs it. The Mend app's
                    installation is a HAND-PICKED repo list, so the usual cause is a repo never
                    added to it (catalog went silent that way; platform, docs and
                    plugins were added by hand 2026-11-14) -- the row names that one grant.
                    A config committed inside UNWIRED_GRACE_H is not judged yet: an installed app
                    onboards a pushed config within minutes, so a day without a dashboard is the
                    app not reaching the repo. A failed commit-date read judges it anyway.
  renovate UNCOVERED  a the repo registry row with status "active" whose default branch carries
                    NO Renovate config and whose row has no `renovate: "none -- <reason>"` opt-out.
                    Every other check here judges a repo that already has a config, so a repo
                    that never got one was invisible: platform, plugins and docs
                    (2026-11-14) had never had a Renovate PR, and nothing said so. The registry is
                    the list of what must be covered; the clone walk only adds to it. An
                    unreadable registry is one unqueried row, never "nothing to cover".
  unqueried         a dashboard, its history or the PR list could not be fetched. UNCHECKED is
                    not clean: the CI-schedule audit exits 2 on it.

Rows are the CI-schedule audit rows (workflow "renovate") so they reach the session brief through the
CI-CRON line that already exists, with no new status file and no new scheduled task.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
from collections.abc import Callable

SILENT_D = 9
STUCK_D = 7
UNWIRED_GRACE_H = 24
APP = "app/renovate"
CONFIG_FILES = ("renovate.json", "renovate.json5", ".github/renovate.json", ".github/renovate.json5",
                ".renovaterc", ".renovaterc.json", ".renovaterc.json5")
WAITING = ("Awaiting Schedule", "Pending Status Checks", "Rate-Limited", "Errored")
PENDING = "Pending Status Checks"
AWAITING = "Awaiting Schedule"
APPROVAL = "Pending Approval"  # dependencyDashboardApproval: `<!-- approve-branch=... -->` lines
# A hold whose release condition can be READ (ci-kit renovate/default.json5, database server major
# rule): (branch suffix, URL for the new major, what a non-zero `count` there means). Docker Hub's
# tags API filters by substring and reports `count`; pg19 read 0 and pg18 read 328 on 2026-11-26.
HELD_GATES = (("major-database-server-images",
               "https://hub.docker.com/v2/repositories/timescale/timescaledb-ha/tags?page_size=1&name=pg{}",
               "timescale/timescaledb-ha has a pg{} tag"),)
_TO_MAJOR = re.compile(r"\bto v(\d+)\b")
LOCK = "renovate/lock-file-maintenance"
# Lock refreshes that sit in Awaiting Schedule all week by design. pip-compile's own manager default
# is lockFileMaintenance.branchTopic 'pip-compile-refresh' (lib/modules/manager/pip-compile/index.ts),
# so a repo whose only lock is a requirements.lock (stack) lists THAT branch, not LOCK.
LOCKS = (LOCK, "renovate/pip-compile-refresh")
_BRANCH = re.compile(r"<!--\s*[a-z-]+-branch=(\S+?)\s*-->")
# WARNs are noise (no releaseTimestamp, hidden unicode) EXCEPT the ones that mean a file was SKIPPED:
# Renovate's pip-compile manager logs `WARN pip-compile error` when it cannot parse a lock's header
# (`-o`, `--python-platform`, a space instead of `=`) and `continue`s -- that lock then never moves,
# with every check green (ci-kit renovate/default.json5 pip-compile block, stack#823).
_SKIPPED_FILE = re.compile(r"WARN: (pip-compile|.*source file|No lock files associated with a package file"
                           r"|Package file references a file|lock file acts as source file)")
_EDITS_Q = ('query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){issue(number:$n)'
            '{userContentEdits(first:100){nodes{editedAt diff}}}}}')

Run = Callable[..., "tuple[int, str]"]


def _utc(iso: object) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def sections(body: str) -> dict[str, list[str]]:
    """Dashboard H2 section -> the branch names listed under it (Repository Problems -> lines)."""
    out: dict[str, list[str]] = {}
    cur = None
    for line in (body or "").split("## Detected Dependencies")[0].splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
            out.setdefault(cur, [])
        elif cur == "Repository Problems" and ("ERROR" in line or _SKIPPED_FILE.search(line)):
            out[cur].append(line.strip(" -"))
        elif cur:
            m = _BRANCH.search(line)
            if m and not m.group(1).startswith(("all", "create-all")):
                out[cur].append(m.group(1))
    return out


def pending_since(branch: str, versions: list[tuple[str, str]],
                  section: str = PENDING) -> tuple[str | None, bool]:
    """(oldest edit time of the unbroken run of versions listing `branch` under `section`, is_floor).

    `versions` is newest-first (editedAt, body). is_floor: every fetched version lists it, so the
    true start is at least that old -- the fetched history ended first, not the pending run.
    """
    since = None
    for at, body in versions:
        if branch not in sections(body).get(section, []):
            return since, False
        since = at
    return since, bool(versions)


def approval_lines(body: str) -> dict[str, str]:
    """"Pending Approval" branch -> its dashboard line (the PR title, which names "to vN")."""
    out: dict[str, str] = {}
    cur = None
    for line in (body or "").split("## Detected Dependencies")[0].splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
        elif cur == APPROVAL and (m := _BRANCH.search(line)):
            out[m.group(1)] = line[m.end():].strip()
    return out


def held(body: str, versions: list[tuple[str, str]] | None, now: dt.datetime) -> list[dict]:
    """Every "Pending Approval" line with its age; `days` None when the history was unreadable."""
    out = []
    for b, title in approval_lines(body).items():
        since, floor = pending_since(b, versions, APPROVAL) if versions is not None else (None, False)
        t = _utc(since)
        out.append({"branch": b, "title": title, "since": since, "floor": floor,
                    "days": (now - t).days if t is not None else None})
    return out


def held_note(items: list[dict]) -> str:
    return "HELD for approval: " + "; ".join(
        f"{h['branch']} {'?' if h['days'] is None else h['days']}{'+' if h['floor'] else ''}d" for h in items)


def gate_met(run: Run, item: dict) -> str | None:
    """The release condition of a held branch, read: a 'met' sentence, None (not met / no gate),
    or 'unqueried' when the fact could not be read."""
    m = _TO_MAJOR.search(item["title"])
    for suffix, url, met in HELD_GATES:
        if not item["branch"].endswith(suffix):
            continue
        if m is None:
            return "unqueried"  # a gated branch whose title names no major: cannot ask
        got = _json(run, ["curl", "-fsS", "--max-time", "20", url.format(m.group(1))])
        if not isinstance(got, dict) or not isinstance(got.get("count"), int):
            return "unqueried"
        return met.format(m.group(1)) if got["count"] > 0 else None
    return None


def ran_in_window(versions: list[tuple[str, str]] | None, now: dt.datetime) -> bool:
    """A dashboard version edited inside SILENT_D days that does not list LOCK as awaiting: Renovate
    ran inside its schedule recently and evaluated lock maintenance. No history -> False."""
    for at, body in versions or []:
        t = _utc(at)
        if t is not None and (now - t).days < SILENT_D \
                and not set(LOCKS) & set(sections(body).get(AWAITING, [])):
            return True
    return False


def evaluate(repo: str, body: str | None, versions: list[tuple[str, str]] | None,
             newest_pr_at: str | None, pr_ok: bool, created_at: str | None,
             now: dt.datetime) -> dict:
    """One dashboard -> one the CI-schedule audit row. Pure: every fetch happens in `gather`."""
    row: dict = {"repo": repo, "workflow": "renovate", "state": "active", "kinds": [],
                 "streak": None, "streak_is_floor": False, "last_run_at": newest_pr_at,
                 "last_success_at": None, "last_conclusion": None, "overdue_h": SILENT_D * 24,
                 "evidence": {"newest_renovate_pr": newest_pr_at, "dashboard_created": created_at}}
    if body is None or not pr_ok:
        row["kinds"].append("unqueried")
        return row
    sec = sections(body)
    waiting = sum(len(sec.get(s, [])) for s in WAITING)
    if ran_in_window(versions, now):
        # the perennial lock-maintenance listings, and Renovate is running
        waiting -= len(set(LOCKS) & set(sec.get(AWAITING, [])))
    row["evidence"]["waiting"] = waiting
    ref = _utc(newest_pr_at) or _utc(created_at)
    if waiting and ref is not None and (now - ref).days >= SILENT_D:
        last = f"since {str(newest_pr_at)[:10]}" if newest_pr_at else "EVER (dashboard " \
            f"{str(created_at)[:10]})"
        row["kinds"].append(f"renovate SILENT {(now - ref).days}d: no Renovate PR {last}, "
                            f"{waiting} update(s) waiting on the Dependency Dashboard")
    if versions is None:
        row["kinds"].append("unqueried")
    else:
        for b in sec.get(PENDING, []):
            since, floor = pending_since(b, versions)
            t = _utc(since)
            if t is not None and (now - t).days >= STUCK_D:
                row["kinds"].append(f"renovate STUCK: {b} pending {(now - t).days}{'+' if floor else ''}d "
                                    f"(since {str(since)[:10]}) - the age wait never ends: "
                                    "no release timestamp, or a re-pushed tag")
    errored = sec.get("Errored", []) + sec.get("Repository Problems", [])
    if errored:
        row["kinds"].append(f"renovate ERRORED: {'; '.join(errored[:2])}")
    hl = held(body, versions, now)
    if hl:  # informational: a hold is a decision, its age is the only thing to say about it
        row["evidence"]["held"] = hl
        row["note"] = held_note(hl)
    return row


def apply_gates(run: Run, row: dict) -> dict:
    """Read each held branch's release condition (network, so outside the pure `evaluate`)."""
    for h in row["evidence"].get("held") or []:
        h["gate"] = met = gate_met(run, h)
        if met == "unqueried":
            if "unqueried" not in row["kinds"]:
                row["kinds"].append("unqueried")
        elif met:
            row["kinds"].append(f"renovate HELD GATE MET: {h['branch']} held "
                                f"{'?' if h['days'] is None else h['days']}d - {met}; write the "
                                "upgrade plan, then approves it on the Dependency Dashboard")
    return row


def unwired(configured: set[str], dashboards: set[str]) -> list[str]:
    return sorted(r for r in configured if r.lower() not in {d.lower() for d in dashboards})


def uncovered(active: list[str], configured: set[str], dashboards: set[str], optouts: dict[str, str],
              blind: set[str]) -> list[str]:
    """Registry-active repos with no Renovate config, no dashboard (a dashboard means Renovate
    found a config), no opt-out, and that GitHub DID answer about (`blind` rows are unqueried)."""
    skip = {s.lower() for s in (*configured, *dashboards, *optouts, *blind)}
    return sorted(r for r in active if r.lower() not in skip)


def _json(run: Run, cmd: list[str]) -> object | None:
    rc, out = run(cmd)
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def config_touched_at(run: Run, slug: str) -> dt.datetime | None:
    """Newest default-branch commit touching any Renovate config file, or None (unreadable)."""
    owner, name = slug.split("/", 1)
    hist = " ".join(f'h{i}:history(first:1,path:"{f}"){{nodes{{committedDate}}}}'
                    for i, f in enumerate(CONFIG_FILES))
    got = _json(run, ["gh", "api", "graphql", "-f", f'query=query{{repository(owner:"{owner}",name:"{name}")'
                      f'{{defaultBranchRef{{target{{... on Commit{{{hist}}}}}}}}}}}'])
    try:
        tgt = got["data"]["repository"]["defaultBranchRef"]["target"]  # type: ignore[index]
        dates = [_utc(n["committedDate"]) for i in range(len(CONFIG_FILES)) for n in tgt[f"h{i}"]["nodes"]]
    except (TypeError, KeyError):
        return None
    return max((d for d in dates if d is not None), default=None)


def _config_query(slug: str) -> str:
    owner, name = slug.split("/", 1)
    files = " ".join(f'f{i}:object(expression:"HEAD:{f}"){{__typename}}' for i, f in enumerate(CONFIG_FILES))
    return f'query{{repository(owner:"{owner}",name:"{name}"){{{files}}}}}'


def configured_repos(root: pathlib.Path, run: Run, slug_of: Callable[[str], str | None],
                     archived: frozenset[str] | set[str] = frozenset(),
                     extra: list[str] | tuple[str, ...] = (), *, owner: str) -> tuple[set[str], set[str]]:
    """(configured, unreadable): every cloned repo -- and every `extra` slug (the registry's
    active rows, cloned or not) -- whose GitHub default branch carries a Renovate config, and
    every one GitHub could not be asked about. All lower-cased.

    The clone only names the repo; the config is read from GitHub. The local `origin/HEAD` was
    the old source and it lies: ci-kit's pointed at a long-gone `origin/base` (2026-11-03), so
    a repo with renovate.json and no Dependency Dashboard was never UNWIRED. A stale fetch lies
    the same way about a config added since.

    `archived` (lower-cased slugs, from the stack registry) are not asked about: an archived
    repo keeps its renovate.json forever and Renovate never runs there.
    """
    slugs: set[str] = set()
    for d in sorted(p for p in root.iterdir() if (p / ".git").exists()):
        rc, url = run(["git", "remote", "get-url", "origin"], d)
        slug = slug_of(url) if rc == 0 else None
        if slug and slug.startswith(owner.lower() + "/") and slug not in archived:
            slugs.add(slug)
    slugs |= {s.lower() for s in extra if s.lower() not in archived}
    found: set[str] = set()
    blind: set[str] = set()
    for slug in sorted(slugs):
        got = _json(run, ["gh", "api", "graphql", "-f", f"query={_config_query(slug)}"])
        try:
            objs = got["data"]["repository"]  # type: ignore[index]
            if any(objs[f"f{i}"] for i in range(len(CONFIG_FILES))):
                found.add(slug)
        except (TypeError, KeyError):
            blind.add(slug)
    return found, blind


def gather(now: dt.datetime, run: Run, root: pathlib.Path, slug_of: Callable[[str], str | None],
           archived: frozenset[str] | set[str] = frozenset(), *,
           active: list[str] | None, optouts: dict[str, str] | None, owner: str,
           install_url: str) -> list[dict]:
    """Every Renovate row. `active` / `optouts` are the stack registry's active slugs and its
    Renovate opt-outs (the caller's repo registry); `owner` the account searched; `install_url` the
    Renovate app's installation page an UNWIRED row names. None = the registry could not be read, which is an unqueried coverage row, never "nothing must be covered"."""
    found = _json(run, ["gh", "search", "issues", "Dependency Dashboard in:title", "--owner", owner,
                        "--author", APP, "--state", "open", "--limit", "100",
                        "--json", "repository,number"])
    if not isinstance(found, list) or not found:
        # Zero dashboards is what a broken search returns too: blind, never "nothing to watch".
        return [evaluate(f"{owner}/*", None, None, None, False, None, now)]
    rows, seen = [], set()
    for hit in found:
        repo = f"{owner}/{hit['repository']['name']}"
        if repo.lower() in archived:
            continue  # its dashboard stays open and never updates again: not SILENT, gone
        seen.add(repo.lower())
        num = int(hit["number"])
        issue = _json(run, ["gh", "api", f"repos/{repo}/issues/{num}"])
        body = issue.get("body") if isinstance(issue, dict) else None
        prs = _json(run, ["gh", "pr", "list", "-R", repo, "--author", APP, "--state", "all",
                          "--limit", "1", "--json", "createdAt"])
        hist = _json(run, ["gh", "api", "graphql", "-f", f"query={_EDITS_Q}", "-F", f"o={owner}",
                           "-F", f"r={repo.split('/')[1]}", "-F", f"n={num}"])
        try:
            nodes = hist["data"]["repository"]["issue"]["userContentEdits"]["nodes"]
            versions = [(str(n["editedAt"]), str(n.get("diff") or "")) for n in nodes]
        except (TypeError, KeyError):
            versions = None
        if versions is not None and body is not None:
            versions = [(now.isoformat(), body), *versions]
        newest = prs[0].get("createdAt") if isinstance(prs, list) and prs else None
        rows.append(apply_gates(run, evaluate(repo, body, versions, newest, isinstance(prs, list),
                                              issue.get("created_at") if isinstance(issue, dict) else None,
                                              now)))
    # an opted-out row is not asked about: its answer could only blind the run, never find anything
    ask = tuple(r for r in active or () if r.lower() not in {o.lower() for o in optouts or {}})
    configured, blind = configured_repos(root, run, slug_of, archived, ask, owner=owner)
    broken = config_errors(run, owner)
    if broken is None:
        rows.append(evaluate(f"{owner}/* (config-error issues)", None, None, None, False, None, now))
        broken = {}
    for repo, why in sorted(broken.items()):
        row = next((r for r in rows if r.get("repo", "").lower() == repo), None)
        if row is None:
            row = evaluate(f"{owner}/{repo.split('/', 1)[1]}", "", [], None, True, None, now)
            row["kinds"] = []
            rows.append(row)
        row["kinds"].append(f"renovate CONFIG ERROR: {why} - Renovate stops all PRs until fixed")
    for repo in unwired(configured, seen | set(broken)):
        touched = config_touched_at(run, repo)
        if touched is not None and (now - touched).total_seconds() < UNWIRED_GRACE_H * 3600:
            continue  # a config pushed today: the app has not had its chance to onboard it
        row = evaluate(repo, "", [], None, True, None, now)
        row["evidence"]["config_touched"] = touched.isoformat() if touched else None
        row["kinds"] = ["renovate UNWIRED: a Renovate config on the default branch and NO Dependency "
                        f"Dashboard{' since ' + str(touched)[:10] if touched else ''} - the Renovate app "
                        f"never ran there; add {repo.split('/', 1)[1]} to the Renovate app at {install_url}"]
        rows.append(row)
    if active is None or optouts is None:
        rows.append(evaluate(f"{owner}/* (stack registry coverage)", None, None, None, False, None, now))
    else:
        for repo in uncovered(active, configured, seen | set(broken), optouts, blind):
            row = evaluate(repo, "", [], None, True, None, now)
            row["kinds"] = ["renovate UNCOVERED: active in the repo registry with NO Renovate config on "
                            "the default branch and no `renovate` opt-out - nothing bumps its "
                            "dependencies or Actions pins"]
            rows.append(row)
    for repo in sorted(r for r in blind if r.lower() not in seen):
        rows.append(evaluate(repo, None, None, None, False, None, now))  # could not look: unqueried
    return rows


def config_errors(run: Run, owner: str) -> dict[str, str] | None:
    """{owner/name (lower): error type} for every open "Action Required: Fix Renovate Configuration"
    issue, or None when the search failed.

    Renovate opens that issue and STOPS opening PRs when it cannot load a repo's config (lib-pub#24,
    2026-11-03: a public repo extending a private preset). The repo then has no Dependency Dashboard,
    so without this it read as UNWIRED -- right that nothing runs, wrong about why.
    """
    # No colon in the query: gh quotes "Action Required:" into invalid search syntax.
    hits = _json(run, ["gh", "search", "issues", "Fix Renovate Configuration", "--match", "title",
                       "--owner", owner, "--author", APP, "--state", "open", "--limit", "100",
                       "--json", "repository,body"])
    if not isinstance(hits, list):
        return None
    out: dict[str, str] = {}
    for h in hits:
        m = re.search(r"Error type:\s*(.+)", str(h.get("body") or ""))
        out[f"{owner}/{h['repository']['name']}".lower()] = m.group(1).strip() if m else "see the issue"
    return out



_FX_OWNER = "acme"  # selftest fixture account
_FX_INSTALL = "https://github.com/settings/installations/1"  # selftest fixture app page

def selftest() -> list[str]:
    f: list[str] = []
    now = dt.datetime(2026, 10, 24, 5, 0, tzinfo=dt.UTC)

    def dash(awaiting: tuple[str, ...] = (), pending: tuple[str, ...] = (), extra: str = "") -> str:
        a = "".join(f" - [ ] <!-- unschedule-branch={b} -->chore(deps): {b}\n" for b in awaiting)
        p = "".join(f" - [ ] <!-- unpend-branch={b} -->chore(deps): {b}\n" for b in pending)
        return (f"intro\n{extra}## Awaiting Schedule\n\n{a} - [ ] <!-- create-all-awaiting-schedule-prs -->x\n"
                f"## Pending Status Checks\n\n{p}## Detected Dependencies\n - <!-- unpend-branch=nope -->\n")

    def ago(days: float) -> str:
        return (now - dt.timedelta(days=days)).isoformat()

    s = sections(dash(("renovate/a", "renovate/b"), ("renovate/p",)))
    if s.get("Awaiting Schedule") != ["renovate/a", "renovate/b"] or s.get(PENDING) != ["renovate/p"]:
        f.append(f"dashboard sections misparsed (create-all or Detected Dependencies leaked?): {s}")
    # THE CASE: svc-q -- things waiting, a dashboard 13 days old, never one Renovate PR.
    tq = evaluate("o/tq", dash(("renovate/a",)), [], None, True, ago(13), now)
    if not any(k.startswith("renovate SILENT 13d") and "EVER" in k for k in tq["kinds"]):
        f.append(f"a never-PR'd repo with updates waiting 13 days was not SILENT: {tq['kinds']}")
    # stack on a Friday: last PR 6 days ago is the weekly window, not silence.
    if evaluate("o/ti", dash(("renovate/a",)), [], ago(6), True, ago(30), now)["kinds"]:
        f.append("a repo inside one weekly cycle was reported silent")
    # Quiet is not silent: nothing waiting, no PR for months.
    if evaluate("o/q", dash(), [], ago(90), True, ago(120), now)["kinds"]:
        f.append("a repo with NOTHING waiting was reported silent")
    # vault-api (2026-11-04): only lock maintenance awaiting, last PR 17d ago, and an in-window
    # run 3 days ago moved it to Other Branches -> quiet. Both directions, and a real update beside it.
    lock = dash((LOCK,))
    ran = (ago(3), f"intro\n## Other Branches\n\n - [ ] <!-- other-branch={LOCK} -->x\n## Detected Dependencies\n")
    if evaluate("o/cb", lock, [(now.isoformat(), lock), ran], ago(17), True, ago(30), now)["kinds"]:
        f.append("lock maintenance alone, with an in-window run 3d ago, was reported silent")
    if not any(k.startswith("renovate SILENT 17d") for k in
               evaluate("o/cb", lock, [(now.isoformat(), lock), (ago(4), lock)], ago(17), True, ago(30), now)["kinds"]):
        f.append("lock maintenance awaiting with NO in-window run in 9 days was not SILENT")
    if not any(k.startswith("renovate SILENT 17d") for k in
               evaluate("o/cb", dash((LOCK, "renovate/a")), [(now.isoformat(), lock), ran], ago(17), True,
                        ago(30), now)["kinds"]):
        f.append("a real update waiting beside lock maintenance was not SILENT")
    # pip-compile's refresh branch is the same perennial listing (stack requirements.lock).
    pcl = dash(("renovate/pip-compile-refresh",))
    pran = (ago(3), "intro\n## Other Branches\n\n - [ ] <!-- other-branch=renovate/pip-compile-refresh -->x\n"
                    "## Detected Dependencies\n")
    if evaluate("o/pc", pcl, [(now.isoformat(), pcl), pran], ago(17), True, ago(30), now)["kinds"]:
        f.append("pip-compile-refresh alone, with an in-window run 3d ago, was reported silent")
    if not any(k.startswith("renovate SILENT 17d") for k in
               evaluate("o/pc", pcl, [(now.isoformat(), pcl), (ago(4), pcl)], ago(17), True, ago(30), now)["kinds"]):
        f.append("pip-compile-refresh awaiting with NO in-window run in 9 days was not SILENT")
    if not any(k.startswith("renovate SILENT 17d") for k in
               evaluate("o/cb", lock, [(now.isoformat(), lock), (ago(12), ran[1])], ago(17), True, ago(30), now)["kinds"]):
        f.append("an in-window run OLDER than SILENT_D counted as live")
    # THE OTHER CASE: tools's git-refs pin, pending in every version for 8 days.
    body = dash(pending=("renovate/pin",))
    hist = [(ago(0), body), (ago(3), body), (ago(8), body), (ago(9), dash())]
    lm = evaluate("o/lm", body, hist, ago(0.5), True, ago(20), now)
    if not any(k.startswith("renovate STUCK: renovate/pin pending 8d") for k in lm["kinds"]):
        f.append(f"a branch pending 8 days was not STUCK: {lm['kinds']}")
    young = [(ago(0), body), (ago(2), body), (ago(5), dash())]
    if evaluate("o/lm", body, young, ago(0.5), True, ago(20), now)["kinds"]:
        f.append("a branch pending 2 days (inside the 3-day age wait) was reported stuck")
    # History that ends while still pending: the run is AT LEAST that long, and says so.
    floor = evaluate("o/lm", body, [(ago(0), body), (ago(10), body)], ago(0.5), True, ago(20), now)
    if not any("pending 10+d" in k for k in floor["kinds"]):
        f.append(f"a pending run longer than the fetched history claimed to be exact: {floor['kinds']}")
    err = evaluate("o/e", dash(extra="## Repository Problems\n\n - ERROR: boom\n - WARN: meh\n"),
                   [], ago(1), True, ago(9), now)
    if not any(k.startswith("renovate ERRORED: ERROR: boom") for k in err["kinds"]) \
            or any("meh" in k for k in err["kinds"]):
        f.append(f"a Repository Problems ERROR was missed, or a WARN reported: {err['kinds']}")
    # A skipped lock is the one WARN that is reported; the dashboard's real rendering, emoji and all.
    skip = evaluate("o/s", dash(extra="## Repository Problems\n\n - ⚠️ WARN: pip-compile error\n"
                                      " - ⚠️ WARN: Some release(s) did not have a releaseTimestamp\n"
                                      " - ⚠️ WARN: pip-compile: Source file path outside of repository\n"),
                    [], ago(1), True, ago(9), now)
    if not any("pip-compile error" in k for k in skip["kinds"]) \
            or not any("outside of repository" in k for k in skip["kinds"]) \
            or any("releaseTimestamp" in k for k in skip["kinds"]):
        f.append(f"a skipped-lock WARN was missed, or a noise WARN reported: {skip['kinds']}")
    # Blindness is never clean.
    if evaluate("o/x", None, None, None, True, None, now)["kinds"] != ["unqueried"]:
        f.append("an unfetchable dashboard was not unqueried")
    if "unqueried" not in evaluate("o/x", dash(), [], None, False, ago(1), now)["kinds"]:
        f.append("an unfetchable Renovate PR list was read as 'never opened one'")
    if "unqueried" not in evaluate("o/x", dash(pending=("p",)), None, ago(1), True, ago(9), now)["kinds"]:
        f.append("an unfetchable edit history acquitted every pending branch")
    if unwired({"acme/A", "acme/b"}, {"acme/a"}) != ["acme/b"]:
        f.append("a configured repo with no dashboard was not UNWIRED (or case broke the join)")

    def fake(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        return (1, "") if cmd[:3] == ["gh", "search", "issues"] else (0, "[]")
    got = gather(now, fake, pathlib.Path("."), lambda u: None, active=[], optouts={},
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
    if len(got) != 1 or got[0]["kinds"] != ["unqueried"]:
        f.append(f"a failed dashboard search was not ONE unqueried row: {got}")
    # An archived repo's dashboard stays open forever and never updates: no row, not SILENT.
    def one_dash(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        hit = cmd[:3] == ["gh", "search", "issues"] and "Dependency Dashboard in:title" in cmd
        return 0, json.dumps([{"repository": {"name": "Gone"}, "number": 1}]) if hit else "[]"
    live = gather(now, one_dash, pathlib.Path("."), lambda u: None, active=[], optouts={},
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
    gone = gather(now, one_dash, pathlib.Path("."), lambda u: None, {f"{_FX_OWNER.lower()}/gone"},
                  active=[], optouts={}, owner=_FX_OWNER, install_url=_FX_INSTALL)
    if [r["repo"] for r in live] != [f"{_FX_OWNER}/Gone"] or gone:
        f.append(f"an archived repo's dashboard was not dropped (or a live one was): {live} / {gone}")

    # The config is read from GitHub, not the clone's refs: a hit is configured, a miss is not,
    # and a failed query is blind -- never "no config".
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        for n in ("hit", "miss", "fail"):
            (pathlib.Path(tmp) / n / ".git").mkdir(parents=True)

        def gh(cmd: list[str], cwd: object = None) -> tuple[int, str]:
            if cmd[:3] == ["git", "remote", "get-url"]:
                return 0, f"https://github.com/{_FX_OWNER}/{pathlib.Path(str(cwd)).name}.git"
            q = cmd[-1]
            if '"fail"' in q:
                return 1, ""
            hit = '"hit"' in q
            return 0, json.dumps({"data": {"repository": {f"f{i}": ({"__typename": "Blob"} if hit and i == 0
                                                                     else None)
                                                          for i in range(len(CONFIG_FILES))}}})
        slug = lambda u: u.split("github.com/")[1][:-4].lower()  # noqa: E731
        conf, blind = configured_repos(pathlib.Path(tmp), gh, slug, owner=_FX_OWNER)
        # an archived repo is not asked about: neither configured (UNWIRED) nor blind (unqueried)
        gone = {f"{_FX_OWNER.lower()}/hit", f"{_FX_OWNER.lower()}/fail"}
        if configured_repos(pathlib.Path(tmp), gh, slug, gone, owner=_FX_OWNER) != (set(), set()):
            f.append("configured_repos asked GitHub about a registry-archived repo")
    # A config-error issue names the cause and replaces UNWIRED; a failed search is blind.
    def cfg(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        if "Fix Renovate Configuration" in cmd:
            return 0, json.dumps([{"repository": {"name": "Pub"}, "body": "x\nError type: Cannot find preset\n"}])
        return 0, "[]"
    if config_errors(cfg, _FX_OWNER) != {f"{_FX_OWNER.lower()}/pub": "Cannot find preset"}:
        f.append(f"a config-error issue was not read: {config_errors(cfg, _FX_OWNER)}")
    if config_errors(lambda cmd, cwd=None: (1, ""), _FX_OWNER) is not None:
        f.append("a failed config-error search was read as 'no errors'")
    o = _FX_OWNER.lower()
    if conf != {f"{o}/hit"} or blind != {f"{o}/fail"}:
        f.append(f"GitHub-read config detection wrong: configured={conf} blind={blind}")
    f += _selftest_uncovered(now)
    f += _selftest_held(now)
    return f


def _selftest_held(now: dt.datetime) -> list[str]:
    """THE CASE (2026-11-26): ci-kit holds a database-server major for approval. It leaves "Pending
    Status Checks", so STUCK goes quiet; HELD must say how long, never as a finding, and the gate
    turning true (a timescaledb-ha pg19 tag) IS one. An unreadable Docker Hub is blind."""
    f: list[str] = []
    br = "renovate/major-database-server-images"
    body = ("intro\n## Pending Approval\n\nThese branches will be created by Renovate only once you click "
            f"their checkbox below.\n\n - [ ] <!-- approve-branch={br} -->chore(deps): update database server "
            "images to v19 (held for dba: extension support + upgrade plan)\n"
            " - [ ] <!-- approve-branch=renovate/edoburu-pgbouncer-2.x -->chore(deps): update edoburu/pgbouncer "
            "docker tag to v2 (held for dba approval)\n"
            " - [ ] <!-- approve-all-pending-prs -->**Create all pending approval PRs at once**\n"
            "## Detected Dependencies\n")
    pend = f"intro\n## Pending Status Checks\n\n - [ ] <!-- unpend-branch={br} -->x\n## Detected Dependencies\n"
    hist = [(now.isoformat(), body), ((now - dt.timedelta(days=12)).isoformat(), body),
            ((now - dt.timedelta(days=13)).isoformat(), pend)]
    row = evaluate("o/ti", body, hist, (now - dt.timedelta(days=1)).isoformat(), True, None, now)
    if row["kinds"]:
        f.append(f"a held update was reported as a finding (or STUCK): {row['kinds']}")
    if [(h["branch"], h["days"]) for h in row["evidence"].get("held", [])] != \
            [(br, 12), ("renovate/edoburu-pgbouncer-2.x", 12)] or "major-database-server-images 12d" not in row.get("note", ""):
        f.append(f"held branches or their age misread (approve-all leaked?): {row['evidence'].get('held')} "
                 f"/ {row.get('note')}")
    asked: list[str] = []

    def hub(count: object):
        def run(cmd: list[str], cwd: object = None) -> tuple[int, str]:
            asked.append(cmd[-1])
            return (1, "") if count is None else (0, json.dumps({"count": count, "results": []}))
        return run
    shut = apply_gates(hub(0), json.loads(json.dumps(row)))
    if shut["kinds"] or len(asked) != 1 or not asked[0].endswith("name=pg19"):
        f.append(f"a gate not met was reported, or the wrong tag (or a gateless branch) was asked: "
                 f"{shut['kinds']} {asked}")
    met = apply_gates(hub(3), json.loads(json.dumps(row)))["kinds"]
    if len(met) != 1 or not met[0].startswith(f"renovate HELD GATE MET: {br} held 12d - "
                                              "timescale/timescaledb-ha has a pg19 tag"):
        f.append(f"a met gate (a pg19 tag exists) was not a finding naming it: {met}")
    if apply_gates(hub(None), json.loads(json.dumps(row)))["kinds"] != ["unqueried"]:
        f.append("an unreadable Docker Hub read as 'gate not met' instead of unqueried")
    blind = evaluate("o/ti", body, None, None, True, None, now)
    if any(h["days"] is not None for h in blind["evidence"].get("held", [])) or "unqueried" not in blind["kinds"]:
        f.append("an unreadable history gave a held age, or was not unqueried")
    return f


def _selftest_uncovered(now: dt.datetime) -> list[str]:
    """THE CASE (2026-11-14): an active registry row with no config and no opt-out is UNCOVERED,
    whether or not it is cloned; a configured, opted-out, dashboarded or archived row is not; a
    row GitHub would not answer about is unqueried, not uncovered; an unreadable registry blinds."""
    import tempfile

    f: list[str] = []
    live = {"in_stack": True, "status": "active", "role": "r", "watch": [], "kind": "lib", "hosts": [],
            "homelab": False, "uses": []}
    rows = [{**live, "repo": "Cov", "checkout": "Cov"}, {**live, "repo": "Bare", "checkout": None},
            {**live, "repo": "Out", "checkout": None, "renovate": "none -- docs only, nothing pinned"},
            {**live, "repo": "Dash", "checkout": None}, {**live, "repo": "Blind", "checkout": None},
            {"repo": "Old", "checkout": None, "in_stack": False, "status": "archived", "role": "r",
             "reason": "dead", "archived_on": "2026-01-01"}]
    asked: list[str] = []
    touched = [(now - dt.timedelta(days=3)).isoformat()]

    def gh(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        if cmd[:3] == ["gh", "search", "issues"]:
            return 0, json.dumps([{"repository": {"name": "Dash"}, "number": 1}]
                                 if "Dependency Dashboard in:title" in cmd else [])
        if cmd[:3] == ["gh", "api", "graphql"] and "history(first:1" in cmd[-1]:
            return 0, json.dumps({"data": {"repository": {"defaultBranchRef": {"target": {
                f"h{i}": {"nodes": [{"committedDate": touched[0]}] if i == 0 else []}
                for i in range(len(CONFIG_FILES))}}}}})
        if cmd[:3] == ["gh", "api", "graphql"] and "object(expression" in cmd[-1]:
            name = re.search(r'name:"([^"]+)"', cmd[-1]).group(1)  # type: ignore[union-attr]
            asked.append(name)
            if name == "blind":
                return 1, ""
            return 0, json.dumps({"data": {"repository": {f"f{i}": ({"__typename": "Blob"}
                                                                    if name == "cov" and i == 0 else None)
                                                          for i in range(len(CONFIG_FILES))}}})
        return 0, "[]"
    with tempfile.TemporaryDirectory() as tmp:
        # what a repo registry yields for `rows`: active in-stack slugs, opt-outs, archived (lower-cased)
        active = [f"{_FX_OWNER}/{r['repo']}" for r in rows if r.get("status") == "active"]
        optouts = {f"{_FX_OWNER}/{r['repo']}".lower(): r["renovate"] for r in rows if r.get("renovate")}
        archived = {f"{_FX_OWNER}/{r['repo']}".lower() for r in rows if r.get("status") == "archived"}
        root = pathlib.Path(tmp, "clones")
        root.mkdir()  # nothing cloned: the registry alone must name what is uncovered
        got = gather(now, gh, root, lambda u: None, archived, active=active, optouts=optouts,
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
        blinded = gather(now, gh, root, lambda u: None, archived, active=None, optouts=None,
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
        touched[0] = (now - dt.timedelta(hours=2)).isoformat()
        fresh = gather(now, gh, root, lambda u: None, archived, active=active, optouts=optouts,
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
    # Cov: config 3 days old, no dashboard -> UNWIRED naming the grant; 2 hours old -> not yet judged.
    cov = [k for r in got if r["repo"].lower() == f"{_FX_OWNER.lower()}/cov" for k in r["kinds"]]
    if not (len(cov) == 1 and cov[0].startswith("renovate UNWIRED") and f"add cov to the Renovate app at {_FX_INSTALL}"
            in cov[0]):
        f.append(f"a 3-day-old config with no dashboard was not UNWIRED naming the app grant: {cov}")
    if any(r["repo"].lower() == f"{_FX_OWNER.lower()}/cov" for r in fresh):
        f.append("a config pushed 2 hours ago was judged UNWIRED inside the grace period")
    unc = [r["repo"] for r in got if any(k.startswith("renovate UNCOVERED") for k in r["kinds"])]
    if unc != [f"{_FX_OWNER}/Bare"]:
        f.append(f"UNCOVERED should name exactly the active row with no config and no opt-out: {unc}")
    if "old" in asked or any("old" in str(r["repo"]).lower() for r in got):
        f.append(f"an archived registry row was asked about or reported: asked={asked}")
    if not any(r["repo"] == f"{_FX_OWNER.lower()}/blind" and r["kinds"] == ["unqueried"] for r in got):
        f.append(f"a row GitHub would not answer about was not unqueried: {got}")
    if not {"bare", "cov"} <= set(asked) or "out" in asked:
        f.append(f"an active row was not asked about, or an opted-out one was: asked={asked}")
    if not any(r["repo"].endswith("(stack registry coverage)") and r["kinds"] == ["unqueried"] for r in blinded) \
            or any(k.startswith("renovate UNCOVERED") for r in blinded for k in r["kinds"]):
        f.append("an unreadable registry was not one unqueried coverage row")
    return f
