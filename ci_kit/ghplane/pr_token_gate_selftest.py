"""pr_token_gate's cases, over pr_token_records' fake estate (`_World`: trees, refs, runs, jobs,
annotations, logs). Run by `pr_token_gate.selftest()` (and `python -m ci_kit.ghplane.pr_token_gate --selftest`).
Each case names the review finding it holds (515 R4-x / R5-x)."""
from __future__ import annotations

import datetime as dt
import inspect
import json
import pathlib
import re
import sys
import tempfile

from ci_kit.ghplane import pr_token_gate as G
from ci_kit.ghplane import pr_token_records as R
from ci_kit.ghplane import pr_token_records_selftest as RS

_TD = RS._TD
_LATE = dt.datetime(2026, 11, 18, 12, 0, tzinfo=dt.UTC)
_WEEKS = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.UTC)  # weeks past the contract start: no clip
UPD, CLAIM, TRAIN = RS._UPD, RS._CLAIM, RS._TRAIN  # GitHub's run-job names = the gate's labels


def _g(w, *args: str, registry=(_TD,), now=RS._NOW, clock=None, slug: str = "mjdevaccount/app", out=None) -> tuple[int, str]:
    lines: list[str] = []
    kw = {"clock": clock} if clock else {}
    rc = G.gate_main(["--gate", slug, *args], run=w, registry=(lambda: list(registry)) if registry is not None else (lambda: None),
                     now=now, out=out or lines.append, **kw)
    return rc, "\n".join(lines)


def cases() -> list[str]:
    f: list[str] = []
    for fn in (_args, _ready, _window, _never_reached, _executions, _round6, _round7, _limits, _model, _scenarios,
               _blind, _static, _untouched, _crash, _other_owner):
        f += [f"[{fn.__name__}] {x}" for x in fn()]
    return f


def _w(app: str = "minted", claim: bool = True) -> RS._World:
    return RS._world(app, claim=claim)


def _died(rid: int) -> str:
    """What ONLY a standing never-reached finding prints: its run URL and the finding (R7-F4: GATE_RULE,
    printed on every run, holds "never reached its token step", so that substring proves nothing)."""
    return f"https://x/runs/{rid}: the job started and never reached its token step"


def _other_owner() -> list[str]:
    """A gated repo under ANOTHER owner than ci-kit's, reaching ci-kit through its OWN `./` wrapper: the
    gate follows the gated repo's owner and ci-kit's, so the token jobs are found -- never 'nothing to
    prove' because the wrapper's owner was not the one hard-coded."""
    wrap = ("on: {workflow_call: {}}\njobs:\n  u: {uses: mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1, "
            "secrets: inherit}\n")
    w = RS._World(td_tree={"pr-autoupdate.yml": "on: {pull_request: {}}\njobs:\n  update: {uses: "
                                                "./.github/workflows/wrap.yml, secrets: inherit}\n", "wrap.yml": wrap})
    rc, out = _g(w, slug="acme/app", registry=("acme/app",))
    if "nothing to prove" in out or "a pr-token step" in out:  # rc 2 here = no runs in the fake: past discovery
        return [f"a consumer under another owner, through its own wrapper, was not followed: rc {rc} {out[:300]}"]
    return []


def _args() -> list[str]:
    """R4-2 / R5-D1 / R5-D10: every malformed argument is exit 2 and reads NOTHING -- the repo is
    checked against the registry before any call; --window-h only widens."""
    f: list[str] = []
    for bad in ([], ["--gate"], ["--gate", "mjdevaccount/app", "--for"], ["--gate", "mjdevaccount/app", "--for", "bogus"],
                ["--gate", "mjdevaccount/app", "--mode", "app"], ["--gate", "mjdevaccount/app", "app"],
                ["--gate", "mjdevaccount/app", "--for=ap"],
                ["--gate", "mjdevaccount/app", "--allow"], ["--gate", "mjdevaccount/app", "--fo", "app"], ["--gate", "bad repo!"],
                ["--gate", "../x"], ["--gate", "mjdevaccount/.."], ["--gate", "mjdevaccount/not-in-registry"],
                ["--gate", "app"],  # a bare name: the gate never guesses an owner
                ["--gate", "mjdevaccount/app", "--window-h", "0"], ["--gate", "mjdevaccount/app", "--window-h", "1"],
                ["--gate", "mjdevaccount/app", "--window-h", "23"], ["--gate", "mjdevaccount/app", "--window-h", "1441"],
                ["--gate", "mjdevaccount/app", "--window-h", "x"], ["--gate", "a", "--gate", "b", "x"]):
        w = _w()
        out: list[str] = []
        rc = G.gate_main(bad, run=w, registry=lambda: [_TD], now=RS._NOW, out=out.append)
        if rc != 2 or w.calls or not out or not out[0].startswith("COULD NOT LOOK: bad arguments"):
            f.append(f"bad arguments {bad} did not exit 2 before reading: rc {rc} {len(w.calls)} calls {out[:1]}")
    # R5-D2: app-required is not implemented -- one line, exit 2, nothing read
    for argv in (["--for", "app-required"], ["--for=app-required"], ["--for", "app-required", "--allow-unexercised"]):
        w = RS._world("minted", source="app", claim=True)
        out = []
        rc = G.gate_main(["--gate", "mjdevaccount/app", *argv], run=w, registry=lambda: [_TD], now=RS._NOW, out=out.append)
        if rc != 2 or w.calls or out != [G.NOT_IMPLEMENTED]:
            f.append(f"{argv} was not the one not-implemented line, exit 2, nothing read: rc {rc} {out}")
    # reviewer R5 repro: --window-h 1 narrowed past a 4h-old app=failed and said READY -> now a usage error
    w = _w()
    w.add("pr-autoupdate.yml", 9, "2026-11-16T07:30:00Z", [RS._job(90, UPD)])
    w.ann[90] = RS._rec("failed")
    rc, out = _g(w, "--window-h", "1")
    if rc != 2 or "bad arguments" not in out or w.calls:
        f.append(f"--window-h 1 over a 4h-old app=failed was not a usage error before reading: rc {rc} {out[:200]}")
    # a value under ONE workflow's default (merge-train: 48h) is a usage error too, never clamped
    rc, out = _g(_w(), "--window-h", "24")
    if rc != 2 or "below merge-train.yml's default 48h" not in out:
        f.append(f"--window-h under a workflow's default was not a usage error: rc {rc} {out[:200]}")
    rc, out = _g(_w(), "--window-h", "72")
    if rc != 0 or "[72h (clipped" not in out:
        f.append(f"--window-h 72 (wider than every default) did not widen: rc {rc} {out[:300]}")
    return f


