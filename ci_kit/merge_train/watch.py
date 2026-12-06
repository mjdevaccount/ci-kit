#!/usr/bin/env python3
"""ci_kit.merge_train.watch -- the merge train's OUTSIDE watcher (ci-kit `ci-merge-train`, v1.25.0).

WHY (2026-11-11). A repo that calls ci-kit's merge-train.yml batches its armed, reviewed PRs into
one `train/<run>` PR, tests it once, lands it by REBASE and CLOSES each constituent (it never
merges them) with the label `landed-via-train` and a comment
`<!-- merge-train:landed train=M head=H sha=S -->`. The train job reports on itself (its run turns
red on a stuck train, every action is a PR comment), but the failures that matter are the ones its
own run cannot see:

  train-stuck        a RIDER in trains at one head for more than STUCK_MIN, measured from the first
                     `<!-- merge-train:rode train=M head=H -->` marker at its CURRENT head -- across
                     every train it rode, not one train's age (a rider recomposed forever into fresh
                     trains never makes any single train old; ci-kit#70 session review, finding 3).
                     Either the job that should land, eject or recompose is not running (cron dead,
                     token expired, workflow disabled), or it is running and its eject-after-
                     RECOMPOSE_LIMIT never fires. Nothing on the PR changes, so nothing else pages.
  train-unfinalized  a train MERGED more than FINAL_MIN ago with no `landed-via-train` label: the
                     finalize pass never ran, so its constituents are still OPEN, armed, and their
                     content is already on main.
  train-unlanded     a constituent CLOSED as landed with no landing record, or whose recorded sha
                     is NOT on the default branch: closed-not-landed, the one loss a train can
                     cause -- the PR looks done and its change is nowhere.
  train-stray-rider  an open PR labelled `in-train` with no open train (and none closed in the last
                     STRAY_GRACE_MIN): pr-autoupdate skips it, so it waits forever.

Only repos with `.github/workflows/merge-train.yml` on the default branch are asked (one extra
GraphQL query each). Pure classification here; the caller does the I/O and puts the rows in its
findings. A "did my PR land" reader uses the same landing record (landing_mark) so it answers
LANDED for a PR a train carried.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable

TRAIN_PREFIX = "train/"
TRAIN_LABEL = "merge-train"
RIDING = "in-train"
LANDED = "landed-via-train"
WORKFLOW = ".github/workflows/merge-train.yml"
#: a rider's time in trains at one head. The train job ejects a rider released from
#: RECOMPOSE_LIMIT (2) stale/stuck trains at one head and closes a train pending past its
#: `stale-minutes` (app: 60), with a 20-min cron: ~3 trains x (60 + 20) min is the most
#: its own logic allows, so past 4h the job is not acting.
STUCK_MIN = 240
FINAL_MIN = 60          # finalize runs on the train's `closed` event, and every cron pass
STRAY_GRACE_MIN = 30    # a train just closed: finalize/release is in flight, not stray
LOOKBACK_H = 48         # constituents closed this recently are checked against main

_MARK = re.compile(r"<!-- merge-train:landed train=(\d+) head=([0-9a-f]{7,40}) sha=([0-9a-f]{7,40}) -->")
_RODE = re.compile(r"<!-- merge-train:rode train=(\d+) head=([0-9a-f]{40}) -->")

QUERY = """query($o:String!,$n:String!){repository(owner:$o,name:$n){
 defaultBranchRef{name}
 trains:pullRequests(states:OPEN,labels:["merge-train"],first:10){nodes{number url title createdAt headRefName}}
 riding:pullRequests(states:OPEN,labels:["in-train"],first:50){nodes{number url title headRefOid
   comments(last:60){nodes{body createdAt}}}}
 merged:pullRequests(states:[MERGED,CLOSED],labels:["merge-train"],first:10,orderBy:{field:UPDATED_AT,direction:DESC}){
   nodes{number url title state mergedAt closedAt labels(first:20){nodes{name}}}}
 landed:pullRequests(states:CLOSED,labels:["landed-via-train"],first:40,orderBy:{field:UPDATED_AT,direction:DESC}){
   nodes{number url title closedAt headRefName comments(last:30){nodes{body}}}}}}"""


def parse_ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def landing_mark(bodies: list[str]) -> tuple[int, str, str] | None:
    """(train, head, sha) from the NEWEST landing comment, or None. The marker is written by
    ci-kit's merge_train finalize; a hand-written copy proves nothing on its own, which is why
    the sha is then checked against the default branch."""
    for body in reversed(bodies):
        m = _MARK.search(body or "")
        if m:
            return int(m.group(1)), m.group(2), m.group(3)
    return None


def rode_since(comments: list[dict], head: str) -> tuple[str, int] | None:
    """(when this rider FIRST rode a train at `head`, how many trains at `head`), or None."""
    at = sorted(str(c.get("createdAt") or "") for c in comments
                for m in _RODE.finditer(c.get("body") or "") if m.group(2) == head)
    return (at[0], len(at)) if at else None


def on_default(read: Callable[[list[str]], tuple[int, str, str]], repo: str, sha: str,
               default: str) -> bool | None:
    """Is `sha` an ancestor of (or equal to) the default branch? None = could not ask."""
    rc, out, _ = read(["api", f"repos/{repo}/compare/{sha}...{default}", "--jq", ".status"])
    if rc != 0:
        return None
    return out.strip() in ("ahead", "identical")


def _age_min(now: dt.datetime, ts: str | None) -> float:
    return (now - parse_ts(ts)).total_seconds() / 60 if ts else 0.0


def classify(repo: str, data: dict, now: dt.datetime,
             is_on_main: Callable[[str, str], bool | None]) -> list[dict]:
    """Pure but for `is_on_main(sha, default)`: the findings for one repo's QUERY payload."""
    r = data["repository"]
    default = (r.get("defaultBranchRef") or {}).get("name") or "main"
    out: list[dict] = []

    def row(pr: dict, kind: str, detail: str, age_min: float) -> dict:
        return {"repo": repo, "number": pr["number"], "url": pr["url"], "title": pr["title"][:70],
                "age_h": round(age_min / 60, 1), "kind": kind, "detail": detail}

    open_trains = [t for t in r["trains"]["nodes"] if t["headRefName"].startswith(TRAIN_PREFIX)]
    for p in r["riding"]["nodes"]:
        since = rode_since((p.get("comments") or {}).get("nodes") or [], p.get("headRefOid") or "")
        age = _age_min(now, since[0]) if since else 0.0
        if since and age > STUCK_MIN:
            out.append(row(p, "train-stuck", f"riding trains at {p['headRefOid'][:12]} for {age / 60:.1f}h "
                           f"across {since[1]} train(s) (> {STUCK_MIN / 60:.0f}h): the merge-train job is not "
                           "landing or ejecting it", age))
    recent_close = False
    for t in r["merged"]["nodes"]:
        closed = t.get("mergedAt") or t.get("closedAt")
        age = _age_min(now, closed)
        recent_close |= bool(closed) and age < STRAY_GRACE_MIN
        labels = {lb["name"] for lb in (t.get("labels") or {}).get("nodes") or []}
        if t.get("state") == "MERGED" and LANDED not in labels and FINAL_MIN < age < LOOKBACK_H * 60:
            out.append(row(t, "train-unfinalized", f"train merged {age:.0f}m ago and never finalized: "
                           "its constituents are still open", age))
    if not open_trains and not recent_close:
        for p in r["riding"]["nodes"]:
            out.append(row(p, "train-stray-rider", f"labelled {RIDING} with no open train: "
                           "pr-autoupdate skips it, so it waits forever", 0))
    for p in r["landed"]["nodes"]:
        if p["headRefName"].startswith(TRAIN_PREFIX):
            continue  # a finalized TRAIN carries the label too
        age = _age_min(now, p.get("closedAt"))
        if age > LOOKBACK_H * 60:
            continue
        mark = landing_mark([c.get("body") or "" for c in (p.get("comments") or {}).get("nodes") or []])
        if not mark:
            out.append(row(p, "train-unlanded", "closed as landed-via-train with no landing record", age))
            continue
        train, _, sha = mark
        on = is_on_main(sha, default)
        if on is None:
            out.append(row(p, "train-unlanded", f"could not check {sha[:12]} (via train #{train}) "
                           f"against {default}", age))
        elif not on:
            out.append(row(p, "train-unlanded", f"closed as landed via train #{train} but {sha[:12]} "
                           f"is not on {default}", age))
    return out


