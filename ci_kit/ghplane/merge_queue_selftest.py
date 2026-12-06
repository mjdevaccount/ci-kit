"""merge_queue's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`merge_queue.selftest()` calls `run()`.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import pathlib
import tempfile

from ci_kit.ghplane import merge_queue
from ci_kit.ghplane.merge_queue import (
    MERGIFY,
    MERGIFY_APP_ID,
    OWNER_CONTEXT,
    QUEUE_CONTEXT,
    SERVED_FRESH_DAYS,
    SERVED_SETTLE_MIN,
    UNREAD,
    VAR,
    _baseline,
    plan_cutover,
    plan_rollback,
    served,
    shape,
    switch,
    unserved,
)

# `served` is clocked from the REAL now (switch() calls it without one: a fixed date would turn every
# fixture stale as the calendar moves); `unserved` fixtures use the fixed `now`.
REAL_NOW = dt.datetime.now(dt.UTC)
now = dt.datetime(2026, 11, 30, 23, 0, tzinfo=dt.UTC)

ago = lambda m: (REAL_NOW - dt.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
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


spr = lambda n, m, sha, **kw: {"number": n, "createdAt": ago(m), "headRefName": f"b{n}",  # noqa: E731
                               "baseRefName": "main", "headRefOid": sha, **kw}
acted = [spr(2, 60, "s2"), spr(1, 120, "s1")]

def head(age_min: float, **verdicts: str) -> dict:
    nodes = [{"__typename": "CheckRun", "name": n.replace("_", " "), "status": "COMPLETED", "conclusion": v}
             for n, v in verdicts.items()]
    return {"oid": "abc", "committedDate": (now - dt.timedelta(minutes=age_min)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "statusCheckRollup": {"contexts": {"nodes": nodes}}}


pr = {"number": 7, "url": "https://github.com/o/r/pull/7", "title": "x", "isDraft": False, "mergeStateStatus": "CLEAN"}
req = ["unit tests", "review gate"]
green_old = head(240, unit_tests="SUCCESS", review_gate="SUCCESS")
st = {"branch": "main", "strict": True, "var": "", "ruleset_ids": [], "armed": [3, 5], "mergify_yml": True,
      "heads": ["a" * 40], "trains": [],
      "checks": [{"context": "unit tests", "app_id": 15368}, {"context": QUEUE_CONTEXT, "app_id": None}]}
done = {**st, "strict": False, "var": MERGIFY, "ruleset_ids": [9], "armed": [], "heads": [],
        "checks": [{"context": "unit tests", "app_id": 15368}]}
row = lambda op, ok, before: {"repo": "o/r", "op": op, "applied": ok, "before": before}  # noqa: E731
lax = {**st, "strict": False, "checks": [{"context": "unit tests", "app_id": 15368}]}


def _served_verdicts(fails: list[str]) -> None:
    """served(): which PR decides, settle and freshness clocks."""
    now = REAL_NOW
    if served("o/r", "main", fake(acted, {"s2": 2}), now)[0] != "yes":
        fails.append("served: a Mergify check-run on the newest PR opened since .mergify.yml landed = served")
    got = served("o/r", "main", fake(acted, {"s1": 2}), now)
    if got[0] != "no" or "#2" not in got[1]:
        fails.append(f"served: the NEWEST settled PR decides -- Mergify ignored #2 after acting on #1 = not served now: {got}")
    if served("o/r", "main", fake([spr(3, 4, "s3"), *acted], {"s2": 2}), now)[0] != "yes":
        fails.append(f"served: a PR pushed under {SERVED_SETTLE_MIN} min ago with no run yet is skipped, never 'no'")
    day = 60 * 24
    got = served("o/r", "main", fake([spr(8, 8 * day, "s8")], {"s8": 2}), now)
    if got[0] != "unproven" or "fresh evidence" not in got[1]:
        fails.append(f"served: a deciding run on a head pushed {SERVED_FRESH_DAYS}+ days ago is history, not proof: {got}")
    if served("o/r", "main", fake([spr(9, 6 * day, "s9")], {"s9": 2}), now)[0] != "yes":
        fails.append(f"served: a run on a head pushed under {SERVED_FRESH_DAYS} days ago is proof")
    if served("o/r", "main", fake([spr(10, 3, "s10")], {}, pushed={"s10": 60}), now)[0] != "unproven":
        fails.append("served: the settle clock is the LATER of push and PR open (a branch pushed before its PR opened)")
    if served("o/r", "main", fake([spr(11, 60, "s11")], {}, pushed={"s11": 90}), now)[0] != "no":
        fails.append("served: a PR opened 60 min ago on a head pushed 90 min ago is settled: no run = 'no'")
    if served("o/r", "main", fake(acted, {"s1": 2}, pushed={"s2": 3}), now)[0] != "yes":
        fails.append("served: the settle clock is the head's PUSH (its check suite), not when the PR was opened")


def _served_evidence(fails: list[str]) -> None:
    """served(): no run, no app, unreadable and unparsable reads."""
    now = REAL_NOW
    got = served("o/r", "main", fake(acted, {}), now)
    if got[0] != "no" or "dashboard.mergify.com" not in got[1]:
        fails.append(f"served: no Mergify run, app on GitHub (a check suite) = disabled on Mergify's side: {got}")
    got = served("o/r", "main", fake(acted, {}, suites=False), now)
    if got[0] != "no" or "Installed GitHub Apps > Mergify > Configure" not in got[1]:
        fails.append(f"served: no run and no check suite = the app is not on the repo, name the fix: {got}")
    if served("o/r", "main", fake([spr(4, 400, "s4")], {"s4": 2}, since=300), now)[0] != "unproven":
        fails.append("served: a PR opened BEFORE .mergify.yml landed proves nothing either way")
    if served("o/r", "main", fake([spr(5, 3, "s5")], {}), now)[0] != "unproven":
        fails.append(f"served: only a PR younger than {SERVED_SETTLE_MIN} min, no run yet = unproven, not 'no'")
    if served("o/r", "main", fake([spr(6, 60, "s6", headRefName="mergify/merge-queue/x"),
                                   spr(7, 60, "s7", baseRefName="stack")], {"s6": 1, "s7": 1}), now)[0] != "unproven":
        fails.append("served: Mergify's own draft PRs and PRs off the default branch are not evidence")
    for broken in ("path=.mergify.yml", "--state all", "/check-runs?", "/check-suites?"):
        got = served("o/r", "main", fake(acted, {"s2": 2}, broken=broken), now)
        if got[0] != UNREAD:
            fails.append(f"served: an unreadable {broken!r} is UNREAD, never 'yes': {got}")
    for raw in (("/check-runs?", "null\n"), ("/check-suites?", "{}"), ("--state all", "not json")):
        got = served("o/r", "main", fake(acted, {"s2": 2}, raw=raw), now)
        if got[0] != UNREAD:
            fails.append(f"served: an unparsable {raw!r} is UNREAD, never 'yes': {got}")


def _served_refusal(fails: list[str]) -> None:
    """The cutover refusal driven by served(), both directions; nothing written."""
    # the cutover refusal, dry run and --apply: nothing but reads issued
    # the tree is shaped (only `served` decides), and a guard broken by a mutant writes a sandbox
    real = {k: vars(merge_queue)[k] for k in ("shape", "RECORD", "OWNERS_MAP")}
    tmp = tempfile.TemporaryDirectory()
    vars(merge_queue).update(shape=lambda *a, **k: [], RECORD=pathlib.Path(tmp.name) / "r.jsonl",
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
        vars(merge_queue).update(real)
        tmp.cleanup()


def _unserved_basics(fails: list[str]) -> None:
    """unserved(): when a green PR Mergify has not landed pages."""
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


def _unserved_dequeue(fails: list[str]) -> None:
    """unserved(): a Mergify dequeue, and a held (stability-days) PR."""
    # a Mergify DEQUEUE with every required check green: a brief line, then unserved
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


def _switch_plans(fails: list[str]) -> None:
    """plan_cutover / plan_rollback."""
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
    if [s[0] for s in plan_cutover(done)]:
        fails.append("a cut-over repo with no open head plans nothing (idempotent)")
    back = plan_rollback({**done, "heads": ["b" * 40]}, st)
    bprot = json.loads(back[0][2])
    if [s[0].split(" ")[0] for s in back] != ["classic", "delete", "delete", "merge"] or bprot["strict"] is not True or \
            [c["context"] for c in bprot["checks"]] != ["unit tests", QUEUE_CONTEXT] or \
            back[1][0] != f"delete {VAR}" or json.loads(back[-1][2])["state"] != "pending":
        fails.append(f"rollback: classic restored FIRST, var, ruleset, owner pending on heads: {back}")


def _baselines(fails: list[str]) -> None:
    """_baseline(): which recorded before a rollback restores."""
    # the baseline: first cutover since the last applied rollback, applied or not; never a cut state
    if _baseline("o/r", [row("cutover", False, st), row("cutover", True, done)]) != st:
        fails.append("a failed first cutover + a re-run: rollback restores the FIRST before, not the cut state")
    if _baseline("o/r", [row("cutover", True, st), row("rollback", True, done), row("cutover", True, st)]) != st or \
            _baseline("o/r", [row("cutover", True, st), row("rollback", True, done)]) is not None:
        fails.append("an applied rollback closes the cycle: the next cutover's before is the baseline")
    if _baseline("o/r", [row("cutover", True, done)]) is not None or _baseline("o/r", []) is not None:
        fails.append("a recorded before that is already cut over (or none) is refused, never restored")
    if _baseline("o/r", [row("cutover", True, lax), row("cutover", True, done)]) != lax:
        fails.append("a repo that never required queue/position (strict off) still has a rollback baseline")
    if "classic" in [s[0].split(" ")[0] for s in plan_cutover(lax)]:
        fails.append("strict already off and no queue/position: cutover leaves classic protection alone")


def _preflight(fails: list[str]) -> None:
    """shape() as the cutover preflight reads it."""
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


def run() -> list[str]:
    fails: list[str] = []
    for part in (_unserved_basics, _unserved_dequeue, _switch_plans, _baselines, _preflight,
                 _served_verdicts, _served_evidence, _served_refusal):
        part(fails)
    return fails
