"""pr_token_records' selftest, over a fake GitHub (one function per concern; ruff PLR0915).

`pr_token_records.selftest()` calls `selftest()` here. The fixture owner is ci-kit's own account, so
the fake world's reusables resolve the way a real consumer's do.
"""
from __future__ import annotations

import base64
import copy
import datetime as dt
import json
import pathlib
import tempfile
import threading
import time
from collections.abc import Callable

from ci_kit import pr_token
from ci_kit.ghplane import pr_token_records as R
from ci_kit.ghplane.pr_token_records import (
    _SETUP,
    ANN_PAGE,
    APP_KEY,
    CHANGE_KEEP_H,
    CONCLUSIONS,
    EVENT_MAX_H,
    JOBS_CAP,
    KIT,
    LOOKUP_CAP,
    Blind,
    Budget,
    _iso,
    _merge,
    _part,
    bound_h,
    budgeted,
    changes,
    each,
    empty_state,
    gather,
    job_verdict,
    judge_job,
    label,
    load_state,
    memo_graphql,
    note_odd,
    read_workflow,
    source_of,
    summarize_sources,
    token_workflows,
)

_FX_OWNER = "mjdevaccount"  # the fixture account (ci-kit's own: no consumer is named)


# ── selftest ─────────────────────────────────────────────────────────────────────────────────
# REAL lines, app run 43749715479 (pr-autoupdate, 2026-11-15 18:58Z), `gh run view --log`.
REAL_RECORD = ("pr-token: source=pat mode=pat reason=mode-pat app=absent repo=mjdevaccount/app "
               "workflow=pr-autoupdate.yml job=update login=mjdevaccount")
REAL_LOG_NOTICE = f"update / update armed PRs\tUNKNOWN STEP\t2026-11-15T18:59:56.1034378Z ##[notice]{REAL_RECORD}"
REAL_LOG_ECHO = ("update / update armed PRs\tUNKNOWN STEP\t2026-11-15T18:59:55.6577859Z \x1b[36;1mrec=\"pr-token: "
                 "source=none mode=${mode:-pat} reason=decide-crashed app=absent repo=${GITHUB_REPOSITORY:-?} "
                 "workflow=${wf:-?} job=${GITHUB_JOB:-?} login=unknown\"\x1b[0m")
TOKEN_STEP = "Push token (App or PAT)"


def selftest() -> list[str]:
    f: list[str] = []
    td = "mjdevaccount/app"

    def rec(**kw) -> str:
        base = {"source": "pat", "mode": "pat", "reason": "mode-pat", "app": "absent", "repo": td,
                "workflow": "pr-autoupdate.yml", "job": "update", "login": "mjdevaccount"}
        return "pr-token: " + " ".join(f"{k}={v}" for k, v in {**base, **kw}.items())

    def kinds(text: str) -> list[str]:
        return judge_job(td, "w", [text])[0]

    K = pr_token

    # The real record parses and is clean -- app=absent in pat mode is today's expected state.
    try:
        got, why = K.parse(REAL_RECORD), ""
    except K.RecordError as e:
        got, why = None, str(e)
    if got is None or got.source != "pat" or kinds(REAL_RECORD):
        f.append(f"the real app record did not parse clean: {why} {kinds(REAL_RECORD)}")
    # The LOG: the anchored ##[notice] line is a record; the runner's echo of the script is NOT
    # (a naive `'pr-token: source=' in line` grep reads it as a decide-crashed record).
    if K.records_in_log(REAL_LOG_NOTICE) != [REAL_RECORD]:
        f.append(f"the real ##[notice] log line was not read as the record: {K.records_in_log(REAL_LOG_NOTICE)}")
    if K.records_in_log(REAL_LOG_ECHO) or K.records_in_log(REAL_LOG_ECHO.replace("\x1b[36;1m", "")):
        f.append("the runner's echo of the composite script (rec=\"pr-token: ... ${mode:-pat} ...\") was read as a record")
    # The anchor alone: a script echo of a literal record (no ${) is still not a record.
    if K.records_in_log(f"j\tUNKNOWN STEP\t2026-11-15T18:59:55.6Z \x1b[36;1mecho '{REAL_RECORD}'\x1b[0m") \
            or K.records_in_log(f"j\tUNKNOWN STEP\t2026-11-15T18:59:55.6Z {REAL_RECORD}"):
        f.append("an unanchored log line (a script echo, no ##[level] prefix) was read as a record")
    if K.records_in_log("##[notice]pr-token: source=none mode=${mode:-pat} reason=decide-crashed"):
        f.append("an anchored line holding ${ was accepted (a template is never a record)")
    if not kinds(rec(mode="${mode:-pat}")) or "unparseable" not in kinds(rec(mode="${mode:-pat}"))[0]:
        f.append("a record holding ${ was not refused as unparseable")
    if K.records_in_annotations([{"title": "pr-token", "message": REAL_RECORD},
                              {"title": "pr-token", "message": "the App canary mint FAILED (the PAT acts, mode=pat)"},
                              {"title": "", "message": REAL_RECORD}]) != [REAL_RECORD]:
        f.append("annotation reading took prose or an untitled message as a record")
    # Each finding, and each is RED against a naive "source is pat or app = fine" reader.
    for text, want in ((rec(app="failed"), "app=failed"),
                       (rec(source="none", reason="identity-unreadable", login="unknown"), "reason=identity-unreadable"),
                       (rec(source="none", reason="decide-crashed", login="unknown"), "reason=decide-crashed"),
                       (rec(source="none", mode="app", reason="mint-failed", app="failed"), "reason=mint-failed"),
                       (rec(source="none", mode="bogus", reason="mode-invalid"), "reason=mode-invalid"),
                       (rec(source="none", reason="scope-invalid"), "reason=scope-invalid"),
                       (rec(mode="app", reason="key-absent"), "asked for the App"),
                       (rec(mode="app", reason="var-absent"), "asked for the App"),
                       (rec(source="none", mode="app-required", reason="key-absent"), "asked for the App"),
                       (rec(source="app", reason="configured", app="minted"), "contract violation"),
                       (rec(repo="mjdevaccount/other"), "record names repo")):
        got = kinds(text)
        if not any(want in k for k in got):
            f.append(f"{text!r} did not produce a finding containing {want!r}: {got}")
    # Healthy shapes stay quiet: the canary that minted, a flipped repo, a non-identity unknown login.
    for text in (rec(app="minted"), rec(source="app", mode="app", reason="configured", app="minted", login="edge-bot[bot]"),
                 rec(source="app", mode="app-required", reason="configured", app="minted"), rec(login="unknown")):
        if kinds(text):
            f.append(f"a healthy record was a finding: {text!r} -> {kinds(text)}")
    # STRICT: every grammar break is a finding naming 'unparseable', never a skip.
    for bad in (rec() + " extra=1", rec().replace(" login=mjdevaccount", ""), rec() + " source=pat",
                rec().replace("app=absent", "app="), rec().replace("app=absent", "app=a=b"),
                rec().replace(" mode=pat", "  mode=pat"), rec(source="github"), rec(app="maybe"),
                rec(reason="brand-new-reason"),  # a reason the PINNED ci-kit does not know: a newer producer
                "pr-token:source=pat", rec() + "\nsecond line"):
        got = kinds(bad)
        if not got or "unparseable" not in got[0]:
            f.append(f"a malformed record was not 'unparseable': {bad!r} -> {got}")
    # A token job that RAN with no record is a finding, never clean.
    if not judge_job(td, "w", [])[0]:
        f.append("a token job with NO record line read as clean")
    f = [f"[selftest_record] {x}" for x in f]
    for fn, args in ((_selftest_discovery, ()), (_selftest_jobs, ({TOKEN_STEP}, {"update armed PRs", "claim (tier 3)", "merge train"})),
                     (_selftest_pure, ()), (_selftest_gather, ()), (_selftest_walk, ()),
                     (_selftest_state, ()), (_selftest_parallel, ())):
        f += [f"[{fn.__name__}] {x}" for x in fn(*args)]  # the name is what a mutant table cites
    return f