def _ready() -> list[str]:
    """What READY claims over every run in the window; what the waiver can and cannot do."""
    f: list[str] = []
    rc, out = _g(RS._world())
    if rc != 1 or "do not fit mode=app" not in out or "App canary has not minted" not in out:
        f.append(f"a pat-only repo whose canary never minted was not NOT READY: rc {rc} {out[:300]}")
    rc, out = _g(_w())
    head = out.splitlines()[0]
    if rc != 0 or not head.startswith("READY for mode=app (PAT fallback stays) app: window "
                                      "2026-11-15T18:56:44Z..2026-11-16T11:30:00Z, 2 run(s) walked (+0 skipped, counted)") \
            or f"{UPD} x1" not in head or f"{TRAIN} x1" not in head or f"{CLAIM} x1" not in head \
            or "permission set NOT proven" not in head or "clipped to the contract start" not in head or G.LIMITS not in head:
        f.append(f"a fully exercised repo was refused, or READY did not state window/runs/counts/limits: rc {rc} {head}")
    rc, out = _g(_w(claim=False))
    if rc != 1 or f"unexercised (did not run in the window): pr-autoupdate.yml:{CLAIM}" not in out:
        f.append(f"a token job that never ran in the window passed: rc {rc} {out[:300]}")
    rc, out = _g(_w(claim=False), "--allow-unexercised")
    if rc != 0 or f"waived: no run in window: pr-autoupdate.yml:{CLAIM}" not in out.splitlines()[0]:
        f.append(f"--allow-unexercised did not answer READY naming the waived job: rc {rc} {out[:300]}")
    w = _w(claim=False)  # nothing ran at all: the waiver never makes READY out of nothing
    w.jobs[1] = []
    w.runs["merge-train.yml"] = [r for r in w.runs["merge-train.yml"] if r["id"] != 200]
    if _g(w, "--allow-unexercised")[0] != 1:
        f.append("--allow-unexercised said READY with no token job run at all")
    w = _w()  # a job that RAN (and never reached its step) is never waived
    w.jobs[1][1] = RS._job(11, CLAIM, ran="setup-failed", concl="failure")
    rc, out = _g(w, "--allow-unexercised")
    if rc != 1 or _died(1) not in out:
        f.append(f"--allow-unexercised waived a job that ran: rc {rc} {out[:300]}")
    if _g(_w("failed"))[0] != 1:
        f.append("an app=failed canary was not NOT READY")
    return f


def _window() -> list[str]:
    """R5-D5: the DEFAULT window, weeks past the contract start (no clip): pr-autoupdate (event-only)
    24h, merge-train (hourly cron) 48h -- labelled, and a bad record 1h inside each blocks."""
    f: list[str] = []

    def world(upd: str = "minted", train: str = "minted") -> RS._World:
        w = RS._World()
        w.add("pr-autoupdate.yml", 1, "2026-12-09T12:30:00Z", [RS._job(10, UPD), RS._job(11, CLAIM)])  # until - 23h
        w.ann[10], w.ann[11] = RS._rec(upd), RS._rec("minted", job="claim")
        w.add("merge-train.yml", 2, "2026-12-08T12:30:00Z", [RS._job(20, TRAIN)])  # until - 47h
        w.ann[20] = RS._rec(train, job="train")
        w.add("pr-autoupdate.yml", 3, "2026-12-09T10:00:00Z", [RS._job(30, UPD)])  # until - 25.5h: outside 24h
        w.ann[30] = RS._rec("failed")
        return w
    rc, out = _g(world(), now=_WEEKS)
    head = out.splitlines()[0]
    if rc != 0 or "pr-autoupdate.yml [24h]:" not in head or "merge-train.yml [48h]:" not in head or "clipped" in head \
            or "window 2026-12-08T11:30:00Z..2026-12-10T11:30:00Z" not in head:
        f.append(f"the default windows were not 24h / 48h, labelled, unclipped: rc {rc} {head[:400]}")
    for what, w in (("pr-autoupdate app=failed at default-minus-1h", world(upd="failed")),
                    ("merge-train app=failed at default-minus-1h", world(train="failed"))):
        rc, out = _g(w, now=_WEEKS)
        if rc != 1 or "app=failed" not in out:
            f.append(f"{what} did not block in the default window: rc {rc} {out[:300]}")
    return f


def _never_reached() -> list[str]:
    """R5-D4: a job that never REACHED its token step is cleared only by a NEWER fitting record of the
    same job, and the answer names it; a token step that ran without a record, a cancel DURING the
    step, app=failed -- none is cleared by anything newer."""
    f: list[str] = []

    def world(job: dict, at: str, ann: list | None = None) -> RS._World:
        w = _w()  # run 1 at 10:00: every job minted
        w.add("pr-autoupdate.yml", 3, at, [job])
        if ann is not None:
            w.ann[job["id"]] = ann
        return w
    died = RS._job(30, UPD, ran="setup-failed", concl="failure")
    before = {"id": 30, "name": UPD, "conclusion": "cancelled",
              "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": RS.TOKEN_STEP, "conclusion": "skipped"}]}
    during = {"id": 30, "name": UPD, "conclusion": "cancelled",
              "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": RS.TOKEN_STEP, "conclusion": "cancelled"}]}
    rc, out = _g(world(died, "2026-11-16T09:00:00Z"))
    if rc != 0 or "run 3 never reached the token step, cleared by newer run 1" not in out.splitlines()[0]:
        f.append(f"a died job with a NEWER minted record was not cleared and named: rc {rc} {out[:300]}")
    rc, out = _g(world(before, "2026-11-16T09:00:00Z"))
    if rc != 0 or "cleared by newer run 1" not in out:
        f.append(f"a job cancelled BEFORE its token step, with a newer minted record, was not cleared: rc {rc} {out[:300]}")
    for what, job, at, ann, want in (
            ("a died job NEWER than every good record", died, "2026-11-16T10:30:00Z", None, _died(3)),
            ("a cancel DURING the token step", during, "2026-11-16T09:00:00Z", None, "CANCELLED"),
            ("a token step that ran with no record", RS._job(30, UPD), "2026-11-16T09:00:00Z", [], "NO pr-token record"),
            ("an older app=failed", RS._job(30, UPD), "2026-11-16T09:00:00Z", RS._rec("failed"), "app=failed")):
        w = world(job, at, ann)
        if not ann and ann is not None:
            w.logs[30] = "nothing here"
        rc, out = _g(w)
        if rc != 1 or want not in out:
            f.append(f"{what} was cleared or not named: rc {rc} {out[:300]}")
    w = world(died, "2026-11-16T09:00:00Z")  # the newer record must FIT the mode to clear
    w.ann[10] = RS._rec("absent")
    rc, out = _g(w)
    if rc != 1 or _died(3) not in out or "cleared by" in out:
        f.append(f"a never-reached job was cleared by a newer record that does not fit: rc {rc} {out[:300]}")
    return f


