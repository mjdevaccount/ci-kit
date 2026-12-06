#!/usr/bin/env python3
"""queue_orphans -- cancel CI runs whose Mergify merge-queue draft branch is already gone.

WHY, 2026-12-04. A starved-pool alert paged: the oldest queued job on a self-hosted pool had
waited 53 min while that pool's runner took a job every few minutes. That job belonged to run 47273146934 on
`mergify/merge-queue/447c44c689` -- a batch draft Mergify had already finished with and DELETED
(the ref answered 404). Its result could gate nothing, yet it sat in the queue counting as demand:
the pool supervisor read it as a starved pool, and a runner GitHub handed to that pool took a
NEWER job instead (GitHub, not the pick, chooses which queued job a runner gets). A second repo
held another (47278965834) at the same moment. GitHub only drops a queued job after 24 h.

THE RULE. In a MERGE_QUEUE=mergify repo, a QUEUED run whose head branch is
`mergify/merge-queue/*` and whose ref no longer exists is cancelled. Nothing else is touched: a
live draft's run is the queue's own work, and a run on any other branch is not this module's.
An unreadable ref is never "gone" (a read that blinked must not cancel a live batch's CI).

The caller (a PR reconciler) runs `sweep` once per Mergify repo per pass and logs every cancel
row; a refused cancel is a finding.

  python -m ci_kit.ghplane.queue_orphans --selftest
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable

PREFIX = "mergify/merge-queue/"
#: GitHub's page size for the queued-run list; more than this queued at once is named, never silent
PAGE = 100

Call = Callable[[list[str]], tuple]


def _gone(err: str) -> bool:
    return "404" in err or "Not Found" in err


def sweep(slug: str, read: Call, write: Call, act: bool) -> tuple[list[dict], list[dict], str | None]:
    """(cancelled-or-would rows, findings, why-unread). `read` is a retried gh read, `write` a gh call."""
    rc, out, err = read(["api", f"repos/{slug}/actions/runs?status=queued&per_page={PAGE}"])
    if rc != 0:
        return [], [], f"queued runs unreadable: {' '.join(str(err).split())[:160]}"
    try:
        body = json.loads(out or "{}")
    except ValueError as exc:
        return [], [], f"queued runs unparseable: {exc}"
    runs = body.get("workflow_runs") or []
    findings: list[dict] = []
    if (body.get("total_count") or 0) > len(runs):
        findings.append({"repo": slug, "kind": "queue-orphans-truncated", "age_h": 0,
                         "detail": f"{body['total_count']} queued runs, {len(runs)} read: the rest were not checked"})
    rows: list[dict] = []
    refs: dict[str, bool | None] = {}
    for run in runs:
        br = run.get("head_branch") or ""
        if not br.startswith(PREFIX):
            continue
        if br not in refs:
            rrc, _, rerr = read(["api", f"repos/{slug}/git/ref/heads/{br}"])
            refs[br] = False if rrc == 0 else (True if _gone(str(rerr)) else None)
        if refs[br] is not True:  # live, or unreadable: never cancelled
            continue
        row = {"repo": slug, "run": run.get("id"), "branch": br, "created": run.get("created_at", ""),
               "url": run.get("html_url", "")}
        if act:
            crc, _, cerr = write(["run", "cancel", str(run.get("id")), "-R", slug])
            row["result"] = "cancelled" if crc == 0 else "failed"
            if crc != 0:
                findings.append({**row, "kind": "queue-orphan-uncancelled", "age_h": 0,
                                 "detail": " ".join(str(cerr).split())[:200]})
        else:
            row["result"] = "would-cancel"
        rows.append(row)
    return rows, findings, None


def selftest() -> int:
    fails: list[str] = []

    def fake(runs: list[dict], refs: dict[str, tuple], total: int | None = None, cancel_rc: int = 0):
        calls: list[list[str]] = []

        def read(argv: list[str]) -> tuple:
            calls.append(argv)
            if "actions/runs" in argv[1]:
                return 0, json.dumps({"total_count": total if total is not None else len(runs),
                                      "workflow_runs": runs}), ""
            br = argv[1].split("/git/ref/heads/", 1)[1]
            return refs[br]

        def write(argv: list[str]) -> tuple:
            calls.append(argv)
            return cancel_rc, "", "" if cancel_rc == 0 else "HTTP 409: Cannot cancel"
        return read, write, calls

    gone = (1, "", "gh: Not Found (HTTP 404)")
    live = (0, '{"ref": "x"}', "")
    blink = (1, "", "gh: HTTP 502")
    runs = [{"id": 1, "head_branch": PREFIX + "aaa"}, {"id": 2, "head_branch": PREFIX + "aaa"},
            {"id": 3, "head_branch": PREFIX + "bbb"}, {"id": 4, "head_branch": PREFIX + "ccc"},
            {"id": 5, "head_branch": "renovate/x"}]
    refs = {PREFIX + "aaa": gone, PREFIX + "bbb": live, PREFIX + "ccc": blink}
    r, w, calls = fake(runs, refs)
    rows, finds, why = sweep("o/r", r, w, act=True)
    if why or [x["run"] for x in rows] != [1, 2] or any(x["result"] != "cancelled" for x in rows):
        fails.append(f"only runs on a GONE draft are cancelled (live, unreadable, non-queue kept): {rows} {why}")
    if sum(1 for c in calls if "/git/ref/heads/" in c[1]) != 3:
        fails.append("each draft ref is read once, however many runs share it")
    if [c for c in calls if c[0] == "run" and c[2] in ("3", "4", "5")]:
        fails.append("a live / unreadable / non-queue run was cancelled")
    r, w, calls = fake(runs, refs)
    rows, finds, why = sweep("o/r", r, w, act=False)
    if [c for c in calls if c[0] == "run"] or [x["result"] for x in rows] != ["would-cancel"] * 2:
        fails.append("without act nothing is cancelled and the rows say would-cancel")
    r, w, _ = fake(runs[:1], refs, cancel_rc=1)
    rows, finds, _ = sweep("o/r", r, w, act=True)
    if rows[0]["result"] != "failed" or [f["kind"] for f in finds] != ["queue-orphan-uncancelled"]:
        fails.append(f"a refused cancel is a finding: {finds}")
    r, w, _ = fake(runs[:1], refs, total=250)
    _, finds, _ = sweep("o/r", r, w, act=False)
    if "queue-orphans-truncated" not in [f["kind"] for f in finds]:
        fails.append("more queued runs than one page is named, never silent")

    def dead(argv: list[str]) -> tuple:
        return 1, "", "gh: HTTP 502"
    rows, finds, why = sweep("o/r", dead, dead, act=True)
    if rows or not why:
        fails.append("an unreadable run list is a why, never an empty clean sweep")
    for f in fails:
        print(f"FAIL {f}")
    print(f"queue_orphans selftest: {'FAIL' if fails else 'OK'} ({len(fails)} failure(s))")
    return 1 if fails else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    print(__doc__)
    sys.exit(2)