def _selftest_parallel() -> list[str]:
    """EACH REPO ON ITS OWN THREAD (2026-11-28): the threaded read equals the serial one, row for
    row and state for state; a repo's slice never carries another's keys; one repo's crash is raised."""
    f: list[str] = []
    old_workers, real = R.WORKERS, R._read_repo
    seen: dict[int, tuple] = {}
    spans: list[tuple[str, float, float]] = []

    def slow_read(*a, **k):  # each repo's read held 50 ms: the threaded pass MUST overlap them
        t = time.monotonic()
        try:
            time.sleep(0.05)
            return real(*a, **k)
        finally:
            spans.append((threading.current_thread().name, t, time.monotonic()))

    def two_repos() -> _World:  # ci-kit's own caller has a run too, so BOTH repos are read, not one blind
        w = _world()
        w.add("pr-autoupdate-self.yml", 300, "2026-11-16T10:30:00Z", [_job(30, "u / update armed PRs")])
        w.ann[30] = _rec()
        return w
    try:
        R._read_repo = slow_read
        for n in (1, 6):
            R.WORKERS, spans[:] = n, []
            got = _go(two_repos(), slugs=(_TD, KIT))
            seen[n] = (json.dumps(got[3], sort_keys=True, default=str), json.dumps(got[2], sort_keys=True), got[1],
                       list(spans))
    finally:
        R.WORKERS, R._read_repo = old_workers, real
    if seen[1][:3] != seen[6][:3]:
        f.append("the threaded read (6 workers) did not equal the serial one over the same estate")
    cov = next((r["evidence"].get("coverage") for r in json.loads(seen[6][0]) if r["repo"] == _S), None) or {}
    if (cov.get("workflows"), cov.get("read")) != (3, 3):
        f.append(f"the two-repo estate the parallel check reads was not wholly read - it proves nothing: {cov}")
    (a_name, a0, a1), (b_name, b0, b1) = (sorted(seen[6][3], key=lambda s: s[1]) + [("", 0.0, 0.0)] * 2)[:2]
    if len(seen[6][3]) != 2 or a_name == b_name or b0 >= a1:
        f.append(f"the two repos' reads did not RUN AT ONCE on two threads: {seen[6][3]}")
    if len({s[0] for s in seen[1][3]}) != 1:
        f.append(f"WORKERS=1 still spread the repos over threads: {seen[1][3]}")
    st = {"keys": {f"{_TD}|a.yml|j": {"at": 1}, f"{KIT}|b.yml|j": {"at": 2}, f"{_TD}-x|c.yml|j": {}},
          "workflows": {f"{_TD}|a.yml": {}, f"{KIT}|b.yml": {}}}
    part = _part(st, _TD)
    if set(part["keys"]) != {f"{_TD}|a.yml|j"} or set(part["workflows"]) != {f"{_TD}|a.yml"}:
        f.append(f"a repo's slice held another repo's state (a prefix is not a repo): {part}")
    del part["keys"][f"{_TD}|a.yml|j"]
    part["keys"][f"{_TD}|d.yml|j"] = {"at": 3}
    _merge(st, _TD, part)
    if set(st["keys"]) != {f"{KIT}|b.yml|j", f"{_TD}-x|c.yml|j", f"{_TD}|d.yml|j"}:
        f.append(f"merging a repo's slice back lost a delete, an add, or another repo's key: {sorted(st['keys'])}")
    if each(lambda x: x * 2, [1, 2, 3, 4], workers=3) != [2, 4, 6, 8]:
        f.append("each() did not return its results in item order")
    try:
        each(lambda x: 1 // (x - 2), [1, 2, 3], workers=3)
        f.append("each() swallowed a worker's crash (a partial read would pass as whole)")
    except ZeroDivisionError:
        pass
    return f


def _selftest_discovery() -> list[str]:
    """A caller of ci-kit's reusable, a `./` self-caller, a two-hop caller and the reusable's own
    `./` call (pr-autoupdate -> pr-heal: its claim job is a token job OF the caller); an unloaded
    wrapper is UNRESOLVED (R3-2); a caller job not passing the App key is named (R3-3)."""
    import yaml
    f: list[str] = []
    ld, td, cb = yaml.safe_load, "mjdevaccount/app", "mjdevaccount/vault-api"
    wrap = "on: {workflow_call: {}}\njobs:\n  u: {uses: mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1, secrets: inherit}\n"
    upd = "on: {pull_request: {}}\njobs:\n  u: {uses: mjdevaccount/shared-ci/.github/workflows/wrap.yml@v1, secrets: inherit}\n"
    kit = {"pr-autoupdate.yml": ld(_KIT_AUTOUPDATE), "pr-heal.yml": ld(_KIT_HEAL), "pr-autoupdate-self.yml": ld(_KIT_SELF),
           "ci.yml": ld("on: {push: {}}\njobs:\n  t: {runs-on: x, steps: [{run: echo}]}\n")}
    trees = {KIT: kit, "mjdevaccount/shared-ci": {"wrap.yml": ld(wrap)},
             td: {"pr-autoupdate.yml": ld(_TD_AUTOUPDATE),
                  "ci.yml": ld("on: {push: {}}\njobs:\n  t: {runs-on: x, steps: [{run: echo}]}\n")},
             cb: {"upd.yml": ld(upd)}}
    d = token_workflows(trees)
    both = {"update armed PRs", "claim (tier 3)"}
    want = {KIT: {"pr-autoupdate-self.yml": both}, td: {"pr-autoupdate.yml": both}, cb: {"upd.yml": both}}
    if d.callers != want or d.step_names != {TOKEN_STEP} or d.job_names != both or d.unresolved:
        f.append(f"token workflow discovery wrong: {d.callers} {d.step_names} {d.job_names} {d.unresolved}")
    if any(p for s in d.wiring.values() for ps in s.values() for p in ps):
        f.append(f"a fully wired estate reported a caller not passing the App key: {d.wiring}")
    # R3-2: the two-hop caller with the wrapper's tree NOT loaded is did-not-look, never "no token job".
    d = token_workflows({KIT: kit, cb: {"upd.yml": ld(upd)}})
    if cb in d.callers or d.unresolved.get(cb) != {"upd.yml": ["mjdevaccount/shared-ci/wrap.yml"]}:
        f.append(f"a caller reaching ci-kit through an unloaded wrapper was not UNRESOLVED: {d.callers.get(cb)} {d.unresolved}")
    deep = wrap.replace("ci-kit/.github/workflows/pr-autoupdate.yml", "other/.github/workflows/x.yml")
    d = token_workflows({KIT: kit, "mjdevaccount/shared-ci": {"wrap.yml": ld(deep)}, cb: {"upd.yml": ld(upd)}})
    if d.unresolved.get(cb) != {"upd.yml": ["mjdevaccount/other/x.yml"]}:
        f.append(f"an unloaded repo two calls down was not UNRESOLVED on the caller: {d.unresolved}")
    # A consumer under ANOTHER owner than ci-kit's: its direct call is found, and its own owner's
    # unloaded wrapper is UNRESOLVED (the owners followed are the trees read, never one hard-coded).
    ext = "on: {pull_request: {}}\njobs:\n  u: {uses: acme/wrap/.github/workflows/wrap.yml@v1, secrets: inherit}\n"
    d = token_workflows({KIT: kit, "acme/app": {"pr-autoupdate.yml": ld(_TD_AUTOUPDATE)}, "acme/caller": {"upd.yml": ld(ext)}})
    if d.callers.get("acme/app") != {"pr-autoupdate.yml": both} or d.unresolved.get("acme/caller") != {"upd.yml": ["acme/wrap/wrap.yml"]}:
        f.append(f"another owner's consumer was not discovered, or its unloaded wrapper not UNRESOLVED: {d.callers} {d.unresolved}")
    # R3-3: the wrapper drops the key -> the two-hop caller's path names the wrapper's job.
    d = token_workflows({**trees, "mjdevaccount/shared-ci": {"wrap.yml": ld(wrap.replace(", secrets: inherit", ""))}})
    if d.wiring.get(cb, {}).get("upd.yml") != [{"repo": "mjdevaccount/shared-ci", "file": "wrap.yml", "job": "u",
                                                 "callee": "mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1"}]:
        f.append(f"a wrapper job not passing {APP_KEY} was not named on its caller's path: {d.wiring.get(cb)}")
    for key in (APP_KEY, _ALIAS_KEY):
        named = token_workflows({**trees, td: {"pr-autoupdate.yml": ld(_TD_AUTOUPDATE.replace(
            ", secrets: inherit", f", secrets: {{{key}: x}}"))}})
        if named.wiring[td]["pr-autoupdate.yml"]:
            f.append(f"a caller passing {key} by name was reported as not passing it")
    other = token_workflows({**trees, td: {"pr-autoupdate.yml": ld(_TD_AUTOUPDATE.replace(
        ", secrets: inherit", ", secrets: {SOME_OTHER_KEY: x}"))}})
    if not other.wiring[td]["pr-autoupdate.yml"]:
        f.append("a caller passing only an unrelated secret was read as passing the App key")
    return f


def _selftest_jobs(names: set[str], jnames: set[str]) -> list[str]:
    """job_verdict: what a run's job says. The died case is ci-kit run 43749593043, job
    132920355860: 'update / update armed PRs' failed at 'Set up job' (pr-token@v1 unresolvable)."""
    f: list[str] = []
    s = lambda n, c: {"name": n, "conclusion": c}  # noqa: E731
    k = "update armed PRs"
    cases = (([s(_SETUP, "success"), s(TOKEN_STEP, "success"), s("Update", "success")], "success", ("ran", k)),
             ([s(_SETUP, "success"), s(TOKEN_STEP, "failure")], "failure", ("ran", k)),
             ([s(_SETUP, "success"), s(TOKEN_STEP, "cancelled")], "cancelled", ("cancelled", k)),
             ([s(_SETUP, "failure")], "failure", ("died", k)),                  # the live died job
             ([s(_SETUP, "success"), s("Checkout", "failure"), s(TOKEN_STEP, "skipped")], "failure", ("died", k)),
             ([s(_SETUP, "success"), s("Checkout", "success"), s(TOKEN_STEP, "skipped")], "cancelled", ("cancelled", k)),
             # a green job whose token step its own `if:` skipped needed no token: not died
             ([s(_SETUP, "success"), s(TOKEN_STEP, "skipped"), s("Update", "skipped")], "success", None),
             ([s(_SETUP, "success"), s("Mint token v2", "success"), s("Update", "success")], "success", ("unrecognised", k)),
             ([s(TOKEN_STEP, "skipped")], "skipped", None),
             ([], "cancelled", None))                                          # cancelled while queued
    for steps, concl, want in cases:
        got = job_verdict({"name": "update / update armed PRs", "conclusion": concl, "steps": steps}, names, jnames)
        if got != want:
            f.append(f"job_verdict({[x['name'] + ':' + str(x['conclusion']) for x in steps]}, {concl}) = {got}, want {want}")
    if job_verdict({"name": "ci / test", "conclusion": "success", "steps": [s(_SETUP, "success"), s("pytest", "success")]},
                   names, jnames) is not None:
        f.append("a non-token job of a token workflow was read as a token job")
    got = job_verdict({"name": "heal / claim (tier 3)", "conclusion": "success",
                       "steps": [s(_SETUP, "success"), s(TOKEN_STEP, "success")]}, names, jnames)
    if got != ("ran", "claim (tier 3)"):
        f.append(f"a nested token job was not keyed by its reusable job name: {got}")
    return f


def _selftest_pure() -> list[str]:
    import yaml
    f: list[str] = []
    # The cadence bound (croniter): the widest gap of the union of the crons, plus a day, >= 48h.
    # R3-6: `*/2` days is NOT monthly, weekdays are NOT weekly.
    for on, want in (("{pull_request: {}}", (EVENT_MAX_H, None)), ("{schedule: [{cron: '11 * * * *'}], workflow_run: {}}", (48, None)),
                     ("{schedule: [{cron: '0 9 * * 1'}]}", (8 * 24, None)), ("{schedule: [{cron: '0 9 1 * *'}]}", (32 * 24, None)),
                     ("{schedule: [{cron: '0 0 */2 * *'}]}", (72, None)), ("{schedule: [{cron: '0 9 * * 1-5'}]}", (96, None)),
                     ("{schedule: [{cron: '0 9 1 * *'}, {cron: '0 9 * * 1'}]}", (8 * 24, None)),
                     # R4-7: the union is cut at the earliest per-expression sample end (either order)
                     ("{schedule: [{cron: '*/5 * * * *'}, {cron: '0 9 * * 1'}]}", (48, None)),
                     ("{schedule: [{cron: '0 9 * * 1'}, {cron: '*/5 * * * *'}]}", (48, None)),
                     ("{schedule: [{cron: '0 * * * *'}, {cron: '0 9 1 * *'}]}", (48, None))):
        got = bound_h(yaml.safe_load(f"on: {on}\njobs: {{}}\n"))
        if got != want:
            f.append(f"bound_h({on}) = {got}, want {want}")
    for on in ("{schedule: {cron: '0 9 1 * *'}}", "{schedule: [{cron: '0 9 1 * * 5'}]}", "{schedule: [{cron: 'bogus x y z w'}]}",
               "{schedule: []}"):
        got = bound_h(yaml.safe_load(f"on: {on}\njobs: {{}}\n"))
        if got[0] != 48 or not got[1]:
            f.append(f"an unreadable schedule {on} was not flagged with the SHORT bound: {got}")
    # R4-9: odd runs age from when they were FIRST counted; a re-count keeps that age, a clean read
    # does not erase runs that happened, and the finding expires one bound after detection.
    t0 = dt.datetime(2026, 11, 16, tzinfo=dt.UTC)
    w: dict = {}
    note_odd(w, 2, t0, 48, t0)
    note_odd(w, 3, t0, 48, t0 + dt.timedelta(hours=6))
    note_odd(w, 0, t0, 48, t0 + dt.timedelta(hours=7))
    if w.get("odd") != {"n": 3, "at": _iso(t0), "since": _iso(t0)}:
        f.append(f"a re-counted odd run refreshed its age, or a clean read erased it: {w}")
    note_odd(w, 0, t0, 48, t0 + dt.timedelta(hours=49))
    if "odd" in w:
        f.append(f"an odd-run finding did not expire one bound after it was first counted: {w}")
    # The canary is part of the state: pat alone, pat with a minted canary, a failed canary.
    r = {"source": "pat", "mode": "pat", "reason": "mode-pat", "app": "absent", "login": "x"}
    for rec, want in ((r, "pat"), ({**r, "app": "minted"}, "pat+canary"), ({**r, "app": "failed"}, "pat+canary-FAILED"),
                      ({**r, "source": "app", "mode": "app", "app": "minted"}, "app"),
                      ({**r, "mode": "app", "reason": "key-absent"}, "pat(mode=app)")):
        if label(rec) != want:
            f.append(f"label({rec}) = {label(rec)}, want {want}")
    if source_of([r, {**r, "app": "minted"}]) != "mixed":
        f.append("a repo with a pat job and a pat+canary job was not 'mixed'")
    st = {f"{_FX_OWNER}/r{i}": "pat" for i in range(6)} | {KIT: "pat+canary"}
    if summarize_sources(st) != "6 repos pat, 1 pat+canary (ci-kit)":
        f.append(f"summary line did not tell pat from pat+canary: {summarize_sources(st)}")
    k = lambda s: {"source": s, "at": "2026-11-16T00:00:00Z"}  # noqa: E731
    if changes({}, {KIT: k("app")}) or changes({KIT: k("pat")}, {KIT: k("pat")}):
        f.append("a first read, or an unchanged source, was reported as a change")
    if changes({KIT: k("pat")}, {KIT: k("pat+canary")}) != ["ci-kit pat->pat+canary"]:
        f.append("the canary starting to mint was not a change")
    # memo_graphql: a repeated graphql read is paid once; a FAILURE is never cached.
    calls: list[list[str]] = []
    answers = iter([(1, "HTTP 502"), (0, "{}"), (0, "{}")])
    memo = memo_graphql(lambda cmd: (calls.append(cmd), next(answers) if cmd[2] == "graphql" else (0, "{}"))[1])
    first, second = memo(["gh", "api", "graphql", "-F", "n=x"]), memo(["gh", "api", "graphql", "-F", "n=x"])
    memo(["gh", "api", "graphql", "-F", "n=x"])
    memo(["gh", "api", "repos/x"])
    memo(["gh", "api", "repos/x"])
    if first[0] != 1 or second != (0, "{}") or len(calls) != 4:
        f.append(f"memo_graphql cached a failure, or re-paid a success: {first} {second} {len(calls)} calls")
    # The budget: past the deadline every call raises Budget (a Blind: did not look), none runs.
    ran: list = []
    b = budgeted(lambda cmd: (ran.append(cmd), (0, ""))[1], deadline=10.0, clock=lambda: 11.0)
    try:
        b(["gh", "api", "x"])
        f.append("a call past the time budget ran")
    except Budget:
        pass
    if ran or not issubclass(Budget, Blind):
        f.append("the budget let a call through, or a spent budget is not did-not-look")
    return f


# ci-kit's reusables and app's callers, as the fakes below serve them.
_ALIAS_KEY = pr_token.DEPRECATED["DEPRECATED_PRIVATE_KEY"][0]  # the deprecated name v1 still reads
_TOK = (f"      - name: {TOKEN_STEP}\n        uses: mjdevaccount/ci-kit/.github/actions/pr-token@v1\n"
        '        with: {pat: "${{ secrets.token }}", private-key: "${{ secrets.app-private-key }}"}\n')
_KIT_AUTOUPDATE = ("on: {workflow_call: {}}\njobs:\n  update:\n    name: update armed PRs\n    runs-on: x\n    steps:\n"
                   + _TOK + "  heal: {uses: ./.github/workflows/pr-heal.yml, secrets: inherit}\n")
_KIT_HEAL = "on: {workflow_call: {}}\njobs:\n  claim:\n    name: claim (tier 3)\n    runs-on: x\n    steps:\n" + _TOK
_KIT_TRAIN = "on: {workflow_call: {}}\njobs:\n  train:\n    name: merge train\n    runs-on: x\n    steps:\n" + _TOK
_KIT_SELF = "on: {push: {}}\njobs:\n  u: {uses: ./.github/workflows/pr-autoupdate.yml, secrets: inherit}\n"
_TD_AUTOUPDATE = ("on: {pull_request: {}}\njobs:\n  update: {uses: mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1, "
                  "secrets: inherit}\n")
_TD_TRAIN = ("on: {schedule: [{cron: '11 * * * *'}], workflow_run: {workflows: [ci]}}\n"
             "jobs:\n  train: {uses: mjdevaccount/ci-kit/.github/workflows/merge-train.yml@v1, secrets: inherit}\n")


class _World:
    """A fake `gh` over a small estate: trees, runs per workflow (filtered by status and created
    exactly as the runs API is), jobs per run, annotations / logs per job. `calls` records every
    argv; `fail(cmd)` may answer first."""

    def __init__(self, td_tree: dict | None = None, kit_tree: dict | None = None):
        # ci-kit runs its own updater: discovery is never empty here, so an EMPTY registry must
        # fail on its own guard
        self.trees = {"ci-kit": kit_tree or {"pr-autoupdate.yml": _KIT_AUTOUPDATE, "pr-heal.yml": _KIT_HEAL,
                                             "merge-train.yml": _KIT_TRAIN, "pr-autoupdate-self.yml": _KIT_SELF},
                      "app": td_tree or {"pr-autoupdate.yml": _TD_AUTOUPDATE, "merge-train.yml": _TD_TRAIN}}
        self.runs: dict[str, list[dict]] = {}
        self.jobs: dict[int, list[dict]] = {}
        self.ann: dict[int, list] = {}
        self.logs: dict[int, str] = {}
        self.calls: list[list[str]] = []
        self.fail: Callable[[list[str]], tuple[int, str] | None] = lambda cmd: None
        self.refs: dict[tuple[str, str], dict[str, str]] = {}  # (repo, ref) -> files, else the trees
        self.search_max: int | None = None  # the runs API's `created` ceiling, when a test sets one
        self.count_cap: int | None = None   # a status-FILTERED total_count caps here (GitHub: 2500)
        self.cap_unfiltered = False         # ... and the unfiltered one too, when a test sets it (R7-F5)
        self.run_at: dict[int, str] = {}

    def add(self, wf: str, rid: int, at: str, jobs: list[dict] | None, concl: str = "success",
            event: str = "pull_request", attempt: int = 1) -> None:
        self.runs.setdefault(wf, []).append({"id": rid, "html_url": f"https://x/runs/{rid}", "created_at": at,
                                             "conclusion": concl, "event": event, "run_attempt": attempt})
        self.jobs[rid] = jobs or []
        self.run_at[rid] = at

    def jobs_calls(self) -> int:
        return sum(1 for c in self.calls if "/jobs?" in " ".join(c))

    def __call__(self, cmd: list[str]) -> tuple[int, str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
        self.calls.append(cmd)
        if (got := self.fail(cmd)) is not None:
            return got
        path = cmd[2] if len(cmd) > 2 else ""
        if path == "graphql":
            name = next(c for c in cmd if c.startswith("n=")).split("=", 1)[1]
            if name not in self.trees:  # GitHub: no such repository -> `repository: null`
                return 0, json.dumps({"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]})
            entries = [{"name": k, "object": {"text": v}} for k, v in self.trees[name].items()]
            return 0, json.dumps({"data": {"repository": {"object": {"entries": entries}}}})
        if "/contents/.github/workflows/" in path:  # a file at a ref (the gate reads callees where callers pin them)
            repo, rest = path.split("/")[2], path.split("/contents/.github/workflows/")[1]
            fname, _, ref = rest.partition("?ref=")
            text = self.refs.get((repo, ref), self.trees.get(repo, {})).get(fname)
            if text is None:
                return 1, "gh: Not Found (HTTP 404)"
            return 0, json.dumps({"content": base64.b64encode(text.encode()).decode()})
        if "/runs?" in path:
            qs = dict(x.split("=", 1) for x in path.split("?", 1)[1].split("&"))
            if "/workflows/" in path:
                wf = path.split("/workflows/")[1].split("/")[0]
                hit = sorted(self.runs.get(wf, []), key=lambda r: r["created_at"], reverse=True)
            else:  # repos/{slug}/actions/runs: every workflow's runs (the idle check)
                hit = sorted((r for rs in self.runs.values() for r in rs), key=lambda r: r["created_at"],
                             reverse=True)
            if "created" in qs and ".." in qs["created"]:  # the gate's closed window: A..B
                lo, hi = qs["created"].split("..")
                hit = [r for r in hit if lo <= r["created_at"] <= hi]
            elif "created" in qs:
                hit = [r for r in hit if r["created_at"] >= qs["created"].replace("%3E%3D", "")]
            if "event" in qs:
                hit = [r for r in hit if r.get("event") == qs["event"]]
            if qs.get("status") == "completed":  # a run in flight has no conclusion yet
                hit = [r for r in hit if r["conclusion"] is not None]
            elif qs.get("status") is not None:
                hit = [r for r in hit if r["conclusion"] == qs["status"]]
            pp, page = int(qs.get("per_page", 30)), int(qs.get("page", 1))
            n = len(hit)
            if self.count_cap and (qs.get("status") is not None or self.cap_unfiltered):  # live: filtered stops at 2500
                n = min(n, self.count_cap)
            if self.search_max and "created" in qs:  # GitHub serves only the first N of a `created` query
                if (page - 1) * pp >= self.search_max:  # ... and past it answers 200, total_count 0, no runs
                    return 0, json.dumps({"total_count": 0, "workflow_runs": []})  # (reviewer 515 R6-5, live)
                hit = hit[:self.search_max]
            return 0, json.dumps({"total_count": n, "workflow_runs": hit[(page - 1) * pp:page * pp]})
        if "/jobs?" in path:
            rid = int(path.split("/runs/")[1].split("/")[0])
            at = self.run_at.get(rid)  # a job's own times default to its run's creation; a test sets them
            js = [{"started_at": at, "completed_at": at, **j} for j in self.jobs[rid]]
            if "filter=all" not in path:  # GitHub's default: the latest attempt's jobs only
                last = max([j.get("run_attempt", 1) for j in js] or [1])
                js = [j for j in js if j.get("run_attempt", 1) == last]
            qs = dict(x.split("=", 1) for x in path.split("?", 1)[1].split("&"))
            pp, page = int(qs.get("per_page", 30)), int(qs.get("page", 1))
            return 0, json.dumps({"total_count": len(js), "jobs": js[(page - 1) * pp:page * pp]})
        if "/annotations" in path:
            a = self.ann.get(int(path.split("/check-runs/")[1].split("/")[0]), [])
            if not isinstance(a, list):
                return 0, json.dumps(a)
            qs = dict(x.split("=", 1) for x in path.split("?", 1)[1].split("&"))
            pp, page = int(qs.get("per_page", 30)), int(qs.get("page", 1))
            return 0, json.dumps(a[(page - 1) * pp:page * pp])
        if cmd[1:3] == ["run", "view"]:
            return 0, self.logs.get(int(cmd[cmd.index("--job") + 1]), "")
        return 1, f"unexpected {cmd}"


def _job(jid: int, name: str, ran: str = "success", concl: str = "success") -> dict:
    steps = [{"name": _SETUP, "conclusion": "success" if ran != "setup-failed" else "failure"}]
    if ran != "setup-failed":
        steps.append({"name": TOKEN_STEP, "conclusion": ran})
    return {"id": jid, "name": name, "conclusion": concl, "steps": steps}


def _rec(app: str = "absent", source: str = "pat", mode: str = "pat", job: str = "update") -> list[dict]:
    reason = "mode-pat" if mode == "pat" else "configured"
    return [{"title": "pr-token", "message": f"pr-token: source={source} mode={mode} reason={reason} app={app} "
             f"repo=mjdevaccount/app workflow=x.yml job={job} login=mjdevaccount"}]


_TD, _S = "mjdevaccount/app", f"{_FX_OWNER}/*"
_NOW = dt.datetime(2026, 11, 16, 12, 0, tzinfo=dt.UTC)
_UPD, _TRAIN, _CLAIM = "update / update armed PRs", "train / merge train", "update / heal / claim (tier 3)"


def _world(app: str = "absent", source: str = "pat", claim: bool = False) -> _World:
    w = _World()
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [_job(10, _UPD)] + ([_job(11, _CLAIM)] if claim else []))
    w.ann[10] = _rec(app, source=source, mode=source)
    w.ann[11] = _rec(app, source=source, mode=source, job="claim")
    # merge-train's scheduled run sits 10th behind skipped workflow_run events (R1)
    for i in range(9):
        w.add("merge-train.yml", 100 + i, f"2026-11-16T11:{50 - i:02d}:00Z", None, concl="skipped")
    w.add("merge-train.yml", 200, "2026-11-16T11:11:00Z", [_job(20, _TRAIN)])
    w.ann[20] = _rec(app, source=source, mode=source, job="train")
    return w


def _go(runner, slugs=(_TD,), state=None, at=_NOW, deadline=None, state_error=None, only=None):
    rows, new = gather(runner, list(slugs) if slugs is not None else None, state, at, deadline, state_error, only, owner=_FX_OWNER)
    return {r["repo"]: r for r in rows}, _exit(rows), new, rows


def _kinds(got: dict) -> str:
    return " ".join(got.get(_TD, {}).get("kinds", []))


def _selftest_gather() -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """gather() end to end over the fake estate. Every did-not-look shape exits 2, never 0."""
    f: list[str] = []
    td, S, now = _TD, _S, _NOW
    w = _world()
    got, rc, st, rows = _go(w)
    cov = got[S]["evidence"]["coverage"]
    if rc != 0 or td in got or cov["read"] != 2 or cov["unread"] or got[S]["evidence"]["sources"] != {td: "pat"}:
        f.append(f"a token job 10th behind skipped runs was not read (R1): rc {rc} {cov} {got.get(td)}")
    if any(f"/runs/{100 + i}/jobs" in " ".join(c) for c in w.calls for i in range(9)):
        f.append("a skipped run was paid a jobs call")
    if any("status=skipped" in " ".join(c) and "per_page=1" not in " ".join(c) for c in w.calls):
        f.append("skipped runs were LISTED (only ever counted)")
    # One read and one unread workflow in one repo -- the unread one is NAMED, never hidden.
    w = _world()
    w.runs["merge-train.yml"] = [r for r in w.runs["merge-train.yml"] if r["conclusion"] == "skipped"]
    got, rc, st, rows = _go(w)
    unread = got[S]["evidence"]["coverage"]["unread"]
    if unread != {f"{td}/merge-train.yml": "pending"} or rc != 0:
        f.append(f"a repo with one read and one unread workflow did not name the unread one: {unread} rc {rc}")
    # Past merge-train's cadence bound (hourly cron -> 48h) the unread workflow is a finding, aged
    # from its FIRST SEEN; the read record ages too (pr-autoupdate, event-only, 7d).
    got, rc, _, _ = _go(w, state=st, at=now + dt.timedelta(hours=49))
    if rc != 1 or "merge-train.yml: no pr-token record read" not in _kinds(got):
        f.append(f"an unread hourly workflow past its 48h bound was not a finding: {got.get(td)}")
    got, rc, _, _ = _go(_world(), state=_go(_world())[2], at=now + dt.timedelta(days=8))
    if rc != 1 or "newest pr-token record is" not in _kinds(got):
        f.append(f"a read record never aged (8 days, no newer run): {got.get(td)}")
    # A workflow onboarded long after the contract is pending from FIRST SEEN, not instantly late.
    w2 = _world()
    w2.runs["merge-train.yml"] = w2.runs["merge-train.yml"][:9]
    got, rc, _, _ = _go(w2, at=now + dt.timedelta(days=60))
    if got[S]["evidence"]["coverage"]["unread"] != {f"{td}/merge-train.yml": "pending", f"{td}/pr-autoupdate.yml": "pending"} or rc != 0:
        f.append(f"a workflow first seen today was aged from CONTRACT_SINCE: {got.get(td)}")
    # R5: a run that could not start: `startup_failure` (no documented filter: counted as odd), and
    # `failure` with zero jobs.
    w = _world()
    w.add("pr-autoupdate.yml", 3, "2026-11-16T11:30:00Z", None, concl="startup_failure")
    got, rc, _, _ = _go(w)
    if rc != 1 or "cannot filter (startup_failure?)" not in _kinds(got):
        f.append(f"a startup_failure run was not a finding: {got.get(td)}")
    w = _world()
    w.add("pr-autoupdate.yml", 3, "2026-11-16T11:30:00Z", None, concl="failure")
    got, rc, _, _ = _go(w)
    if rc != 1 or "failed with no job" not in _kinds(got):
        f.append(f"a failed run with zero jobs was walked past: {got.get(td)}")
    # The log witnesses: the script echo is NOT a record; the anchored ##[notice] line is.
    w = _world()
    w.ann[10] = []
    w.logs[10] = REAL_LOG_ECHO
    got, rc, _, _ = _go(w)
    if rc != 1 or "NO pr-token record" not in _kinds(got):
        f.append(f"a token job with only the script echo in its log was not NO RECORD: {got.get(td)}")
    w.logs[10] = REAL_LOG_NOTICE
    if _go(w)[1] != 0:
        f.append("the log's ##[notice] record (second witness) was not read")
    # The newest started run decides: a newer died job is never passed over for an older record.
    w = _world()
    w.add("pr-autoupdate.yml", 2, "2026-11-16T11:00:00Z", [_job(30, _UPD, ran="setup-failed", concl="failure")], concl="failure")
    got, rc, _, _ = _go(w)
    if rc != 1 or "never reached its token step" not in _kinds(got):
        f.append(f"a newer died token job was passed over for an older record: {got.get(td)}")
    w = _world()
    w.add("pr-autoupdate.yml", 2, "2026-11-16T11:00:00Z", [_job(30, _UPD, ran="cancelled", concl="cancelled")], concl="cancelled")
    got, rc, _, _ = _go(w)
    if rc != 1 or "CANCELLED" not in _kinds(got):
        f.append(f"a cancelled token step was not reported as CANCELLED: {got.get(td)}")
    # Every did-not-look shape is exit 2.
    renamed = _world()
    renamed.jobs[1] = [{"id": 10, "name": _UPD, "conclusion": "success",
                        "steps": [{"name": _SETUP, "conclusion": "success"}, {"name": "Mint token v2", "conclusion": "success"}]}]
    norun = _world()
    norun.runs = {}
    # every reusable still there (nothing unresolved), the action renamed: only discovery can say so
    gone = _World(kit_tree={k: v.replace("actions/pr-token", "actions/push-token") for k, v in (
        ("pr-autoupdate.yml", _KIT_AUTOUPDATE), ("pr-heal.yml", _KIT_HEAL), ("merge-train.yml", _KIT_TRAIN))})
    for what, runner, slugs, dl in (("an unreadable registry", _world(), None, None), ("an EMPTY registry", _world(), (), None),
                                    ("a discovery that found no caller (action path renamed)", gone, (td,), None),
                                    ("a workflow GitHub returned ZERO runs for", norun, (td,), None),
                                    ("a token job whose token step name no longer matches", renamed, (td,), None),
                                    ("a fetch that fails everywhere", lambda cmd: (1, "boom"), (td,), None),
                                    ("a spent time budget (R6)", _world(), (td,), time.monotonic() - 1),
                                    ("a bad repo name", _world(), ("mjdevaccount/no-such-repo",), None)):
        got, rc, _, _ = _go(runner, slugs, deadline=dl)
        if rc != 2:
            f.append(f"{what} did not exit 2 (did not look): exit {rc} {[(r, x['kinds']) for r, x in got.items()]}")
    # R4-9: status=completed answering 0 while the unfiltered count holds runs is not "nothing ran"
    w = _world()
    w.fail = lambda cmd: (0, json.dumps({"total_count": 0, "workflow_runs": []})) if "status=completed&" in cmd[2] else None
    got, rc, _, _ = _go(w)
    if rc != 2 or "filter is not trusted" not in json.dumps(got):
        f.append(f"status=completed answering 0 beside runs that exist read clean: rc {rc}")
    got, _, _, _ = _go(_world(), deadline=time.monotonic() - 1)
    if "time budget" not in json.dumps(got):
        f.append("a spent budget did not say so")
    # A flipped repo falling back to the PAT is a finding (held).
    w = _world()
    w.ann[10] = [{"title": "pr-token", "message": "pr-token: source=pat mode=app reason=key-absent app=absent "
                  "repo=mjdevaccount/app workflow=x.yml job=update login=mjdevaccount"}]
    if _go(w)[1] != 1:
        f.append("a fallback to the PAT after the flip (mode=app, source=pat) was not a finding")
    return f


def _selftest_walk() -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """R3-1: the walk is LAZY and CAPPED -- never blind by volume, partial results kept, the next
    audit recovers; a never-run job does not force a deeper walk; stale / future state is cured."""
    f: list[str] = []
    td, S, now = _TD, _S, _NOW
    # 600 runs in the window across four conclusions (app: ~431 non-skipped a day).
    w = _World()
    for i in range(600):
        c = CONCLUSIONS[i % 4]
        w.add("pr-autoupdate.yml", 1000 + i, f"2026-11-16T{i // 60:02d}:{i % 60:02d}:00Z", [_job(5000 + i, _UPD)], concl=c)
        w.ann[5000 + i] = _rec()
    w.add("merge-train.yml", 200, "2026-11-16T11:11:00Z", [_job(20, _TRAIN)])
    w.ann[20] = _rec(job="train")
    got, rc, st, rows = _go(w)
    if rc != 0 or w.jobs_calls() > 2 * JOBS_CAP:
        f.append(f"a 600-run window was blind or uncapped: rc {rc}, {w.jobs_calls()} jobs calls {got.get(td)}")
    # R4-1: the claim job is undecided and 588 runs were not read -> walked_to HOLDS, the summary
    # counts the unread runs, and claim is "not looked for", never "never run"
    det = next(r for r in rows if r["repo"] == S)["evidence"]
    wd = det["detail"][td]["pr-autoupdate.yml"]
    if st["workflows"][f"{td}|pr-autoupdate.yml"]["walked_to"] is not None \
            or det["coverage"]["unread_runs"].get(f"{td}/pr-autoupdate.yml") != 600 - JOBS_CAP - LOOKUP_CAP \
            or wd["not_looked_for"] != ["claim (tier 3)"] or wd["unexercised"] \
            or det["coverage"]["not_seen"].get(f"{td}/pr-autoupdate.yml") != {
                "jobs": ["claim (tier 3)"], "read": JOBS_CAP + LOOKUP_CAP, "unread": 600 - JOBS_CAP - LOOKUP_CAP}:
        f.append(f"a capped walk with an undecided job passed its unread runs: {st['workflows'][f'{td}|pr-autoupdate.yml']} "
                 f"{det['coverage']} {wd.get('not_looked_for')} {wd.get('unexercised')}")
    # R5-8: the rare job comes from a rare TRIGGER -- the bounded lookup aims at it (runs list
    # `event=schedule`) and reads its app=failed record behind 600 newer pull_request runs
    w.trees["app"]["pr-autoupdate.yml"] = _TD_AUTOUPDATE.replace("on: {pull_request: {}}",
                                                                        "on: {pull_request: {}, schedule: [{cron: '0 6 * * *'}]}")
    w.add("pr-autoupdate.yml", 999, "2026-11-15T23:00:00Z", [_job(4999, _CLAIM)], event="schedule")
    w.ann[4999] = _rec("failed", job="claim")
    got, rc, st, rows = _go(w)
    if "app=failed" not in _kinds(got) or next(r for r in rows if r["repo"] == S)["evidence"]["coverage"]["not_seen"]:
        f.append(f"the bounded lookup did not find a rare trigger's job behind 600 newer runs: {_kinds(got)[:300]}")
    # R5-7: an annotations body that is not a list is NOT READ, never "no annotations"
    w = _world(claim=True)
    w.ann[10] = {"message": "Not Found"}
    w.logs[10] = REAL_LOG_NOTICE
    got, rc, _, _ = _go(w)
    if rc != 2 or "unqueried" not in _kinds(got):
        f.append(f"a non-list annotations body was read as 'no annotations': rc {rc} {_kinds(got)[:200]}")
    # R5-9: a record on the annotations' SECOND page is read (two token steps, a noisy job)
    w = _world(claim=True)
    w.ann[10] = [{"title": "lint", "message": f"note {i}"} for i in range(ANN_PAGE)] + _rec("failed")
    got, _, _, _ = _go(w)
    if "app=failed" not in _kinds(got):
        f.append(f"a record past the first annotations page was lost: {_kinds(got)[:200]}")
    w = _world(claim=True)  # every token job decided by the newest run: no deeper walk
    for i in range(20):
        w.add("pr-autoupdate.yml", 3000 + i, f"2026-11-15T20:{i:02d}:00Z", [_job(6000 + i, _UPD)])
    _, _, st, _ = _go(w)
    if w.jobs_calls() != 2:
        f.append(f"the walk went on after every token job was decided: {w.jobs_calls()} jobs calls, want 2")
    if st["workflows"][f"{td}|pr-autoupdate.yml"]["walked_to"] != "2026-11-16T10:00:00Z":
        f.append(f"walked_to did not advance to the newest run read once every job was decided: "
                 f"{st['workflows'][f'{td}|pr-autoupdate.yml']}")
    # a HELD walked_to never grows the read: the window is floored at one bound back (pr-autoupdate
    # is event-only: 168h), however long ago the workflow was first seen
    # 2026-11-23 IDLE (plugins, vault-api): an event-only token workflow past EVENT_MAX_H
    # in a repo that ran NO workflow since its newest record had nothing to read -- `idle`, no
    # finding. One run of ANY workflow since then and it is `stale` again.
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [_job(10, _UPD)])
    w.ann[10] = _rec()
    _, _, st0, _ = _go(w)
    later = now + dt.timedelta(days=8)
    got, rc, _, rows = _go(w, state=json.loads(json.dumps(st0)), at=later)
    unread = next(r for r in rows if r["repo"] == S)["evidence"]["coverage"]["unread"]
    wcov = next(r for r in rows if r["repo"] == S)["evidence"]["detail"][td]["pr-autoupdate.yml"]["coverage"]
    if rc != 0 or got.get(td) or unread or wcov != "idle":
        f.append(f"a quiet repo's event-only token workflow was not idle, or was printed as unread: rc {rc} "
                 f"{got.get(td)} {unread} {wcov}")
    w.add("ci.yml", 6, "2026-11-20T09:00:00Z", None, concl="skipped")  # a skipped tail: no token use
    got, rc, _, rows = _go(w, state=json.loads(json.dumps(st0)), at=later)
    if rc != 0 or got.get(td):
        f.append(f"a SKIPPED run after the newest record blocked idle (vault-api's tail): rc {rc} {got.get(td)}")
    w.add("ci.yml", 8, "2026-11-20T11:00:00Z", None, concl=None)  # in flight: it may use the token
    got, rc, _, _ = _go(w, state=json.loads(json.dumps(st0)), at=later)
    if rc != 1 or "the newest pr-token record is" not in _kinds(got):
        f.append(f"a run IN FLIGHT after the newest record was called idle: rc {rc} {got.get(td)}")
    w.runs["ci.yml"] = [r for r in w.runs["ci.yml"] if r["id"] != 8]
    w.add("ci.yml", 7, "2026-11-20T10:00:00Z", None)
    got, rc, _, _ = _go(w, state=json.loads(json.dumps(st0)), at=later)
    if rc != 1 or "the newest pr-token record is" not in _kinds(got):
        f.append(f"a repo that RAN a workflow since the newest record was called idle: rc {rc} {got.get(td)}")
    w.fail = lambda cmd: (1, "HTTP 502") if cmd[2].startswith(f"repos/{td}/actions/runs?") else None
    got, rc, _, _ = _go(w, state=json.loads(json.dumps(st0)), at=later)
    if rc != 2 or "unqueried" not in _kinds(got):
        f.append(f"an idle check GitHub did not answer was not did-not-look: rc {rc} {got.get(td)}")
    # 2026-12-04 STOOD DOWN: a busy repo (not quiet) whose token workflow ran since its newest record
    # but SKIPPED every time (Mergify repos: pr-autoupdate / merge-train) used no token -- `idle`. One
    # run of it that did not skip and it is `stale` again.
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [_job(10, _UPD)])
    w.ann[10] = _rec()
    _, _, st0, _ = _go(w)
    w.add("ci.yml", 20, "2026-11-20T09:00:00Z", None)  # the repo is busy: the quiet-repo idle cannot apply
    for i in range(5):
        w.add("pr-autoupdate.yml", 30 + i, f"2026-11-2{i}T12:00:00Z", None, concl="skipped")
    got, rc, _, rows = _go(w, state=json.loads(json.dumps(st0)), at=later)
    wcov = next(r for r in rows if r["repo"] == S)["evidence"]["detail"][td]["pr-autoupdate.yml"]["coverage"]
    if rc != 0 or got.get(td) or wcov != "idle":
        f.append(f"a token workflow that SKIPPED every run since its record was not idle: rc {rc} {got.get(td)} {wcov}")
    w.add("pr-autoupdate.yml", 40, "2026-11-23T12:00:00Z", None)  # it RAN once: the token was due, unread
    got, rc, _, _ = _go(w, state=json.loads(json.dumps(st0)), at=later)
    if rc != 1 or "the newest pr-token record is" not in _kinds(got):
        f.append(f"a token workflow that RAN since its record was called stood down: rc {rc} {got.get(td)}")
    f += _selftest_unused(td, S, now)
    f += _selftest_progress(td, S, now)
    w = _world()
    _, _, st, _ = _go(w)
    w.calls.clear()
    _go(w, state=st, at=now + dt.timedelta(days=20))
    want = "pr-autoupdate.yml/runs?status=completed&created=%3E%3D2026-11-29T12:00:00Z"
    if not any(want in c[2] for c in w.calls if len(c) > 2):
        f.append(f"a held walk was not floored one bound back: {[c[2] for c in w.calls if 'status=completed&' in c[2]][:2]}")
    # R4-4: two jobs of ONE run keyed to the same token job (a matrix caller, static name) -- the
    # first (clean) never hides the second (app=failed)
    w = _world()
    w.jobs[1] = [_job(10, _UPD), _job(12, _UPD)]
    w.ann[12] = _rec("failed")
    got, rc, _, _ = _go(w)
    if rc != 1 or "app=failed" not in _kinds(got):
        f.append(f"a second same-named job in one run was hidden by the first: rc {rc} {got.get(td)}")
    # Partial: the 3rd jobs call fails -> the decided update job is KEPT, walked_to advances, only
    # the undecided remainder is named; the next audit recovers (not blind).
    w = _world()
    w.add("pr-autoupdate.yml", 2, "2026-11-16T11:00:00Z", [{"id": 31, "name": "ci / x", "conclusion": "success", "steps": []}])
    n = {"jobs": 0}

    def flaky(cmd):
        if "/runs/1/jobs" in " ".join(cmd):
            n["jobs"] += 1
            return 1, "HTTP 502"
        return None
    w.fail = flaky
    got, rc, st, _ = _go(w)
    err = got.get(td, {}).get("evidence", {}).get("error", "")
    if rc != 2 or "undecided: claim (tier 3), update armed PRs" not in err \
            or st["workflows"][f"{td}|pr-autoupdate.yml"]["walked_to"] is not None:
        f.append(f"a walk failing midway lost what it read, or moved walked_to past the unread run: {err} "
                 f"{st['workflows'].get(f'{td}|pr-autoupdate.yml')}")
    w.fail = lambda cmd: (1, "HTTP 403 rate limit") if "/runs?" in cmd[2] else None
    _, rc, st2, _ = _go(w, state=st)
    w.fail = lambda cmd: None
    got, rc, _, _ = _go(w, state=st2, at=now + dt.timedelta(hours=1))
    if rc != 0 or td in got:
        f.append(f"the audit after a blind one did not recover: rc {rc} {got.get(td)}")
    # A job seen only in a run behind the last read (created earlier, completed later) is read.
    w = _world("minted")
    _, _, st1, _ = _go(w)
    w.add("pr-autoupdate.yml", 5, "2026-11-16T09:30:00Z", [_job(50, _CLAIM)])
    w.ann[50] = _rec("minted", job="claim")
    _, rc, _, rows = _go(w, state=st1, at=now + dt.timedelta(hours=1))
    det = next(r for r in rows if r["repo"] == S)["evidence"]["detail"][td]["pr-autoupdate.yml"]
    if rc != 0 or det["unexercised"] or "claim (tier 3)" not in det["jobs"]:
        f.append(f"a token job seen only in a run behind the last read was lost: {det.get('unexercised')} rc {rc}")
    # R3-4: a carried finding for a job ci-kit renamed away is DROPPED, not permanent.
    st = copy.deepcopy(_go(_world())[2])
    st["keys"][f"{td}|pr-autoupdate.yml|old update name"] = {"at": "2026-11-16T09:00:00Z", "run": "u", "records": [],
                                                             "findings": ["pr-autoupdate.yml: OLD FINDING"]}
    got, rc, st3, _ = _go(_world(), state=st)
    if rc != 0 or "OLD FINDING" in json.dumps(got) or any("old update name" in k for k in st3["keys"]):
        f.append(f"a carried finding for a job that no longer exists did not clear: rc {rc}")
    # ... and a job's own verdict ages out with its findings (the claim job died 8 days ago).
    st = copy.deepcopy(st3)
    st["keys"][f"{td}|pr-autoupdate.yml|claim (tier 3)"] = {"at": "2026-11-08T09:00:00Z", "run": "u", "records": [],
                                                            "findings": ["pr-autoupdate.yml: OLD DIED"]}
    got, rc, _, _ = _go(_world(), state=st)
    if rc != 0 or "OLD DIED" in json.dumps(got):
        f.append(f"a job verdict older than its bound still carried its finding: rc {rc}")
    # R3-5: a walked_to in the FUTURE would suppress every read; it is a state error and the live
    # app=failed is still read.
    st = copy.deepcopy(st3)
    st["workflows"][f"{td}|pr-autoupdate.yml"]["walked_to"] = "2027-01-01T00:00:00Z"
    got, rc, _, _ = _go(_world("failed"), state=st)
    if rc != 1 or "FUTURE timestamp" not in json.dumps(got[S]["kinds"]) or "app=failed" not in _kinds(got):
        f.append(f"a future walked_to suppressed the live read: rc {rc} {got[S]['kinds']}")
    return f


def _selftest_progress(td: str, S: str, now: dt.datetime) -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """2026-11-27 A HELD WINDOW MAKES PROGRESS (app relock.yml: 17 green runs, the token job
    skipped in each, 13 read per audit from the same newest end -> held 11 days, "no pr-token record
    read since first seen"). Carried cleared runs are not read again, so audits walk further back
    until the window is read: then `unused` is believed. Both directions: a cleared run never hides
    an older run where the job RAN, a re-run attempt is read again, a cleared key GitHub did not
    list never lowers `unread`, and a token job added since voids the carried map."""
    f: list[str] = []
    skip = {"id": 0, "name": _UPD, "conclusion": "skipped", "steps": []}

    def cov(rows: list[dict]) -> str:
        return next(r for r in rows if r["repo"] == S)["evidence"]["detail"][td]["pr-autoupdate.yml"]["coverage"]

    def busy(old_job: dict | None = None) -> _World:
        w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
        if old_job is not None:  # one OLD run, beneath the green ones, where the token job RAN
            w.add("pr-autoupdate.yml", 1, "2026-11-16T00:00:00Z", [old_job])
        for i in range(40):
            w.add("pr-autoupdate.yml", 100 + i, f"2026-11-16T{1 + i // 4:02d}:{(i % 4) * 10:02d}:00Z",
                  [dict(skip, id=1000 + i)])
        return w

    w = busy()
    _, rc, st, rows = _go(w)
    if cov(rows) == "unused":
        f.append("the FIRST audit of a window past the cap called its token job `unused` (it read only part of it)")
    states, jobs_reads = [cov(rows)], [w.jobs_calls()]
    for _ in range(5):  # same `now`: no run ages out; only the carried cleared runs can make progress
        before = w.jobs_calls()
        _, rc, st, rows = _go(w, state=json.loads(json.dumps(st)))
        states.append(cov(rows))
        jobs_reads.append(w.jobs_calls() - before)
        if states[-1] == "unused":
            break
    if states[-1] != "unused" or rc != 0:
        f.append(f"40 green runs that skipped the token job never became `unused` over {len(states)} audits: "
                 f"{states} (jobs reads {jobs_reads})")
    read_twice = [rid for rid in range(100, 140)
                  if sum(1 for c in w.calls if f"/runs/{rid}/jobs" in " ".join(c)) > 1]
    if read_twice:
        f.append(f"a cleared run's jobs were read again by a later audit: runs {read_twice[:5]}")
    # ... and the walk then moved on: walked_to past the window, the carried map still bounded by it
    wf = st["workflows"].get(f"{td}|pr-autoupdate.yml") or {}
    if not wf.get("walked_to") or len((wf.get("clear") or {}).get("runs") or {}) > 40:
        f.append(f"after the window was read, walked_to did not move or the cleared map grew past it: {wf}")

    # a cleared run never HIDES an older one where the token job ran: the walk reaches it and decides it
    w = busy(_job(10, _UPD))
    w.ann[10] = _rec(app="failed", source="pat", mode="pat")
    _, _, st, rows = _go(w)
    for _ in range(5):
        got, rc, st, rows = _go(w, state=json.loads(json.dumps(st)))
        if cov(rows) != "unused" and "app=failed" in _kinds(got):
            break
    if cov(rows) == "unused" or "app=failed" not in _kinds(got):
        f.append(f"green cleared runs hid an older run where the token job RAN with app=failed: {cov(rows)} {_kinds(got)}")

    # a RE-RUN of a cleared run (new attempt, the job ran this time) is read again, not believed cleared
    w = busy()
    _, _, st, _ = _go(w)
    st = json.loads(json.dumps(st))
    for r in w.runs["pr-autoupdate.yml"]:
        if r["id"] == 139:  # the newest: read and cleared by the first audit
            r["run_attempt"] = 2
    w.jobs[139] = [_job(1139, _UPD)]
    w.ann[1139] = _rec()
    got, rc, _, rows = _go(w, state=st)
    if cov(rows) != "read" or rc != 0:
        f.append(f"a re-run (attempt 2) of a cleared run, where the token job ran, was not read: {cov(rows)} rc {rc}")

    # a carried cleared key GitHub did NOT list this walk never lowers `unread`
    clear = {f"{9000 + i}:1": {"at": "2026-11-16T05:00:00Z", "run": "x", "unused": ["update armed PRs"]}
             for i in range(40)}
    got = read_workflow(busy(), td, "pr-autoupdate.yml", {"update armed PRs"}, {TOKEN_STEP}, {"update armed PRs"},
                        now - dt.timedelta(days=7), True, now, (), clear)
    if got["unread"] == 0 or any(d.get("unused") for d in got["decided"].values()):
        f.append(f"cleared keys for runs GitHub did not list lowered `unread`: {got['unread']} {got['decided']}")

    # a token job ADDED since voids the carried map: its runs were never looked at for that job. The
    # NEWEST run (read and cleared by the first audit) is read again -- and an entry older than the
    # window is not carried on
    w = busy()
    _, _, st, _ = _go(w)
    st = json.loads(json.dumps(st))
    st["workflows"][f"{td}|pr-autoupdate.yml"]["clear"]["jobs"] = ["some job since renamed"]
    _, _, st, _ = _go(w, state=st)
    if sum(1 for c in w.calls if "/runs/139/jobs" in " ".join(c)) != 2:
        f.append("a carried cleared map for another set of token jobs was believed: the newest run was not read again")
    st = json.loads(json.dumps(st))
    st["workflows"][f"{td}|pr-autoupdate.yml"]["clear"]["runs"]["8888:1"] = {"at": "2026-11-01T00:00:00Z",
                                                                             "run": "x", "unused": []}
    _, _, st, _ = _go(w, state=st)
    if "8888:1" in st["workflows"][f"{td}|pr-autoupdate.yml"]["clear"]["runs"]:
        f.append("a cleared entry older than the walk's window was carried on")

    # reviewer 2026-11-27 F1: a token step that RAN under a name `expected` does not hold (a matrix
    # suffix) is never cleared -- its finding stands on every audit, not on the first one only
    w = busy()
    w.add("pr-autoupdate.yml", 140, "2026-11-16T11:00:00Z", [_job(1140, "update / update armed PRs (3.12)")])
    w.ann[1140] = _rec(app="failed", source="pat", mode="pat")
    st, seen = None, []
    for _ in range(4):
        got, rc, st, rows = _go(w, state=json.loads(json.dumps(st)) if st else None)
        seen.append("app=failed" in _kinds(got))
    if not all(seen):
        f.append(f"a token step under an unexpected job name was cleared and its app=failed finding went quiet: {seen}")

    # reviewer 2026-11-27 F2: an AIMED run of a conclusion `counted` does not hold (startup_failure)
    # is read but never lowers `unread` -- and a carried key for it is never SEEN from `clear`
    def aimed_world() -> _World:
        w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
        for i in range(15):
            w.add("pr-autoupdate.yml", 200 + i, f"2026-11-16T{1 + i // 4:02d}:{(i % 4) * 10:02d}:00Z",
                  [dict(skip, id=2000 + i)])
        w.add("pr-autoupdate.yml", 299, "2026-11-16T00:30:00Z", [], concl="startup_failure", event="workflow_dispatch")
        return w
    for carried in ({}, {"299:1": {"at": "2026-11-16T00:30:00Z", "run": "x", "unused": ["update armed PRs"]}}):
        got = read_workflow(aimed_world(), td, "pr-autoupdate.yml", {"update armed PRs"}, {TOKEN_STEP},
                            {"update armed PRs"}, now - dt.timedelta(days=7), True, now,
                            ("pull_request", "workflow_dispatch"), carried)
        if got["unread"] == 0 or any(d.get("unused") for d in got["decided"].values()):
            f.append(f"an aimed startup_failure run lowered `unread` (carried {sorted(carried)}): "
                     f"read {got['read']} unread {got['unread']} {sorted(got['decided'])}")
    return f


def _selftest_unused(td: str, S: str, now: dt.datetime) -> list[str]:  # noqa: PLR0915 -- a selftest: one fixture sequence
    """2026-11-23 UNUSED (app, ledger relock.yml): green runs whose token job was
    skipped -- the token was not needed -- are `unused`, never `stale`; a failed run never says so,
    and a live real record always wins over a newer `unused`."""
    f: list[str] = []
    skip = {"id": 0, "name": _UPD, "conclusion": "skipped", "steps": []}

    def cov(rows: list[dict]) -> tuple[str, dict]:
        ev = next(r for r in rows if r["repo"] == S)["evidence"]
        return ev["detail"][td]["pr-autoupdate.yml"]["coverage"], ev["coverage"]["unread"]

    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [dict(skip, id=10)])
    got, rc, st0, rows = _go(w)
    if rc != 0 or got.get(td) or cov(rows) != ("unused", {}):
        f.append(f"a green run whose token job was SKIPPED was not `unused`: rc {rc} {got.get(td)} {cov(rows)}")
    ex = next(r for r in rows if r["repo"] == S)["evidence"]["detail"][td]["pr-autoupdate.yml"]["unexercised"]
    if "update armed PRs" not in ex:  # not needed is not exercised: the gate's question stays open
        f.append(f"an `unused` token job was not listed unexercised: {ex}")
    w.add("pr-autoupdate.yml", 2, "2026-11-22T10:00:00Z", [dict(skip, id=20)])
    got, rc, _, rows = _go(w, state=json.loads(json.dumps(st0)), at=now + dt.timedelta(days=8))
    if rc != 0 or got.get(td) or cov(rows) != ("unused", {}):
        f.append(f"a week of green relock runs with the token job skipped read as stale: rc {rc} {got.get(td)} {cov(rows)}")
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [dict(skip, id=10)], concl="failure")
    _, _, _, rows = _go(w)
    if cov(rows)[0] == "unused":
        f.append("a FAILED run's skipped token job was called `unused` (the failure may have skipped it)")
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [_job(10, _UPD, ran="skipped")])
    got, rc, _, rows = _go(w)
    if rc != 0 or cov(rows)[0] != "unused":
        f.append(f"a green job whose token step its own `if:` skipped was not `unused`: rc {rc} {cov(rows)}")
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [_job(10, _UPD)])
    w.ann[10] = _rec()
    w.add("pr-autoupdate.yml", 2, "2026-11-16T11:00:00Z", [dict(skip, id=20)])
    got, rc, st, rows = _go(w)
    if cov(rows)[0] != "read" or st["keys"][f"{td}|pr-autoupdate.yml|update armed PRs"].get("unused"):
        f.append(f"a newer `unused` hid a real record read in the same walk: {cov(rows)}")
    w.add("pr-autoupdate.yml", 3, "2026-11-17T10:00:00Z", [dict(skip, id=30)])
    _, _, st, _ = _go(w, state=st, at=now + dt.timedelta(days=1))  # walked_to -> 11-17T10: run 1 leaves the window
    w.add("pr-autoupdate.yml", 4, "2026-11-18T10:00:00Z", [dict(skip, id=40)])
    _, _, st, rows = _go(w, state=st, at=now + dt.timedelta(days=2))
    if cov(rows)[0] != "read" or st["keys"][f"{td}|pr-autoupdate.yml|update armed PRs"].get("unused"):
        f.append(f"a newer `unused` overwrote a LIVE carried real record: {cov(rows)}")
    # an EXPIRED real record never blocks `unused` (relock pushed once, weeks ago) -- reviewer F2
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [_job(10, _UPD)])
    w.ann[10] = _rec()
    _, _, st, _ = _go(w)
    w.add("pr-autoupdate.yml", 2, "2026-11-24T10:00:00Z", [dict(skip, id=20)])
    got, rc, _, rows = _go(w, state=st, at=now + dt.timedelta(days=8))
    if rc != 0 or cov(rows)[0] != "unused":
        f.append(f"an EXPIRED real record blocked `unused`: rc {rc} {got.get(td)} {cov(rows)}")
    # one job read, another skipped: `read`, never `unused` (reviewer F2: all, not any)
    w = _world()
    w.add("pr-autoupdate.yml", 2, "2026-11-16T10:30:00Z", [dict(skip, id=21, name=_CLAIM)])
    _, _, _, rows = _go(w)
    if cov(rows)[0] != "read":
        f.append(f"one live real job beside an `unused` one was not `read`: {cov(rows)}")
    # a skipped job whose name is a token job ELSEWHERE (merge-train's) is not this workflow's (F4)
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [dict(skip, id=10, name="x / merge train")])
    _, _, _, rows = _go(w)
    if cov(rows)[0] == "unused":
        f.append("a skipped job this workflow does not run as a token job made it `unused`")
    # reviewer F1: green runs past the cap skipping the job do NOT hide an UNREAD run where it ran
    # and failed -- not `unused`, and not_seen still names the job
    w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
    w.add("pr-autoupdate.yml", 1, "2026-11-16T00:00:00Z", [_job(10, _UPD)])
    w.ann[10] = _rec(app="failed", source="pat", mode="pat")
    for i in range(40):
        w.add("pr-autoupdate.yml", 100 + i, f"2026-11-16T{1 + i // 4:02d}:{(i % 4) * 10:02d}:00Z", [dict(skip, id=1000 + i)])
    _, _, _, rows = _go(w)
    seen = next(r for r in rows if r["repo"] == S)["evidence"]["coverage"]["not_seen"]
    if cov(rows)[0] == "unused" or f"{td}/pr-autoupdate.yml" not in seen:
        f.append(f"green runs past the cap that skipped a token job hid an UNREAD run where it ran: {cov(rows)} {seen}")
    got = read_workflow(w, td, "pr-autoupdate.yml", {"update armed PRs"}, {TOKEN_STEP}, {"update armed PRs"},
                        now - dt.timedelta(days=7), False, now)
    if got["unread"] == 0 or any(d.get("unused") for d in got["decided"].values()):
        f.append(f"the walk returned an `unused` verdict with runs left unread: {got['unread']} {got['decided']}")
    st = _go(w)[2]  # ... nor does an `unused` CARRIED from an earlier, fully read audit
    st["keys"][f"{td}|pr-autoupdate.yml|update armed PRs"] = {"at": "2026-11-16T11:30:00Z", "run": "x",
                                                               "findings": [], "records": [], "unused": True}
    _, _, _, rows = _go(w, state=st)
    if cov(rows)[0] == "unused":
        f.append(f"a CARRIED `unused` hid runs left unread this audit: {cov(rows)}")
    return f