def _t(job: dict, start: str | None, end: str | None = "same") -> dict:
    """A job with its OWN times (the API's started_at / completed_at), not its run's creation."""
    return {**job, "started_at": start, "completed_at": start if end == "same" else end}


def _executions() -> list[str]:
    """R6-1/2/3: ONE class -- a token job EXECUTION that did not produce a good record. It is cleared only
    by a good record of the SAME job whose job STARTED after it ended; ordered by job times, never by
    the run's creation or the attempt number; stopped while its token step ran = never cleared."""
    f: list[str] = []
    died = RS._job(30, UPD, ran="setup-failed", concl="failure")
    null_step = {"id": 32, "name": UPD, "conclusion": "failure",
                 "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": RS.TOKEN_STEP, "conclusion": None}]}
    no_steps = {"id": 33, "name": UPD, "conclusion": "failure", "steps": []}
    for what, at, jobs, attempt, want_rc, want in (
            # repro A: run 3 created 09:00, attempt 1 died 09:01; run 1 minted 10:00; run 3 RE-RUN 11:15 died again
            ("R6-1 repro A: a re-run attempt that died AFTER the newest good record", "2026-11-16T09:00:00Z",
             [_t({**died, "run_attempt": 1}, "2026-11-16T09:01:00Z"),
              _t({**died, "id": 31, "run_attempt": 2}, "2026-11-16T11:15:00Z")], 2, 1, _died(3)),
            # repro B: a run created 09:00 whose job queued and started 11:15, then died
            ("R6-1 repro B: a job that STARTED after the good record, in a run created before it", "2026-11-16T09:00:00Z",
             [_t(died, "2026-11-16T11:15:00Z")], 1, 1, _died(3)),
            ("R6-1: a died job that ENDED after the good record STARTED (overlap) is not cleared", "2026-11-16T09:00:00Z",
             [_t(died, "2026-11-16T09:50:00Z", "2026-11-16T10:05:00Z")], 1, 1, _died(3)),
            ("R6-1: a good record that STARTED the same second the died job ENDED is not after it", "2026-11-16T09:00:00Z",
             [_t(died, "2026-11-16T09:59:00Z", "2026-11-16T10:00:00Z")], 1, 1, _died(3)),
            ("R6-1: a died job whose end is unreadable falls back to its start (cleared)", "2026-11-16T09:00:00Z",
             [_t(died, "2026-11-16T09:05:00Z", None)], 1, 0, "cleared by newer run 1"),
            ("R6-1: a died job with NO readable time is could-not-look", "2026-11-16T09:00:00Z",
             [_t(died, None, None)], 1, 2, "no readable started_at / completed_at"),
            ("R6-2: a token job concluded failure with steps: [] NEWER than every good record", "2026-11-16T10:30:00Z",
             [_t(no_steps, "2026-11-16T10:31:00Z")], 1, 1, "concluded failure with no step listed"),
            ("R6-2: ... and OLDER than a good record is cleared and named", "2026-11-16T09:00:00Z",
             [_t(no_steps, "2026-11-16T09:01:00Z")], 1, 0, "cleared by newer run 1"),
            ("R6-3: the runner died DURING the token step (conclusion null), older than a good record", "2026-11-16T09:00:00Z",
             [_t(null_step, "2026-11-16T09:01:00Z")], 1, 1, "while its token step was running")):
        w = _w()
        w.add("pr-autoupdate.yml", 3, at, jobs, concl="failure", attempt=attempt)
        rc, out = _g(w)
        if rc != want_rc or want not in out:
            f.append(f"{what}: rc {rc}, want {want_rc} naming {want!r}: {out[:300]}")
    # the only good record that could clear has no readable start: it cannot be ordered -> could not look
    w = _w()
    w.jobs[1][0] = _t(w.jobs[1][0], None, None)
    w.add("pr-autoupdate.yml", 3, "2026-11-16T09:00:00Z", [_t(died, "2026-11-16T09:01:00Z")], concl="failure")
    rc, out = _g(w)
    if rc != 2 or "has no readable started_at" not in out:
        f.append(f"R6-1: a good record with no readable start was used (or skipped) to judge: rc {rc} {out[:300]}")
    # R6-2 with the waiver: the token job RAN (steps: []) -- never "waived: no run in window"
    w = _w(claim=False)
    w.add("pr-autoupdate.yml", 3, "2026-11-16T10:30:00Z", [_t({**no_steps, "name": CLAIM}, "2026-11-16T10:31:00Z")],
          concl="failure")
    rc, out = _g(w, "--allow-unexercised")
    if rc != 1 or "waived" in out:
        f.append(f"R6-2: a claim job that ran with steps: [] was waived as 'no run in window': rc {rc} {out[:300]}")
    # a green job with no steps listed: whether its token step ran cannot be told -> could not look
    w = _w()
    w.jobs[1][0] = {"id": 10, "name": UPD, "conclusion": "success", "steps": []}
    rc, out = _g(w)
    if rc != 2 or "no step listed" not in out:
        f.append(f"a green token job with no steps listed was accounted: rc {rc} {out[:300]}")
    return f


