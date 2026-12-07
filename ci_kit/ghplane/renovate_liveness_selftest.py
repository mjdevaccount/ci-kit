"""renovate_liveness's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`renovate_liveness.selftest()` calls `run()`.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import tempfile

from ci_kit.ghplane import renovate_liveness as R

_FX_OWNER = "acme"  # selftest fixture account
_FX_INSTALL = "https://github.com/settings/installations/1"  # selftest fixture app page


def _dash(awaiting: tuple[str, ...] = (), pending: tuple[str, ...] = (), extra: str = "") -> str:
    a = "".join(f" - [ ] <!-- unschedule-branch={b} -->chore(deps): {b}\n" for b in awaiting)
    p = "".join(f" - [ ] <!-- unpend-branch={b} -->chore(deps): {b}\n" for b in pending)
    return (f"intro\n{extra}## Awaiting Schedule\n\n{a} - [ ] <!-- create-all-awaiting-schedule-prs -->x\n"
            f"## Pending Status Checks\n\n{p}## Detected Dependencies\n - <!-- unpend-branch=nope -->\n")


def _ago(now: dt.datetime, days: float) -> str:
    return (now - dt.timedelta(days=days)).isoformat()


def _selftest_silent(now: dt.datetime) -> list[str]:
    """SILENT: waiting updates and no PR; lock maintenance; in-window runs."""
    f: list[str] = []
    s = R.sections(_dash(("renovate/a", "renovate/b"), ("renovate/p",)))
    if s.get("Awaiting Schedule") != ["renovate/a", "renovate/b"] or s.get(R.PENDING) != ["renovate/p"]:
        f.append(f"dashboard R.sections misparsed (create-all or Detected Dependencies leaked?): {s}")
    # THE CASE: svc-q -- things waiting, a dashboard 13 days old, never one Renovate PR.
    tq = R.evaluate("o/tq", _dash(("renovate/a",)), [], None, True, _ago(now, 13), now)
    if not any(k.startswith("renovate SILENT 13d") and "EVER" in k for k in tq["kinds"]):
        f.append(f"a never-PR'd repo with updates waiting 13 days was not SILENT: {tq['kinds']}")
    # stack on a Friday: last PR 6 days ago is the weekly window, not silence.
    if R.evaluate("o/ti", _dash(("renovate/a",)), [], _ago(now, 6), True, _ago(now, 30), now)["kinds"]:
        f.append("a repo inside one weekly cycle was reported silent")
    # Quiet is not silent: nothing waiting, no PR for months.
    if R.evaluate("o/q", _dash(), [], _ago(now, 90), True, _ago(now, 120), now)["kinds"]:
        f.append("a repo with NOTHING waiting was reported silent")
    # vault-api (2026-11-04): only lock maintenance awaiting, last PR 17d ago, and an in-window
    # run 3 days ago moved it to Other Branches -> quiet. Both directions, and a real update beside it.
    lock = _dash((R.LOCK,))
    ran = (_ago(now, 3), f"intro\n## Other Branches\n\n - [ ] <!-- other-branch={R.LOCK} -->x\n## Detected Dependencies\n")
    if R.evaluate("o/cb", lock, [(now.isoformat(), lock), ran], _ago(now, 17), True, _ago(now, 30), now)["kinds"]:
        f.append("lock maintenance alone, with an in-window run 3d ago, was reported silent")
    if not any(k.startswith("renovate SILENT 17d") for k in
               R.evaluate("o/cb", lock, [(now.isoformat(), lock), (_ago(now, 4), lock)], _ago(now, 17), True, _ago(now, 30), now)["kinds"]):
        f.append("lock maintenance awaiting with NO in-window run in 9 days was not SILENT")
    if not any(k.startswith("renovate SILENT 17d") for k in
               R.evaluate("o/cb", _dash((R.LOCK, "renovate/a")), [(now.isoformat(), lock), ran], _ago(now, 17), True,
                        _ago(now, 30), now)["kinds"]):
        f.append("a real update waiting beside lock maintenance was not SILENT")
    # pip-compile's refresh branch is the same perennial listing (stack requirements.lock).
    pcl = _dash(("renovate/pip-compile-refresh",))
    pran = (_ago(now, 3), "intro\n## Other Branches\n\n - [ ] <!-- other-branch=renovate/pip-compile-refresh -->x\n"
                    "## Detected Dependencies\n")
    if R.evaluate("o/pc", pcl, [(now.isoformat(), pcl), pran], _ago(now, 17), True, _ago(now, 30), now)["kinds"]:
        f.append("pip-compile-refresh alone, with an in-window run 3d ago, was reported silent")
    if not any(k.startswith("renovate SILENT 17d") for k in
               R.evaluate("o/pc", pcl, [(now.isoformat(), pcl), (_ago(now, 4), pcl)], _ago(now, 17), True, _ago(now, 30), now)["kinds"]):
        f.append("pip-compile-refresh awaiting with NO in-window run in 9 days was not SILENT")
    if not any(k.startswith("renovate SILENT 17d") for k in
               R.evaluate("o/cb", lock, [(now.isoformat(), lock), (_ago(now, 12), ran[1])], _ago(now, 17), True,
                          _ago(now, 30), now)["kinds"]):
        f.append("an in-window run OLDER than SILENT_D counted as live")
    return f


def _selftest_stuck(now: dt.datetime) -> list[str]:
    """STUCK, ERRORED, skipped-lock WARNs, blindness, UNWIRED join."""
    f: list[str] = []
    # THE OTHER CASE: tools's git-refs pin, pending in every version for 8 days.
    body = _dash(pending=("renovate/pin",))
    hist = [(_ago(now, 0), body), (_ago(now, 3), body), (_ago(now, 8), body), (_ago(now, 9), _dash())]
    lm = R.evaluate("o/lm", body, hist, _ago(now, 0.5), True, _ago(now, 20), now)
    if not any(k.startswith("renovate STUCK: renovate/pin pending 8d") for k in lm["kinds"]):
        f.append(f"a branch pending 8 days was not STUCK: {lm['kinds']}")
    young = [(_ago(now, 0), body), (_ago(now, 2), body), (_ago(now, 5), _dash())]
    if R.evaluate("o/lm", body, young, _ago(now, 0.5), True, _ago(now, 20), now)["kinds"]:
        f.append("a branch pending 2 days (inside the 3-day age wait) was reported stuck")
    # History that ends while still pending: the run is AT LEAST that long, and says so.
    floor = R.evaluate("o/lm", body, [(_ago(now, 0), body), (_ago(now, 10), body)], _ago(now, 0.5), True, _ago(now, 20), now)
    if not any("pending 10+d" in k for k in floor["kinds"]):
        f.append(f"a pending run longer than the fetched history claimed to be exact: {floor['kinds']}")
    err = R.evaluate("o/e", _dash(extra="## Repository Problems\n\n - ERROR: boom\n - WARN: meh\n"),
                   [], _ago(now, 1), True, _ago(now, 9), now)
    if not any(k.startswith("renovate ERRORED: ERROR: boom") for k in err["kinds"]) \
            or any("meh" in k for k in err["kinds"]):
        f.append(f"a Repository Problems ERROR was missed, or a WARN reported: {err['kinds']}")
    # A skipped lock is the one WARN that is reported; the dashboard's real rendering, emoji and all.
    skip = R.evaluate("o/s", _dash(extra="## Repository Problems\n\n - ⚠\ufe0f WARN: pip-compile error\n"
                                      " - ⚠\ufe0f WARN: Some release(s) did not have a releaseTimestamp\n"
                                      " - ⚠\ufe0f WARN: pip-compile: Source file path outside of repository\n"),
                    [], _ago(now, 1), True, _ago(now, 9), now)
    if not any("pip-compile error" in k for k in skip["kinds"]) \
            or not any("outside of repository" in k for k in skip["kinds"]) \
            or any("releaseTimestamp" in k for k in skip["kinds"]):
        f.append(f"a skipped-lock WARN was missed, or a noise WARN reported: {skip['kinds']}")
    # Blindness is never clean.
    if R.evaluate("o/x", None, None, None, True, None, now)["kinds"] != ["unqueried"]:
        f.append("an unfetchable dashboard was not unqueried")
    if "unqueried" not in R.evaluate("o/x", _dash(), [], None, False, _ago(now, 1), now)["kinds"]:
        f.append("an unfetchable Renovate PR list was read as 'never opened one'")
    if "unqueried" not in R.evaluate("o/x", _dash(pending=("p",)), None, _ago(now, 1), True, _ago(now, 9), now)["kinds"]:
        f.append("an unfetchable edit history acquitted every pending branch")
    if R.unwired({"acme/A", "acme/b"}, {"acme/a"}) != ["acme/b"]:
        f.append("a configured repo with no dashboard was not UNWIRED (or case broke the join)")

    return f


def _selftest_gather(now: dt.datetime) -> list[str]:
    """gather(): a failed search is one unqueried row; archived dashboards drop."""
    f: list[str] = []
    def fake(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        return (1, "") if cmd[:3] == ["gh", "search", "issues"] else (0, "[]")
    got = R.gather(now, fake, pathlib.Path("."), lambda u: None, active=[], optouts={},
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
    if len(got) != 1 or got[0]["kinds"] != ["unqueried"]:
        f.append(f"a failed dashboard search was not ONE unqueried row: {got}")
    # An archived repo's dashboard stays open forever and never updates: no row, not SILENT.
    def one_dash(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        hit = cmd[:3] == ["gh", "search", "issues"] and "Dependency Dashboard in:title" in cmd
        return 0, json.dumps([{"repository": {"name": "Gone"}, "number": 1}]) if hit else "[]"
    live = R.gather(now, one_dash, pathlib.Path("."), lambda u: None, active=[], optouts={},
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
    gone = R.gather(now, one_dash, pathlib.Path("."), lambda u: None, {f"{_FX_OWNER.lower()}/gone"},
                  active=[], optouts={}, owner=_FX_OWNER, install_url=_FX_INSTALL)
    if [r["repo"] for r in live] != [f"{_FX_OWNER}/Gone"] or gone:
        f.append(f"an archived repo's dashboard was not dropped (or a live one was): {live} / {gone}")

    return f


def _selftest_config(now: dt.datetime) -> list[str]:
    """Config read from GitHub, not clone refs; config-error issues."""
    f: list[str] = []
    # The config is read from GitHub, not the clone's refs: a hit is configured, a miss is not,
    # and a failed query is blind -- never "no config".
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
                                                          for i in range(len(R.CONFIG_FILES))}}})
        slug = lambda u: u.split("github.com/")[1][:-4].lower()  # noqa: E731
        conf, blind = R.configured_repos(pathlib.Path(tmp), gh, slug, owner=_FX_OWNER)
        # an archived repo is not asked about: neither configured (UNWIRED) nor blind (unqueried)
        gone = {f"{_FX_OWNER.lower()}/hit", f"{_FX_OWNER.lower()}/fail"}
        if R.configured_repos(pathlib.Path(tmp), gh, slug, gone, owner=_FX_OWNER) != (set(), set()):
            f.append("configured_repos asked GitHub about a registry-archived repo")
    # A config-error issue names the cause and replaces UNWIRED; a failed search is blind.
    def cfg(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        if "Fix Renovate Configuration" in cmd:
            return 0, json.dumps([{"repository": {"name": "Pub"}, "body": "x\nError type: Cannot find preset\n"}])
        return 0, "[]"
    if R.config_errors(cfg, _FX_OWNER) != {f"{_FX_OWNER.lower()}/pub": "Cannot find preset"}:
        f.append(f"a config-error issue was not read: {R.config_errors(cfg, _FX_OWNER)}")
    if R.config_errors(lambda cmd, cwd=None: (1, ""), _FX_OWNER) is not None:
        f.append("a failed config-error search was read as 'no errors'")
    o = _FX_OWNER.lower()
    if conf != {f"{o}/hit"} or blind != {f"{o}/fail"}:
        f.append(f"GitHub-read config detection wrong: configured={conf} blind={blind}")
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
    row = R.evaluate("o/ti", body, hist, (now - dt.timedelta(days=1)).isoformat(), True, None, now)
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
    shut = R.apply_gates(hub(0), json.loads(json.dumps(row)))
    if shut["kinds"] or len(asked) != 1 or not asked[0].endswith("name=pg19"):
        f.append(f"a gate not met was reported, or the wrong tag (or a gateless branch) was asked: "
                 f"{shut['kinds']} {asked}")
    met = R.apply_gates(hub(3), json.loads(json.dumps(row)))["kinds"]
    if len(met) != 1 or not met[0].startswith(f"renovate HELD GATE MET: {br} held 12d - "
                                              "timescale/timescaledb-ha has a pg19 tag"):
        f.append(f"a met gate (a pg19 tag exists) was not a finding naming it: {met}")
    if R.apply_gates(hub(None), json.loads(json.dumps(row)))["kinds"] != ["unqueried"]:
        f.append("an unreadable Docker Hub read as 'gate not met' instead of unqueried")
    blind = R.evaluate("o/ti", body, None, None, True, None, now)
    if any(h["days"] is not None for h in blind["evidence"].get("held", [])) or "unqueried" not in blind["kinds"]:
        f.append("an unreadable history gave a held age, or was not unqueried")
    return f



def _selftest_uncovered(now: dt.datetime) -> list[str]:
    """THE CASE (2026-11-14): an active registry row with no config and no opt-out is UNCOVERED,
    whether or not it is cloned; a configured, opted-out, dashboarded or archived row is not; a
    row GitHub would not answer about is unqueried, not uncovered; an unreadable registry blinds."""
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
                for i in range(len(R.CONFIG_FILES))}}}}})
        if cmd[:3] == ["gh", "api", "graphql"] and "object(expression" in cmd[-1]:
            name = re.search(r'name:"([^"]+)"', cmd[-1]).group(1)  # type: ignore[union-attr]
            asked.append(name)
            if name == "blind":
                return 1, ""
            return 0, json.dumps({"data": {"repository": {f"f{i}": ({"__typename": "Blob"}
                                                                    if name == "cov" and i == 0 else None)
                                                          for i in range(len(R.CONFIG_FILES))}}})
        return 0, "[]"
    with tempfile.TemporaryDirectory() as tmp:
        # what a repo registry yields for `rows`: active in-stack slugs, opt-outs, archived (lower-cased)
        active = [f"{_FX_OWNER}/{r['repo']}" for r in rows if r.get("status") == "active"]
        optouts = {f"{_FX_OWNER}/{r['repo']}".lower(): r["renovate"] for r in rows if r.get("renovate")}
        archived = {f"{_FX_OWNER}/{r['repo']}".lower() for r in rows if r.get("status") == "archived"}
        root = pathlib.Path(tmp, "clones")
        root.mkdir()  # nothing cloned: the registry alone must name what is uncovered
        got = R.gather(now, gh, root, lambda u: None, archived, active=active, optouts=optouts,
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
        blinded = R.gather(now, gh, root, lambda u: None, archived, active=None, optouts=None,
                 owner=_FX_OWNER, install_url=_FX_INSTALL)
        touched[0] = (now - dt.timedelta(hours=2)).isoformat()
        fresh = R.gather(now, gh, root, lambda u: None, archived, active=active, optouts=optouts,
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


def run() -> list[str]:
    now = dt.datetime(2026, 10, 24, 5, 0, tzinfo=dt.UTC)
    f: list[str] = []
    for part in (_selftest_silent, _selftest_stuck, _selftest_gather, _selftest_config,
                 _selftest_uncovered, _selftest_held):
        f += part(now)
    return f
