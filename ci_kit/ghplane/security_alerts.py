"""GitHub security alerts left OPEN -- CodeQL / Scorecard (code scanning) and Dependabot.

WHY THIS EXISTS. CodeQL default setup and Dependabot ALERTS write their findings to the
repository's Security tab and nowhere else: no failed run, no red check, no PR (Dependabot's update
PRs can stay off when another bot owns updates). An alert nobody opens the Security tab to read is
a scanner that never ran, as far as anyone can tell. So the open counts ride a daily audit row
(workflow "gh-security").

  open alerts   ONE row for the owner: per repository, open code-scanning alerts (public repos;
                a private one has no code scanning without paid GHAS) and open Dependabot alerts,
                with the worst severity. OPEN = UNTRIAGED: a false positive or an accepted risk is
                DISMISSED with its reason on GitHub, which takes it out of this count. A finding.
  secrets       open SECRET-SCANNING alerts on a public repository: a live credential published.
                A finding.
  public leaks  the caller's `leak_scan` verdict over every public repository (for example
                ci-consumer-words-history with a digest-only deny file and a shrink-only baseline of
                what was already public). A NEW key is a finding; an unread repo is unqueried.
  unqueried     the repository list, or any repository's alerts, could not be read. UNCHECKED is
                not clean. Whether each scanner is SWITCHED ON is not this row's question --
                ci-repo-settings-audit holds that.
"""
from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable

WORKFLOW = "gh-security"
RANK = {"critical": 4, "high": 3, "error": 3, "medium": 2, "moderate": 2, "warning": 2,
        "low": 1, "note": 1}

Run = Callable[..., "tuple[int, str]"]


def _worst(sev: list[str]) -> str:
    return max(sev, key=lambda s: RANK.get(s, 0)) if sev else ""


def _part(name: str, sev: list[str]) -> str:
    worst = _worst(sev)
    return f"{name} {len(sev)}" + (f" ({sum(s == worst for s in sev)} {worst})" if worst else "")


def evaluate(scan: dict[str, list[str] | None] | None, dep: dict[str, list[str] | None] | None,
             now: dt.datetime, sec: dict[str, list[str] | None] | None = None,
             leaks: dict | None = None, owner: str = "") -> dict:
    """Severities of open alerts per repo (None = unreadable) -> one ci-schedule-audit row. Pure."""
    row: dict = {"repo": f"{owner}/*", "workflow": WORKFLOW, "state": "active", "kinds": [],
                 "streak": None, "streak_is_floor": False, "last_run_at": now.isoformat(timespec="seconds"),
                 "last_success_at": None, "last_conclusion": None, "overdue_h": None, "evidence": {}}
    if scan is None or dep is None:
        row["kinds"].append("unqueried")
        row["evidence"] = {"error": "the repository list could not be read"}
        return row
    sec = sec or {}
    blind = sorted([f"code-scanning:{r}" for r, v in scan.items() if v is None]
                   + [f"dependabot:{r}" for r, v in dep.items() if v is None]
                   + [f"secret-scanning:{r}" for r, v in sec.items() if v is None]
                   + [f"public-leak:{r}" for r in (leaks or {}).get("unread", {})])
    s_open = {r: v for r, v in sorted(scan.items()) if v}
    d_open = {r: v for r, v in sorted(dep.items()) if v}
    row["evidence"] = {"code_scanning_open": {r: len(v) for r, v in s_open.items()},
                       "dependabot_open": {r: len(v) for r, v in d_open.items()},
                       "secret_scanning_open": {r: len(v) for r, v in sorted(sec.items()) if v},
                       "public_leak": leaks, "repos_read": len(dep), "unread": blind}
    parts = []
    if s_open:
        parts.append(f"{sum(map(len, s_open.values()))} open code-scanning alert(s): "
                     + ", ".join(_part(r, v) for r, v in s_open.items()))
    if d_open:
        parts.append(f"{sum(map(len, d_open.values()))} open Dependabot alert(s): "
                     + ", ".join(_part(r, v) for r, v in d_open.items()))
    s_sec = {r: v for r, v in sorted(sec.items()) if v}
    if s_sec:
        parts.append(f"{sum(map(len, s_sec.values()))} open SECRET-SCANNING alert(s): "
                     + ", ".join(f"{r} {len(v)}" for r, v in s_sec.items()) + " - rotate, then close")
    if leaks and leaks.get("new"):
        parts.append("NEW private words in a public history: "
                     + ", ".join(f"{r} {len(k)} key(s)" for r, k in leaks["new"].items())
                     + " - fix by a fresh-history extraction, never a rewrite")
    if parts:
        row["kinds"].append("; ".join(parts) + " - UNTRIAGED: fix, or dismiss with a reason (Security tab)")
    if blind:
        row["kinds"].append("unqueried")
    return row