def _round6() -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """R6-4..8 and the reviewer's three surviving mutants (:333, :395; :282 is R6-1 above)."""
    f: list[str] = []
    # R6-4: an expression-named job is NOT a wildcard: an unknown job is exit 2, naming it
    w = _w()
    w.trees["app"]["pr-autoupdate.yml"] = RS._TD_AUTOUPDATE + (
        "  lint: {name: '${{ matrix.n }}', runs-on: x, strategy: {matrix: {n: [a]}}, steps: [{run: echo}]}" + chr(10))
    w.jobs[1].append(RS._job(14, "update / heal / claim"))
    w.ann[14] = RS._rec("failed", job="claim")
    rc, out = _g(w)
    if rc != 2 or "'update / heal / claim' is not a job" not in out or "'lint'" not in out or "expression" not in out:
        f.append(f"R6-4: an expression-named job accounted for an unknown job: rc {rc} {out[:300]}")
    # R6-5: past the 1000 ceiling GitHub answers 200, total_count 0, no runs -- the short-listing guard fires
    w = _w()
    w.search_max = 5
    for i in range(12):
        w.add("pr-autoupdate.yml", 60 + i, f"2026-11-16T0{i % 9}:{i:02d}:00Z", [RS._job(600 + i, UPD)])
        w.ann[600 + i] = RS._rec("minted")
    rc, out = _g(w)
    if rc != 2 or "listed 5 of 13" not in out:
        f.append(f"R6-5: a listing cut at the ceiling (200, total_count 0) was not could-not-look: rc {rc} {out[:300]}")
    # R6-6: a filtered total_count caps (2500 live): the window is SPLIT until every part counts under it
    old = G.SEARCH_MAX, G.COUNT_CAP
    try:
        G.SEARCH_MAX, G.COUNT_CAP = 5, 6
        w = _w()
        w.search_max, w.count_cap = 5, 6
        for i in range(12):
            w.add("pr-autoupdate.yml", 60 + i, f"2026-11-16T0{i % 9}:{i:02d}:00Z", [RS._job(600 + i, UPD)])
            w.ann[600 + i] = RS._rec("minted")
        rc, out = _g(w)
        if rc != 0 or "14 run(s) walked (+0 skipped" not in out:
            f.append(f"R6-6: a window over the count cap was not split and walked whole: rc {rc} {out[:300]}")
        w = _w()  # more runs in ONE second than the API will count: a TRUE reason, exit 2
        w.search_max, w.count_cap = 5, 6
        for i in range(7):
            w.add("pr-autoupdate.yml", 60 + i, "2026-11-16T08:00:00Z", [RS._job(600 + i, UPD)])
        rc, out = _g(w)
        if rc != 2 or "more runs than the API will count" not in out or "moved" in out:
            f.append(f"R6-6: runs over the count cap in one second did not say so: rc {rc} {out[:300]}")
    finally:
        G.SEARCH_MAX, G.COUNT_CAP = old
    # R6-7: a moving ref is read as it is NOW -- a named limitation on every READY
    rc, out = _g(_w())
    if rc != 0 or "read as that ref is NOW" not in out.splitlines()[0]:
        f.append(f"R6-7: READY did not name the moving-ref limitation: rc {rc} {out[:300]}")
    # R6-8: matrix legs -- leg (b) is never cleared by leg (a)
    for leg, want in (("b", 1), ("a", 0)):
        w = _w()
        w.trees["app"]["pr-autoupdate.yml"] = RS._TD_AUTOUPDATE.replace(
            ", secrets: inherit", ", strategy: {matrix: {x: [a, b]}}, secrets: inherit")
        w.jobs[1] = [RS._job(10, "update (a) / update armed PRs"), RS._job(11, "update (a) / heal / claim (tier 3)")]
        w.add("pr-autoupdate.yml", 3, "2026-11-16T09:00:00Z",
              [RS._job(30, f"update ({leg}) / update armed PRs", ran="setup-failed", concl="failure")], concl="failure")
        rc, out = _g(w)
        if rc != want:
            f.append(f"R6-8: matrix leg ({leg}) died before leg (a) minted: rc {rc}, want {want}: {out[:300]}")
    # Truncated matrix names (GitHub cuts " (values" at length, ")" included): a leg that died is NEVER
    # cleared by a minted record under the same shown name -- the name no longer says which leg it is.
    cut = "update (3241, f612, red, true, lint + doc checks, unit tests, 4..."
    w = _w()
    w.trees["app"]["pr-autoupdate.yml"] = RS._TD_AUTOUPDATE.replace(
        ", secrets: inherit", ", strategy: {matrix: {x: [a, b]}}, secrets: inherit")
    w.jobs[1] = [RS._job(10, f"{cut} / update armed PRs"), RS._job(11, f"{cut} / heal / claim (tier 3)")]
    w.add("pr-autoupdate.yml", 3, "2026-11-16T07:00:00Z",
          [RS._job(30, f"{cut} / update armed PRs", ran="setup-failed", concl="failure")], concl="failure")
    rc, out = _g(w)
    if rc != 1 or "TRUNCATED by GitHub" not in out:
        f.append(f"a truncated matrix leg that died was cleared by another leg's record: rc {rc}, want 1: {out[:300]}")
    # F3: truncation is the DECLARED matrix's, never a name's look -- a job literally named "... waiting..."
    # under a matrix caller is whole; and a matrix suffix never crosses " / " (F1/F2)
    m, wh = re.compile("update" + G._MATRIX, re.S), re.compile("update" + G._WHOLE, re.S)
    if not m.fullmatch(cut) or wh.fullmatch(cut) or not wh.fullmatch("update (a)") \
            or m.fullmatch("update (a) / heal / claim (old)") or m.fullmatch("update (a, b... / plan") \
            or not re.compile("update" + G._WHOLE + r" / waiting\.\.\.").fullmatch("update (prod) / waiting..."):
        f.append("the matrix suffix patterns misread a name")
    # mutant :333 -- completed counted UNDER what was listed (not capped): could not look, never rc 1
    w = _w()
    for i in range(3):
        w.add("pr-autoupdate.yml", 60 + i, f"2026-11-16T0{i}:00:00Z", [RS._job(600 + i, UPD)])
        w.ann[600 + i] = RS._rec("minted")
    w.fail = lambda cmd: ((0, '{"total_count": 2, "workflow_runs": []}')
                          if "pr-autoupdate.yml/runs?status=completed&" in cmd[2] else None)
    rc, out = _g(w)
    if rc != 2 or "counts moved during the walk" not in out:
        f.append(f"mutant :333: completed under listed was not could-not-look naming it: rc {rc} {out[:300]}")
    # mutant :395 -- no token workflow is an EXPLICIT exit 2, not a crash further down
    gone = RS._World(kit_tree={k: v.replace("actions/pr-token", "actions/push-token") for k, v in (
        ("pr-autoupdate.yml", RS._KIT_AUTOUPDATE), ("pr-heal.yml", RS._KIT_HEAL), ("merge-train.yml", RS._KIT_TRAIN))})
    rc, out = _g(gone)
    if rc != 2 or "nothing to prove" not in out or "CRASHED" in out:
        f.append(f"mutant :395: no token workflow was not the explicit could-not-look: rc {rc} {out[:300]}")
    return f