def selftest() -> list[str]:
    fails: list[str] = []
    now = parse_ts("2026-11-11T20:00:00Z")
    ago = lambda m: (now - dt.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    S = "c" * 40

    def pr(n, **k):
        return {"number": n, "url": f"https://github.com/o/r/pull/{n}", "title": f"t{n}", **k}

    def payload(trains=(), riding=(), merged=(), landed=()):
        return {"repository": {"defaultBranchRef": {"name": "main"},
                               "trains": {"nodes": list(trains)}, "riding": {"nodes": list(riding)},
                               "merged": {"nodes": list(merged)}, "landed": {"nodes": list(landed)}}}

    def mark(sha=S):
        return {"comments": {"nodes": [{"body": "x"}, {"body": f"<!-- merge-train:landed train=9 head={'a' * 40} sha={sha} -->"}]}}

    def kinds(d, on=lambda s, b: True):
        return sorted((f["kind"], f["number"]) for f in classify("o/r", d, now, on))

    def check(label, got, want):
        if got != want:
            fails.append(f"{label}: got {got!r}, want {want!r}")

    H = "a" * 40

    def rider(n, *rode_ago, head=H):
        return pr(n, headRefOid=head, comments={"nodes": [
            {"body": f"x\n<!-- merge-train:rode train={i} head={hd} -->", "createdAt": ago(m)}
            for i, (m, hd) in enumerate(rode_ago)]})

    check("clean", kinds(payload(
        trains=[pr(9, createdAt=ago(30), headRefName="train/1")], riding=[rider(1, (30, H))],
        merged=[pr(8, state="MERGED", mergedAt=ago(200), labels={"nodes": [{"name": LANDED}]})],
        landed=[pr(2, closedAt=ago(100), headRefName="feat", **mark())])), [])
    t9 = pr(9, createdAt=ago(10), headRefName="train/9")
    check("stuck fires on a RIDER across trains, though its current train is young",
          kinds(payload(trains=[t9], riding=[rider(1, (STUCK_MIN + 1, H), (100, H), (10, H))])), [("train-stuck", 1)])
    check("an OLD train alone is not the measure",
          kinds(payload(trains=[pr(9, createdAt=ago(STUCK_MIN * 3), headRefName="train/9")], riding=[rider(1, (30, H))])), [])
    check("time-in-train restarts at a new head",
          kinds(payload(trains=[t9], riding=[rider(1, (STUCK_MIN * 2, "b" * 40), (20, H))])), [])
    check("a rider with no rode marker is not timed",
          kinds(payload(trains=[t9], riding=[pr(1, headRefOid=H, comments={"nodes": []})])), [])
    check("rode_since counts trains at this head", rode_since(
        [{"body": f"<!-- merge-train:rode train=1 head={H} -->", "createdAt": ago(50)},
         {"body": f"<!-- merge-train:rode train=2 head={H} -->", "createdAt": ago(5)}], H), (ago(50), 2))
    check("a merge-train label on a non-train head is not a train",
          kinds(payload(trains=[pr(9, createdAt=ago(500), headRefName="feat")], riding=[pr(1)])),
          [("train-stray-rider", 1)])
    check("unfinalized", kinds(payload(merged=[pr(8, state="MERGED", mergedAt=ago(FINAL_MIN + 5), labels={"nodes": []})])),
          [("train-unfinalized", 8)])
    check("a CLOSED (ejected) train needs no finalize",
          kinds(payload(merged=[pr(8, state="CLOSED", closedAt=ago(200), labels={"nodes": []})])), [])
    check("finalize still in flight", kinds(payload(merged=[pr(8, state="MERGED", mergedAt=ago(5), labels={"nodes": []})])), [])
    check("stray rider", kinds(payload(riding=[pr(1), pr(2)])), [("train-stray-rider", 1), ("train-stray-rider", 2)])
    check("a train just closed: riders are being released",
          kinds(payload(riding=[pr(1)], merged=[pr(8, state="CLOSED", closedAt=ago(3), labels={"nodes": []})])), [])
    check("landed with no record", kinds(payload(landed=[pr(2, closedAt=ago(10), headRefName="f", comments={"nodes": []})])),
          [("train-unlanded", 2)])
    check("landed sha not on main", kinds(payload(landed=[pr(2, closedAt=ago(10), headRefName="f", **mark())]),
                                          on=lambda s, b: False), [("train-unlanded", 2)])
    check("landed unknowable is a finding", kinds(payload(landed=[pr(2, closedAt=ago(10), headRefName="f", **mark())]),
                                                  on=lambda s, b: None), [("train-unlanded", 2)])
    check("old landings are not re-checked", kinds(payload(landed=[pr(2, closedAt=ago(LOOKBACK_H * 60 + 1), headRefName="f",
                                                                      comments={"nodes": []})])), [])
    check("a finalized train is not a constituent",
          kinds(payload(landed=[pr(9, closedAt=ago(10), headRefName="train/1", comments={"nodes": []})])), [])
    seen: list[str] = []
    classify("o/r", payload(landed=[pr(2, closedAt=ago(10), headRefName="f", **mark())]), now,
             lambda s, b: seen.append(f"{s}:{b}") or True)
    check("the RECORDED sha is checked against the default branch", seen, [f"{S}:main"])
    check("newest mark wins", landing_mark(["<!-- merge-train:landed train=1 head=aaaaaaa sha=bbbbbbb -->",
                                            "<!-- merge-train:landed train=2 head=ccccccc sha=ddddddd -->"]),
          (2, "ccccccc", "ddddddd"))
    check("no mark", landing_mark(["landed as abc via train #2"]), None)
    calls: list[list[str]] = []
    check("ahead = on main", on_default(lambda a: calls.append(a) or (0, "ahead\n", ""), "o/r", S, "main"), True)
    check("compare argv", calls[-1][1], f"repos/o/r/compare/{S}...main")
    check("diverged = not on main", on_default(lambda a: (0, "diverged", ""), "o/r", S, "main"), False)
    check("gh error = unknown", on_default(lambda a: (1, "", "404"), "o/r", S, "main"), None)
    return fails


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--selftest"]:
        bad = selftest()
        print("\n".join(bad) or "merge_train.watch selftest: OK")
        sys.exit(1 if bad else 0)
    print("usage: python -m ci_kit.merge_train.watch --selftest", file=sys.stderr)
    sys.exit(2)