def _selftest_state() -> list[str]:
    """The carried state (R3): its own file, written atomically by the caller; every blind audit
    returns it unchanged; a corrupt file is a loud reset, its bytes kept aside, never overwritten."""
    f: list[str] = []
    td, S, now = _TD, _S, _NOW

    def world(source: str, app: str) -> _World:
        w = _World(td_tree={"pr-autoupdate.yml": _TD_AUTOUPDATE})
        w.add("pr-autoupdate.yml", 1, "2026-11-16T10:00:00Z", [_job(10, _UPD)])
        w.ann[10] = _rec(app, source=source, mode=source)
        return w
    _, s1 = gather(world("pat", "absent"), [td], None, now, owner=_FX_OWNER)
    blind = world("app", "minted")
    blind.fail = lambda cmd: (1, "HTTP 403") if "/runs?" in cmd[2] else None
    for what, args in (("a run read that went blind", (blind, [td])), ("an unreadable registry", (blind, None)),
                       ("an empty registry", (blind, []))):
        rows, s2 = gather(args[0], args[1], s1, now + dt.timedelta(hours=1), owner=_FX_OWNER)
        if s2["repos"] != s1["repos"]:
            f.append(f"{what} lost the carried known source: {s2['repos']}")
    w3 = world("app", "minted")
    w3.add("pr-autoupdate.yml", 2, "2026-11-16T13:00:00Z", [_job(11, _UPD)])
    w3.ann[11] = _rec("minted", source="app", mode="app")
    rows, s3 = gather(w3, [td], s2, now + dt.timedelta(hours=2), owner=_FX_OWNER)
    ch = [c["what"] for c in next(r for r in rows if r["repo"] == S)["evidence"]["changed"]]
    if ch != ["app pat->app"]:
        f.append(f"pat -> (blind) -> app was not a change: {ch}")
    rows, s4 = gather(w3, [td], s3, now + dt.timedelta(hours=3), owner=_FX_OWNER)
    rows5, _ = gather(w3, [td], s4, now + dt.timedelta(hours=CHANGE_KEEP_H + 3), owner=_FX_OWNER)
    if len(next(r for r in rows if r["repo"] == S)["evidence"]["changed"]) != 1 or \
            next(r for r in rows5 if r["repo"] == S)["evidence"]["changed"]:
        f.append("a source change was lost to the logon catch-up's second run, or never expired")
    if s1 is s3 or gather(world("pat", "absent"), [td], s1, now, owner=_FX_OWNER)[1] is s1:
        f.append("gather() mutated or returned its input state (a crash before save would keep half a change)")
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "s.json"
        if load_state(p) != (empty_state(), None):
            f.append("a missing state file was not a fresh state without error")
        p.write_text(json.dumps(s3)[:40], encoding="utf-8")  # truncated mid-write by an old non-atomic writer
        st, err = load_state(p)
        copies = sorted(pathlib.Path(d).glob("s.json.corrupt-*"))
        if st != empty_state() or not err or len(copies) != 1 or not p.exists():
            f.append(f"a truncated state file was not a loud reset, its bytes copied aside and the file left in place: {err}")
        load_state(p)  # the same corruption again (a crash before the next save): no second copy
        p.write_text("[]", encoding="utf-8")  # valid JSON, not a state: as loud, and a NEW copy
        if load_state(p)[1] is None:
            f.append("a state file of the wrong shape was accepted")
        copies2 = sorted(pathlib.Path(d).glob("s.json.corrupt-*"))
        if len(copies2) != 2 or copies[0].read_bytes() != json.dumps(s3)[:40].encode():
            f.append(f"a second corruption overwrote the first copy, or the same one was copied twice: {[c.name for c in copies2]}")
        rows, _ = gather(world("pat", "absent"), [td], st, now, state_error=err, owner=_FX_OWNER)
        if not any("state file unreadable" in k for k in next(r for r in rows if r["repo"] == S)["kinds"]):
            f.append("a reset state was not said on the summary row")
        p.write_text("{", encoding="utf-8")
        before = sorted(pathlib.Path(d).glob("s.json.corrupt-*"))
        if load_state(p, keep=False)[1] is None or not p.exists() or sorted(pathlib.Path(d).glob("s.json.corrupt-*")) != before:
            f.append("load_state(keep=False) (the gate's read) wrote a copy or accepted a broken file")
    return f


def _exit(rows: list[dict]) -> int:
    """an audit's verdict over these rows (unqueried -> 2, any kind -> 1). Selftest only."""
    if any("unqueried" in r["kinds"] for r in rows):
        return 2
    return 1 if any(r["kinds"] for r in rows) else 0