def _round7() -> list[str]:
    """Review round 7, F1/F2/F3/F5/F6 (F4 is the `_died` wants above)."""
    f: list[str] = []
    died = RS._job(30, UPD, ran="setup-failed", concl="failure")
    # F1: completed_at BEFORE started_at (seen live) -- the reference is the LATEST readable of the two;
    # run 1's good job started 10:00:00, after this end but not after this start: never cleared
    w = _w()
    w.add("pr-autoupdate.yml", 3, "2026-11-16T09:00:00Z", [_t(died, "2026-11-16T10:00:01Z", "2026-11-16T09:59:59Z")],
          concl="cancelled")
    rc, out = _g(w)
    if rc != 1 or _died(3) not in out or "cleared by" in out:
        f.append(f"F1: a job that ended before it started was cleared by a record that started before it: rc {rc} {out[:300]}")
    # F2: two token steps, one ran with a good record, one CANCELLED -> during, whatever the other did
    w = _w()
    w.add("pr-autoupdate.yml", 3, "2026-11-16T09:00:00Z", [{"id": 30, "name": UPD, "conclusion": "cancelled", "steps": [
        {"name": "Set up job", "conclusion": "success"}, {"name": RS.TOKEN_STEP, "conclusion": "success"},
        {"name": RS.TOKEN_STEP, "conclusion": "cancelled"}]}], concl="cancelled")
    w.ann[30] = RS._rec("minted")
    rc, out = _g(w)
    if rc != 1 or "https://x/runs/3: token job CANCELLED during its token step" not in out:
        f.append(f"F2: a stopped token step beside one that ran was not a during finding: rc {rc} {out[:300]}")
    # F3: a token job with NO conclusion in a completed run is could-not-look, naming the job
    w = _w()
    w.add("pr-autoupdate.yml", 3, "2026-11-16T09:00:00Z",
          [_t({"id": 30, "name": UPD, "conclusion": None, "steps": []}, "2026-11-16T09:01:00Z")], concl="cancelled")
    rc, out = _g(w)
    if rc != 2 or f"job '{UPD}' https://x/runs/3: the job has no conclusion" not in out:
        f.append(f"F3: a null-conclusion job in a completed run was judged: rc {rc} {out[:300]}")
    # F6: a date-only time is not a time: unreadable, and a job with no readable time is could-not-look
    for x in ("2026-11-16", "2026-11-16T10", "2026-11-16T10:00", "x", None, ""):
        if G._utc(x) is not None:
            f.append(f"F6: _utc read {x!r} as a time")
    if G._utc("2026-11-16T10:00:00Z") != dt.datetime(2026, 11, 16, 10, tzinfo=dt.UTC):
        f.append("F6: _utc refused a full date-time")
    w = _w()
    w.add("pr-autoupdate.yml", 3, "2026-11-16T09:00:00Z", [_t(died, "2026-11-16", "2026-11-16")], concl="failure")
    rc, out = _g(w)
    if rc != 2 or "no readable started_at / completed_at" not in out:
        f.append(f"F6: a date-only job time was read as midnight: rc {rc} {out[:300]}")
    # F5: the split at EXACTLY the cap -- both counts answer the cap (the unfiltered capped too), so only
    # `>=` splits; unsplit, the window lists more runs than it counted (`>` mutant -> exit 2)
    old = G.SEARCH_MAX, G.COUNT_CAP
    try:
        G.SEARCH_MAX, G.COUNT_CAP = 5, 6
        w = _w()
        w.search_max, w.count_cap, w.cap_unfiltered = 5, 6, True
        for i in range(12):
            w.add("pr-autoupdate.yml", 60 + i, f"2026-11-16T0{i % 9}:{i:02d}:00Z", [RS._job(600 + i, UPD)])
            w.ann[600 + i] = RS._rec("minted")
        rc, out = _g(w)
        if rc != 0 or "14 run(s) walked (+0 skipped" not in out:
            f.append(f"F5: a completed count AT the cap was not split and walked whole: rc {rc} {out[:300]}")
    finally:
        G.SEARCH_MAX, G.COUNT_CAP = old
    return f


def _limits() -> list[str]:
    """R5-D9: a skipped run that was RE-RUN is read (an earlier attempt holds records); a job with two
    token steps and one record is a finding (the log is read too); a run created before the window
    and re-run inside it is a NAMED limitation on every READY line."""
    f: list[str] = []
    w = _w()
    w.add("merge-train.yml", 300, "2026-11-16T11:20:00Z", [{**RS._job(31, TRAIN), "run_attempt": 1}], concl="skipped", attempt=2)
    w.ann[31] = RS._rec("failed", job="train")
    rc, out = _g(w)
    if rc != 1 or "app=failed" not in out or "1 re-run skipped run(s) read" not in out:
        f.append(f"a skipped run's earlier attempt was not read: rc {rc} {out[:300]}")
    two = {"id": 10, "name": UPD, "conclusion": "success", "steps": [
        {"name": "Set up job", "conclusion": "success"}, {"name": RS.TOKEN_STEP, "conclusion": "success"},
        {"name": RS.TOKEN_STEP, "conclusion": "success"}]}
    w = _w()
    w.jobs[1][0] = two
    w.logs[10] = RS.REAL_LOG_NOTICE.replace("app=absent", "app=minted")
    rc, out = _g(w)
    if rc != 1 or "2 token step(s) ran, 1 record(s)" not in out:
        f.append(f"two token steps with one record passed: rc {rc} {out[:300]}")
    w = _w()
    w.jobs[1][0] = two
    w.logs[10] = "\n".join([RS.REAL_LOG_NOTICE.replace("app=absent", "app=minted")] * 2)
    if _g(w)[0] != 0:
        f.append(f"two token steps with two records in the log were refused: {_g(w)[1][:300]}")
    return f