def _severities(run: Run, path: str, jq: str) -> list[str] | None:
    rc, out = run(["gh", "api", "--paginate", path, "--jq", jq])
    if rc != 0:
        return None
    return [ln.strip().lower() for ln in out.splitlines() if ln.strip()]


def gather(now: dt.datetime, run: Run, leak_scan: Callable[[list], dict] | None = None,
           *, owner: str) -> list[dict]:
    """`owner`: the account or organisation whose repositories are read. `leak_scan([(public repo,
    default branch)]) -> {"new": {repo: [keys]}, "shrink": {...}, "unread": {repo: why}}`; None skips it."""
    rc, out = run(["gh", "repo", "list", owner, "--no-archived", "--limit", "500", "--json",
                   "name,visibility,defaultBranchRef"])
    repos = None
    branch: dict[str, str] = {}
    if rc == 0:
        try:
            got = json.loads(out)
            repos = [(str(x["name"]), str(x["visibility"]).lower()) for x in got] if isinstance(got, list) else None
            branch = {str(x["name"]): str((x.get("defaultBranchRef") or {}).get("name") or "")
                      for x in got} if isinstance(got, list) else {}
        except (ValueError, KeyError, TypeError):
            repos = None
    if not repos:
        return [evaluate(None, None, now, owner=owner)]
    scan: dict[str, list[str] | None] = {}
    dep: dict[str, list[str] | None] = {}
    sec: dict[str, list[str] | None] = {}
    for name, vis in repos:
        dep[name] = _severities(run, f"repos/{owner}/{name}/dependabot/alerts?state=open&per_page=100",
                                ".[].security_vulnerability.severity")
        if vis == "public":
            sec[name] = _severities(run, f"repos/{owner}/{name}/secret-scanning/alerts?state=open&per_page=100",
                                    ".[].secret_type")
            got = _severities(run, f"repos/{owner}/{name}/code-scanning/alerts?state=open&per_page=100",
                              ".[] | (.rule.security_severity_level // .rule.severity)")
            if got is None:
                # GitHub answers 404 "no analysis found" for a repository nothing scans (the profile
                # README repo). That is a coverage question, ci-repo-settings-audit's (it declares
                # where code_scanning is on), so a repo whose default setup READS not-configured is
                # left out here; any other failure stays unread.
                rc, state = run(["gh", "api", f"repos/{owner}/{name}/code-scanning/default-setup", "--jq", ".state"])
                if rc == 0 and state.strip() == "not-configured":
                    continue
            scan[name] = got
    leaks = None
    if leak_scan is not None:
        pub = [(n, branch.get(n, "")) for n, v in repos if v == "public"]
        missing = [n for n, b in pub if not b]
        leaks = leak_scan([(n, b) for n, b in pub if b])
        leaks.setdefault("unread", {}).update({n: "no default branch in the listing" for n in missing})
    return [evaluate(scan, dep, now, sec, leaks, owner)]