def _model() -> list[str]:
    """R5-D3: every job of a walked run must be one the workflow can show, at the refs its callers
    PIN; a callee at its pinned ref that cannot be read is exit 2."""
    f: list[str] = []
    td = RS._TD_AUTOUPDATE
    for what, tree, jobs, want in (
            ("a matrix caller", td.replace(", secrets: inherit", ", strategy: {matrix: {x: [a]}}, secrets: inherit"),
             ["update (a) / update armed PRs", "update (a) / heal / claim (tier 3)"], 0),
            # GitHub TRUNCATES a long matrix suffix and drops its ")" (app run 45947747132, heal legs)
            ("a matrix caller whose suffix GitHub truncated",
             td.replace(", secrets: inherit", ", strategy: {matrix: {x: [a]}}, secrets: inherit"),
             ["update (3241, f612, red, true, lint + doc checks, unit tests, 4... / update armed PRs",
              "update (3241, f612, red, true, lint + doc checks, unit tests, 4... / heal / claim (tier 3)"], 0),
            ("a truncated suffix on a job with NO matrix (a rename, not a leg)", td,
             [UPD, CLAIM, "update (3241, f612, 4... / update armed PRs"], 2),
            ("a known non-token job, and a skipped call shown as the caller alone",
             td + "  lint: {runs-on: x, steps: [{run: echo}]}\n", [UPD, CLAIM, "lint", "update"], 0),
            ("a job inside a reusable outside the owner",
             td + "  ext: {uses: other/org/.github/workflows/x.yml@v1}\n", [UPD, CLAIM, "ext / build"], 2),
            ("a renamed token job carrying a record", td, [UPD, CLAIM, "update / heal / claim"], 2),
            # F1 (reviewer): a callee job renamed under a MATRIX caller must not hide behind the caller-alone
            # row (a greedy suffix swallowed " / heal / claim (old name)"): exit 2, whole or truncated
            ("a renamed callee job under a matrix caller",
             td.replace(", secrets: inherit", ", strategy: {matrix: {x: [a]}}, secrets: inherit"),
             ["update (a) / update armed PRs", "update (a) / heal / claim (tier 3)",
              "update (a) / heal / claim (old name)"], 2),
            ("a renamed callee job under a truncated matrix caller",
             td.replace(", secrets: inherit", ", strategy: {matrix: {x: [a]}}, secrets: inherit"),
             ["update (3241, f612, 4... / update armed PRs", "update (3241, f612, 4... / heal / claim (tier 3)",
              "update (3241, f612, 4... / heal / claim (old name)"], 2),
            # a job that RAN steps can never be a skipped call shown as its caller alone: exit 2
            ("a caller-alone name that ran steps",
             td.replace(", secrets: inherit", ", strategy: {matrix: {x: [a]}}, secrets: inherit"),
             ["update (a) / update armed PRs", "update (a) / heal / claim (tier 3)", "update (a)"], 2),
            # F2: two token jobs one shown name can be -> which ran cannot be told: exit 2, never one picked
            ("two token jobs under one shown name",
             td + "  dup:\n    name: update / update armed PRs\n    runs-on: x\n    steps:\n" + RS._TOK,
             [UPD, CLAIM], 2)):
        w = _w()
        w.trees["app"]["pr-autoupdate.yml"] = tree
        w.jobs[1] = []
        for i, n in enumerate(jobs):
            w.jobs[1].append(RS._job(40 + i, n) if n not in ("lint", "update") else
                             {"id": 40 + i, "name": n, "conclusion": "skipped" if n == "update" else "success",
                              "steps": [{"name": "Set up job", "conclusion": "success"}] if n == "lint" else []})
            w.ann[40 + i] = RS._rec("minted", job="claim" if "claim" in n else "update")
        rc, out = _g(w, "--allow-unexercised")
        if rc != want:
            f.append(f"{what}: rc {rc}, want {want}: {out[:300]}")
    # the callee is read at the ref the caller PINS (@v1), never ci-kit's default branch
    w = _w()
    v1 = {"pr-autoupdate.yml": RS._KIT_AUTOUPDATE, "pr-heal.yml": RS._KIT_HEAL.replace("claim (tier 3)", "claim v1"),
          "merge-train.yml": RS._KIT_TRAIN}
    w.refs[("ci-kit", "v1")] = v1
    w.jobs[1][1] = RS._job(11, "update / heal / claim v1")
    rc, out = _g(w)
    if rc != 0 or "update / heal / claim v1 x1" not in out:
        f.append(f"the callee was not read at the caller's pinned ref: rc {rc} {out[:300]}")
    w.jobs[1][1] = RS._job(11, CLAIM)  # the default branch's name, which @v1 does not run
    if _g(w)[0] != 2:
        f.append("a job named as on ci-kit's default branch, not at the pinned @v1, was accounted")
    w = _w()
    w.fail = lambda cmd: (1, "gh: Not Found (HTTP 404)") if "pr-heal.yml?ref=v1" in cmd[2] else None
    if _g(w)[0] != 2:
        f.append("a callee unreadable at its pinned ref let the gate answer")
    return f


def _scenarios() -> list[str]:
    """The reviewer's round-4 scenarios, red on 51074962: (1) day-1 claim minted, day-2 claim
    app=failed, then 13 newer update-only runs; (4) two same-named jobs in one run. And an earlier ATTEMPT."""
    f: list[str] = []
    w = RS._World()
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [RS._job(10, UPD), RS._job(11, CLAIM)])
    w.ann[10], w.ann[11] = RS._rec("minted"), RS._rec("minted", job="claim")
    w.add("pr-autoupdate.yml", 2, "2026-11-17T09:00:00Z", [RS._job(20, UPD), RS._job(21, CLAIM)])
    w.ann[20], w.ann[21] = RS._rec("minted"), RS._rec("failed", job="claim")
    for i in range(13):
        w.add("pr-autoupdate.yml", 100 + i, f"2026-11-17T{10 + i:02d}:00:00Z", [RS._job(1000 + i, UPD)])
        w.ann[1000 + i] = RS._rec("minted")
    w.add("merge-train.yml", 200, "2026-11-16T11:11:00Z", [RS._job(90, TRAIN)])
    w.ann[90] = RS._rec("minted", job="train")
    rc, out = _g(w, "--window-h", "72", now=_LATE)
    if rc != 1 or "app=failed" not in out:
        f.append(f"finding 1: an app=failed claim behind 13 newer update-only runs was not NOT READY: rc {rc} {out[:400]}")
    w = _w()
    w.jobs[1].append(RS._job(12, UPD))
    w.ann[12] = RS._rec("failed")
    rc, out = _g(w)
    if rc != 1 or "app=failed" not in out:
        f.append(f"finding 4: a second same-named job in one run was hidden by the first: rc {rc} {out[:300]}")
    w = _w()  # attempt 1 failed its mint, attempt 2 (the re-run) minted
    w.jobs[1] = [{**RS._job(13, UPD), "run_attempt": 1}] + [{**j, "run_attempt": 2} for j in w.jobs[1]]
    w.ann[13] = RS._rec("failed")
    if _g(w)[0] != 1:
        f.append("an earlier ATTEMPT's app=failed was hidden by the re-run (jobs read without filter=all)")
    # reviewer R5 repro: an unaccounted `update / heal / claim` carrying app=failed, with the waiver
    w = _w(claim=False)
    w.jobs[1].append(RS._job(14, "update / heal / claim"))
    w.ann[14] = RS._rec("failed", job="claim")
    rc, out = _g(w, "--allow-unexercised")
    if rc != 2 or "'update / heal / claim' is not a job this workflow can show" not in out:
        f.append(f"an unaccounted token job under --allow-unexercised was not COULD NOT LOOK: rc {rc} {out[:300]}")
    return f