def _fake(answers: dict[str, tuple[int, str]]) -> Run:
    def run(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        key = next((k for k in answers if k in " ".join(cmd)), None)
        return answers[key] if key else (1, "")
    return run


_NOW = dt.datetime(2026, 12, 2, 3, 0, tzinfo=dt.UTC)


def selftest() -> list[str]:
    return _selftest_alerts() + _selftest_leak()


def _selftest_alerts() -> list[str]:
    f: list[str] = []
    now = _NOW
    # clean: everything read, nothing open -> no kinds (silent in the brief)
    if evaluate({"lib": []}, {"lib": [], "app": []}, now)["kinds"]:
        f.append("an all-clear account produced a finding")
    # THE CASE: a first day's alerts -- 4 Dependabot (1 critical) on one repo, one CodeQL high
    got = evaluate({"lib": ["high"]}, {"app": ["medium", "critical", "medium", "medium"], "lib": []}, now)["kinds"]
    if len(got) != 1 or "1 open code-scanning alert(s): lib 1 (1 high)" not in got[0] \
            or "4 open Dependabot alert(s): app 4 (1 critical)" not in got[0]:
        f.append(f"open alerts were not named per repo with the worst severity: {got}")
    # blind never reads clean, and never hides what WAS read
    got = evaluate({"lib": None}, {"lib": [], "app": ["high"]}, now)["kinds"]
    if "unqueried" not in got or not any("app 1 (1 high)" in k for k in got):
        f.append(f"an unreadable repo hid the other's alerts or read clean: {got}")
    if evaluate(None, None, now)["kinds"] != ["unqueried"]:
        f.append("an unreadable repository list was not unqueried")

    fake = _fake
    listing = json.dumps([{"name": "lib", "visibility": "PUBLIC"}, {"name": "app", "visibility": "PRIVATE"}])
    world = {"repo list": (0, listing), "lib/dependabot": (0, ""), "app/dependabot": (0, "critical\nlow\n"),
             "lib/code-scanning/alerts": (0, ""), "lib/secret-scanning": (0, "")}
    got = gather(now, fake(world), owner="o")[0]
    if not got["kinds"] or "app 2 (1 critical)" not in got["kinds"][0] or "code-scanning:app" in str(got["evidence"]):
        f.append(f"gather misread the account or scanned a private repo's code scanning: {got}")
    world["lib/code-scanning/alerts"] = (1, "")  # a 404/403 from gh is rc 1
    world["lib/code-scanning/default-setup"] = (0, "configured\n")
    if "unqueried" not in gather(now, fake(world), owner="o")[0]["kinds"]:
        f.append("a failed code-scanning read on a CONFIGURED repo was not unqueried")
    world["lib/code-scanning/default-setup"] = (0, "not-configured\n")
    if "unqueried" in gather(now, fake(world), owner="o")[0]["kinds"]:
        f.append("a repo nothing scans (default setup not-configured) was unqueried, not left out")
    # secret scanning: an open alert on a public repo is named; an unreadable one is unqueried
    world["lib/code-scanning/default-setup"] = (0, "configured\n")
    world["lib/code-scanning/alerts"] = (0, "")
    world["lib/secret-scanning"] = (0, "github_personal_access_token\n")
    got = gather(now, fake(world), owner="o")[0]["kinds"]
    if not any("1 open SECRET-SCANNING alert(s): lib 1" in k for k in got):
        f.append(f"an open secret-scanning alert was not named: {got}")
    world["lib/secret-scanning"] = (1, "")
    if "unqueried" not in gather(now, fake(world), owner="o")[0]["kinds"]:
        f.append("an unreadable secret-scanning list was not unqueried")
    return f


def _selftest_leak() -> list[str]:
    f: list[str] = []
    now, fake = _NOW, _fake
    world = {"lib/dependabot": (0, ""), "app/dependabot": (0, "critical\nlow\n"), "lib/code-scanning/alerts": (0, ""),
             "lib/code-scanning/default-setup": (0, "configured\n"), "lib/secret-scanning": (0, "")}
    # the public leak scan: gets ONLY the public repos with their default branch; NEW keys are a
    # finding, an unread repo is unqueried, a shrink alone is quiet
    seen: list = []

    def leak(verdict):
        return lambda repos: (seen.append(repos), dict(verdict))[1]
    world["repo list"] = (0, json.dumps([{"name": "lib", "visibility": "PUBLIC", "defaultBranchRef": {"name": "base"}},
                                         {"name": "app", "visibility": "PRIVATE", "defaultBranchRef": {"name": "main"}}]))
    got = gather(now, fake(world), leak({"new": {"lib": ["blob|word sha256:ab"]}, "shrink": {}, "unread": {}}), owner="o")[0]
    if seen != [[("lib", "base")]] or not any("NEW private words in a public history: lib 1 key(s)" in k for k in got["kinds"]):
        f.append(f"the leak scan saw {seen} or its new keys were not a finding: {got['kinds']}")
    got = gather(now, fake(world), leak({"new": {}, "shrink": {"lib": 2}, "unread": {"lib": "exit 2"}}), owner="o")[0]
    if "unqueried" not in got["kinds"] or "public-leak:lib" not in got["evidence"]["unread"]:
        f.append(f"an unread public repo was not unqueried: {got}")
    got = gather(now, fake(world), leak({"new": {}, "shrink": {"lib": 2}, "unread": {}}), owner="o")[0]["kinds"]
    if "unqueried" in got or any("public history" in k for k in got):
        f.append("a baseline shrink alone was a finding")
    if gather(now, fake({"repo list": (0, "not json")}), owner="o")[0]["kinds"] != ["unqueried"]:
        f.append("an unparseable repository list was not unqueried")
    if gather(now, fake({}), owner="o")[0]["kinds"] != ["unqueried"]:
        f.append("a failed gh call was not unqueried")
    return f


if __name__ == "__main__":
    import subprocess
    import sys
    if "--selftest" in sys.argv:
        fails = selftest()
        print("\n".join(fails) or "security_alerts selftest OK")
        sys.exit(1 if fails else 0)

    def _run(cmd: list[str], cwd: object = None) -> tuple[int, str]:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return p.returncode, p.stdout
    if len(sys.argv) != 2:
        print("usage: python -m ci_kit.ghplane.security_alerts OWNER | --selftest", file=sys.stderr)
        sys.exit(2)
    r = gather(dt.datetime.now(dt.UTC), _run, owner=sys.argv[1])[0]
    print(json.dumps({"kinds": r["kinds"], "evidence": r["evidence"]}, indent=1))
    sys.exit(2 if "unqueried" in r["kinds"] else 1 if r["kinds"] else 0)