def _blind() -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """Every could-not-look shape is exit 2, never READY; every unread run is NOT READY or 2."""
    f: list[str] = []

    def boom(cmd):
        raise RuntimeError("runner exploded")
    reason, unparse, zero, run_list, never, newmode = (_w() for _ in range(6))
    run_list.fail = lambda cmd: (1, "HTTP 502") if "/runs?status=success" in cmd[2] else None
    never.runs = {}
    reason.ann[10] = [{"title": "pr-token", "message": reason.ann[10][0]["message"].replace("mode-pat", "brand-new")}]
    unparse.ann[10] = [{"title": "pr-token", "message": unparse.ann[10][0]["message"] + " extra=1"}]
    newmode.ann[10] = [{"title": "pr-token", "message": newmode.ann[10][0]["message"].replace("mode=pat", "mode=app-only")}]
    # A record the pinned reader cannot judge says WHY (not just any COULD NOT LOOK): the new-mode
    # path is drift_of's second clause, the only witness left once contract_drift went (PR A review 2).
    for what, w in (("a reason the pinned ci-kit does not know", reason), ("an unparseable record", unparse),
                    ("a mode the pinned ci-kit does not know", newmode)):
        rc, text = _g(w)
        if rc != 2 or "the pinned ci-kit cannot read" not in text:
            f.append(f"{what} was not COULD NOT LOOK naming the pinned reader: rc {rc} {text[:240]}")
    zero.fail = lambda cmd: (0, '{"total_count": 0, "workflow_runs": []}') if "status=completed&" in cmd[2] else None
    sched = _w()
    sched.trees["app"]["merge-train.yml"] = RS._TD_TRAIN.replace("'11 * * * *'", "'every hour'")
    gone = RS._World(kit_tree={k: v.replace("actions/pr-token", "actions/push-token") for k, v in (
        ("pr-autoupdate.yml", RS._KIT_AUTOUPDATE), ("pr-heal.yml", RS._KIT_HEAL), ("merge-train.yml", RS._KIT_TRAIN))})
    short = _w()  # says 3 success runs, pages out 1 then nothing

    def short_page(cmd: list[str]):
        if "pr-autoupdate.yml/runs?status=success&" not in cmd[2] or "per_page=1&" in cmd[2] + "&":
            return None
        one = [{"id": 1, "html_url": "u", "created_at": "2026-11-16T10:00:00Z", "conclusion": "success"}]
        return 0, json.dumps({"total_count": 3, "workflow_runs": one if "&page=1" in cmd[2] else []})
    short.fail = short_page
    moved = _w()
    moved.fail = lambda cmd: (0, '{"total_count": 99, "workflow_runs": []}') if "status=skipped&" in cmd[2] else None
    wrap = _w()
    wrap.trees["app"]["wrapped.yml"] = ("on: {push: {}}\njobs:\n  u: {uses: mjdevaccount/shared-ci/.github/workflows/"
                                               "wrap.yml@v1, secrets: inherit}\n")
    for what, w, kw in (("a raising runner", boom, {}), ("a run list that fails", run_list, {}),
                        ("a workflow GitHub never ran", never, {}),
                        ("a record with a reason the pinned ci-kit does not know", reason, {}),
                        ("an unparseable record", unparse, {}), ("status=completed answering 0 beside runs", zero, {}),
                        ("an unreadable schedule (the default window unknown)", sched, {}),
                        ("a discovery that found no token step (action path renamed)", gone, {}),
                        ("a listing shorter than its total_count", short, {}), ("counts that moved during the walk", moved, {}),
                        ("a caller reaching ci-kit through an UNREADABLE wrapper", wrap, {}),
                        ("a repo whose tree is unreadable", _w(), {"slug": "no-such-repo",
                                                                      "registry": (_TD, "mjdevaccount/no-such-repo")}),
                        ("an EMPTY registry", _w(), {"registry": ()}), ("NO registry", _w(), {"registry": None}),
                        ("a spent budget", _w(), {"clock": (lambda t=iter([0.0] + [1e6] * 9999): next(t))})):  # noqa: B008 -- a fresh clock per case
        rc, text = _g(w, **kw)
        if rc != 2 or not text.startswith("COULD NOT LOOK"):
            f.append(f"{what} did not answer COULD NOT LOOK (exit 2): rc {rc} {text[:240]}")
    if "time budget" not in _g(_w(), clock=(lambda t=iter([0.0] + [1e6] * 9999): next(t)))[1]:  # noqa: B008 -- a fresh clock per case
        f.append("a spent budget did not say so")
    R.cron_gap_h.cache_clear()  # croniter missing: the cadence bound is unknown -> COULD NOT LOOK
    saved = sys.modules.get("croniter")
    sys.modules["croniter"] = None  # type: ignore[assignment]
    try:
        rc, out = _g(_w())
    finally:
        if saved is None:
            sys.modules.pop("croniter", None)
        else:
            sys.modules["croniter"] = saved
        R.cron_gap_h.cache_clear()
    if rc != 2 or "croniter is not installed" not in out:
        f.append(f"a missing croniter did not answer COULD NOT LOOK: rc {rc} {out[:200]}")
    old_max = G.SEARCH_MAX  # R5-D1: over the API's ceiling the range is SPLIT and every part walked
    try:
        G.SEARCH_MAX = 5
        w = _w()
        w.search_max = 5
        for i in range(12):
            w.add("pr-autoupdate.yml", 60 + i, f"2026-11-16T0{i % 9}:{i:02d}:00Z", [RS._job(600 + i, UPD)])
            w.ann[600 + i] = RS._rec("minted")
        rc, out = _g(w)
    finally:
        G.SEARCH_MAX = old_max
    if rc != 0 or "14 run(s) walked" not in out:
        f.append(f"a window over the API's ceiling was not split and walked whole: rc {rc} {out[:300]}")
    for what, mut, want in (
            ("a run still in flight", lambda w: w.add("pr-autoupdate.yml", 5, "2026-11-16T11:00:00Z", None, concl=None),
             "still in flight"),
            ("a startup_failure run", lambda w: w.add("pr-autoupdate.yml", 5, "2026-11-16T11:00:00Z", None, concl="startup_failure"),
             "cannot filter"),
            ("a failed run with no job", lambda w: w.add("pr-autoupdate.yml", 5, "2026-11-16T11:00:00Z", None, concl="failure"),
             "failed with no job"),
            ("a token job that died before its token step",
             lambda w: w.add("pr-autoupdate.yml", 5, "2026-11-16T11:00:00Z",
                             [RS._job(55, UPD, ran="setup-failed", concl="failure")], concl="failure"), _died(5)),
            ("a pending workflow (no run in its window)",
             lambda w: w.runs.update({"merge-train.yml": [r for r in w.runs["merge-train.yml"] if r["id"] != 200]}),
             f"merge-train.yml:{TRAIN}")):
        w = _w()
        mut(w)
        rc, out = _g(w)
        if rc != 1 or want not in out:
            f.append(f"{what} was not NOT READY naming it: rc {rc} {out[:300]}")
    # the wrapper loaded: answered without reading the wrapper repo's runs
    wrap.trees["shared-ci"] = {"wrap.yml": "on: {workflow_call: {}}\njobs:\n  u: {uses: mjdevaccount/ci-kit/.github/workflows/"
                                         "pr-autoupdate.yml@v1, secrets: inherit}\n"}
    wrap.add("wrapped.yml", 7, "2026-11-16T10:30:00Z", [RS._job(70, "u / u / update armed PRs"),
                                                        RS._job(71, "u / u / heal / claim (tier 3)")])
    wrap.ann[70], wrap.ann[71] = RS._rec("minted"), RS._rec("minted", job="claim")
    rc, out = _g(wrap)
    if rc != 0 or any("repos/mjdevaccount/shared-ci/actions" in c[2] for c in wrap.calls if len(c) > 2):
        f.append(f"the gate with the wrapper readable did not answer, or read the wrapper repo's runs: rc {rc} {out[:300]}")
    # R5-D10: a line the console cannot encode is printed escaped, never a traceback / exit 1
    w = _w()
    w.trees["app"]["pr-autoupdate.yml"] = RS._TD_AUTOUPDATE.replace("  update: {", "  update: {name: 'updäte', ")
    w.jobs[1] = [RS._job(10, "updäte / update armed PRs"), RS._job(11, "updäte / heal / claim (tier 3)")]
    lines: list[str] = []

    def cp1252(x: str) -> None:
        x.encode("ascii")
        lines.append(x)
    rc, _ = _g(w, out=cp1252)
    if rc != 0 or "upd\\xe4te" not in "\n".join(lines):
        f.append(f"a non-ASCII job name on a cp1252 console was not printed escaped: rc {rc} {lines[:1]}")

    def dead(x: str) -> None:
        raise OSError("stdout closed")
    if _g(_w(), out=dead)[0] != 2:
        f.append("a gate that could not print answered other than 2")
    return f


def _static() -> list[str]:
    """R4-6: the App key reaches every token step through every caller job on the path (file:line)."""
    f: list[str] = []
    w = _w()  # a `secrets:` dict with `token:` and NO App key
    w.trees["app"]["pr-autoupdate.yml"] = RS._TD_AUTOUPDATE.replace(", secrets: inherit",
                                                                          ", secrets: {token: '${{ secrets.PR_UPDATE_TOKEN }}'}")
    rc, out = _g(w)
    if rc != 1 or "mjdevaccount/app/.github/workflows/pr-autoupdate.yml:3 job 'update' calls" not in out:
        f.append(f"a caller mapping `token:` without {R.APP_KEY} was not NOT READY with file:line: rc {rc} {out[:300]}")
    w = _w()  # inside ci-kit at the pinned ref: pr-autoupdate's heal call drops the key
    w.refs[("ci-kit", "v1")] = {"pr-autoupdate.yml": RS._KIT_AUTOUPDATE.replace("pr-heal.yml, secrets: inherit", "pr-heal.yml"),
                                "pr-heal.yml": RS._KIT_HEAL, "merge-train.yml": RS._KIT_TRAIN}
    rc, out = _g(w)
    if rc != 1 or "mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml:" not in out or "job 'heal' calls" not in out:
        f.append(f"a key dropped inside the pinned callee was not NOT READY with file:line: rc {rc} {out[:300]}")
    return f


def _untouched() -> list[str]:
    """The gate never reads or writes the audit's carried state (it has none of its own)."""
    f: list[str] = []
    for fn in (G.prove, G.walk, G.gate_main, G._gate, G.parse_args, G.read_run):
        src = inspect.getsource(fn)
        if any(x in src for x in ("STATE", "load_state", "_save", "empty_state", "open(")):
            f.append(f"{fn.__name__} touches state")
    return f


def _crash() -> list[str]:
    """A crash is COULD NOT LOOK, exit 2 -- never 1 (NOT READY): an exception anywhere in gate_main,
    Ctrl-C through main(); and the CLI's registry file is read strictly (unreadable / a bad line = 2)."""
    f: list[str] = []

    def boom(exc):
        def r():
            raise exc
        return r
    lines: list[str] = []
    rc = G.gate_main(["--gate", _TD], run=_w(), registry=boom(RuntimeError("boom")), now=RS._NOW, out=lines.append)
    if rc != 2 or "COULD NOT LOOK: CRASHED RuntimeError: boom" not in "\n".join(lines):
        f.append(f"an exception in gate_main was not COULD NOT LOOK + exit 2: rc {rc} {lines[-3:]!r}")
    rc = G.main(["--gate", _TD], run=_w(), registry=boom(KeyboardInterrupt()), now=RS._NOW, out=lines.append)
    if rc != 2:
        f.append(f"Ctrl-C in gate_main was not exit 2: rc {rc}")
    rc = G.main(["--selftest-not-a-flag"], out=lines.append)
    if rc != 2:
        f.append(f"a bad flag through main() was not exit 2: rc {rc}")
    with tempfile.TemporaryDirectory() as d:
        good, bad = pathlib.Path(d) / "repos.txt", pathlib.Path(d) / "bad.txt"
        good.write_text(f"# the registry\n\n{_TD}  # the app\nmjdevaccount/ci-kit\n", encoding="utf-8")
        bad.write_text(f"{_TD}\napp\n", encoding="utf-8")
        if G.repos_file(str(good)) != [_TD, "mjdevaccount/ci-kit"]:
            f.append(f"--repos-file did not read slugs past comments and blanks: {G.repos_file(str(good))}")
        for argv, why in ((["--gate", _TD], "no registry at all"),
                          (["--gate", _TD, "--repos-file", str(bad)], "a bare name in the registry file"),
                          (["--gate", _TD, "--repos-file", str(pathlib.Path(d) / "none.txt")], "a missing registry file")):
            out: list[str] = []
            rc = G.gate_main(argv, run=_w(), now=RS._NOW, out=out.append)
            if rc != 2 or "bad arguments" not in "\n".join(out):
                f.append(f"{why} was not bad arguments + exit 2: rc {rc} {out[:1]!r}")
        out = []
        rc = G.gate_main(["--gate", _TD, "--repos-file", str(good)], run=_w(), now=RS._NOW, out=out.append)
        if rc != _g(_w())[0]:
            f.append(f"the gate over --repos-file did not answer as over the same registry in-process: rc {rc}")
        bare = pathlib.Path(d) / "bare.txt"
        bare.write_text(f"{_TD.split('/')[1]}\nci-kit\n", encoding="utf-8")
        out = []
        rc = G.gate_main(["--gate", _TD, "--repos-file", str(bare), "--owner", _TD.split("/")[0]], run=_w(), now=RS._NOW,
                         out=out.append)
        if rc != _g(_w())[0]:
            f.append(f"bare names under --owner did not answer as the same registry in-process: rc {rc} {out[:1]!r}")
    return f
