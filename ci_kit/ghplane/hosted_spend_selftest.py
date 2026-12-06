"""hosted_spend's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`hosted_spend.selftest()` calls `run()`.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import tempfile

from ci_kit.ghplane.hosted_spend import (
    UNDELIVERED,
    _load,
    net_view,
    over_days,
    over_kind,
    page,
    read_window,
    window,
)
from ci_kit.ghplane.hosted_spend import (
    run as spend_run,
)


def g(repo, gross, day="2026-11-11", sku="Actions Linux"):
    return {"product": "actions", "sku": sku, "repositoryName": repo, "quantity": 1,
            "grossAmount": gross, "date": f"{day}T00:00:00Z"}


def n(repo, gross, net, day, sku="Actions Linux", product="actions"):
    return {"product": product, "sku": sku, "repositoryName": repo, "quantity": 1,
            "grossAmount": gross, "netAmount": net, "date": f"{day}T00:00:00Z"}


def row(over, public_unknown=False):
    ev = {"spend_over": over}
    if public_unknown:
        ev["public_unknown"] = True
    return {"kinds": [], "evidence": ev}


D11 = dt.date(2026, 11, 11)
D28 = dt.date(2026, 11, 28)
# a SUBSET of one day's bill: svc-a $1.73, app $0.91, lib-pub PUBLIC $1.52
NOV11 = [g("svc-a", 1.50), g("svc-a", 0.23, sku="Actions Windows"), g("app", 0.91),
         g("lib-pub", 1.15), g("lib-pub", 0.37, sku="Actions Windows"),
         {**g("x", 50.0), "sku": "Actions storage"}]
O2 = {"2026-11-09": "hosted-spend OVER: $6.60 x", "2026-11-11": "hosted-spend OVER: $2.64 y"}


def _over() -> list[str]:
    """The dollar line: OVER at exactly $1.00, public repos free, the 7-day window."""
    f: list[str] = []
    d11, nov11 = D11, NOV11
    spend, k = over_kind(nov11, d11, {"lib-pub"})
    if not (spend == 2.64 and k and k.startswith("hosted-spend OVER: $2.64 gross on private repos on 2026-11-11")
            and "(svc-a $1.73, app $0.91)" in k):
        f.append(f"11-11's $2.64 private gross was not OVER with svc-a named: {spend} {k}")
    if over_kind([g("a", 1.00)], d11, set())[1] or not over_kind([g("a", 1.01)], d11, set())[1]:
        f.append("the line does not sit at exactly $1.00 (1.00 clean, 1.01 OVER)")
    if over_kind([g("p", 9.0)], d11, {"p"})[1]:
        f.append("a public repo's gross was counted as spend")
    # the window: 7 complete days ending yesterday; the 1st reads two months; one unread month = None
    if window(dt.date(2026, 12, 1))[0] != dt.date(2026, 11, 25) or len(window(d11)) != 7:
        f.append("the window is not the 7 days ending yesterday")
    asked: list[str] = []

    def fetch(p):
        asked.append(p)
        return {"usageItems": [g("a", 2.0, "2026-11-30")]} if "month=11" in p else {"usageItems": []}
    got = read_window(fetch, "o", dt.date(2026, 12, 1))
    if not (len(asked) == 2 and "year=2026&month=11" in asked[0] and "month=12" in asked[1] and len(got) == 1):
        f.append(f"the 1st did not read both months: {asked}")
    if read_window(lambda p: None if "month=12" in p else {"usageItems": []}, "o", dt.date(2026, 12, 1)) is not None:
        f.append("one unreadable month read as a clean window")
    items = nov11 + [g("app", 0.30, "2026-11-10"), g("app", 5.0, "2026-11-04"),
                     g("app", 9.0, "2026-11-12")]   # 11-04 outside, 11-12 is today (partial)
    od = over_days(items, d11, {"lib-pub"})
    if list(od) != ["2026-11-11"]:
        f.append(f"over_days read outside the window or counted a clean/partial day: {list(od)}")
    return f


def _net() -> list[str]:
    """The NET line: every billing repo named, the month, the gross-only repos."""
    f: list[str] = []
    d28 = D28
    # net_view: a SUBSET of a real month's bill. The per-repo view listed lib-pub's $36.51 GROSS;
    # it billed $0. infra's $0.01 is a charge and is named.
    bill = [n("tools", 1.45, 1.45, "2026-11-28", "Actions Windows"), n("app", 0.23, 0.23, "2026-11-28"),
            n("infra", 0.01, 0.01, "2026-11-28"), n("lib-pub", 3.10, 0.0, "2026-11-28"),
            n("tools", 30.0, 25.0, "2026-11-07", "Actions Windows"), n("lib-pub", 33.41, 0.0, "2026-11-08"),
            n("ci-kit", 17.53, 0.0, "2026-11-08"), n("lib-b", 0.81, 0.21, "2026-11-27"),
            n("app", 9.0, 9.0, "2026-11-29"), n("app", 7.0, 7.0, "2026-10-30"),
            n("", 4.0, 4.0, "2026-11-20", "Copilot Business", "copilot"), n("docs", 0.06, 0.06, "2026-11-03")]
    ev, k = net_view(bill, d28, {"lib-pub", "ci-kit"})
    want = ("billing NET: $1.69 net on 2026-11-28 (tools $1.45, app $0.23, infra $0.01); "
            "Nov 1-28 $30.96 net (tools $26.45, (no repo) $4.00, app $0.23, lib-b $0.21, "
            "docs $0.06, infra $0.01); GitHub's per-repo view is GROSS $90.60, $0 net on lib-pub (public) $36.51, "
            "ci-kit (public) $17.53")
    if k != want:
        f.append(f"net_view did not name every billing repo, the month, and the gross-only repos:\n {k}\n {want}")
    if ev.get("mtd_net_by_repo", {}).get("app") != 0.23:
        f.append(f"net_view counted a day after `day` or another month: {ev}")
    ev0, k0 = net_view([n("lib-pub", 3.0, 0.0, "2026-11-28"), n("x", 0.004, 0.004, "2026-11-28"),
                        n("app", 5.0, 5.0, "2026-11-02")], d28, {"lib-pub"})
    if k0 is not None or ev0.get("mtd_net_usd") != 5.0:
        f.append(f"a day with no net dollar was a finding, or the month was lost: {k0} {ev0}")
    _, k1 = net_view([n("infra", 0.01, 0.01, "2026-11-28")], d28, set())
    if not (k1 and k1.startswith("billing NET: $0.01 net on 2026-11-28 (infra $0.01)")):
        f.append(f"a lone $0.01 charge was not a finding naming its repo: {k1}")
    _, k3 = net_view([n(r, 0.004, 0.004, "2026-11-28") for r in "abc"], d28, set())
    if not (k3 and "(+3 repo(s) under 1c)" in k3):
        f.append(f"sub-cent charges summed to a finding naming nobody: {k3}")
    if k and k.startswith(UNDELIVERED):
        f.append("the NET kind would read as blind (exit 2) instead of a finding")
    return f


def _paging_sends(td: pathlib.Path, sent: list, ok) -> tuple[list[str], int]:
    """One page per new OVER day, the job split rides it, failed sends retry, an unread public list holds."""
    f: list[str] = []
    o2 = O2
    st = td / "s.json"
    r = row(o2)
    page(r, st, ok)
    page(row(o2), st, ok)
    if not (len(sent) == 1 and sent[0][0].endswith("2026-11-11 (+1 earlier day(s))")
            and "$6.60" in sent[0][1] and "$2.64" in sent[0][1] and r["evidence"].get("paged")):
        f.append(f"two OVER days did not page together, once: {sent}")
    # reviewer 638 #1: a day the workstation never ran for still pages when it comes back
    page(row({**o2, "2026-11-12": "hosted-spend OVER: $1.20 z"}), st, ok)
    if len(sent) != 2 or "$1.20" not in sent[1][1] or "$2.64" in sent[1][1]:
        f.append(f"a later OVER day did not page alone: {sent[1:]}")
    # yesterday's job split rides the page (hosted_minutes.name_jobs writes jobs_named)
    rj = row({**o2, "2026-11-13": "hosted-spend OVER: $2.18 w"})
    rj["evidence"]["jobs_named"] = ["Windows 2026-11-13: tools jobs: CI / powershell-lint 190 min x23"]
    page(rj, st, ok)
    if len(sent) != 3 or "CI / powershell-lint 190 min x23" not in sent[2][1]:
        f.append(f"the job split did not ride the spend page: {sent[2:]}")
    # a failed send: a KIND on the row, state untouched, the same days page on the next run
    st2 = pathlib.Path(td) / "f.json"
    r = row(o2)
    page(r, st2, lambda t, m: (False, "ssh: timeout"))
    if st2.exists() or not any(k.startswith("hosted-spend PAGE NOT SENT: ssh: timeout (2 day(s)") for k in r["kinds"]):
        f.append(f"a failed send was not a kind, or moved the state: {r['kinds']}")
    r = row(o2)

    def boom(t, m):
        raise ImportError("no pager module")
    page(r, st2, boom)
    if not any("pager crashed ImportError" in k for k in r["kinds"]):
        f.append(f"a raising pager was not a failed send: {r['kinds']}")
    n = len(sent)
    page(row(o2), st2, ok)
    if len(sent) != n + 1 or "$6.60" not in sent[-1][1]:
        f.append("the failed days did not page on the next run")
    # clean window, billing unread: nothing sent, nothing said (unqueried is the row's own kind)
    r1, r2 = row({}), row(None)
    page(r1, st2, ok)
    page(r2, st2, ok)
    if len(sent) != n + 1 or r1["kinds"] or r2["kinds"]:
        f.append("a clean or unread window paged or spoke")
    # public list unread: not sent THAT run, a kind; the next run (list read) sends it
    st3 = pathlib.Path(td) / "p.json"
    r = row(o2, public_unknown=True)
    page(r, st3, ok)
    if len(sent) != n + 1 or not any("public repo list unread" in k for k in r["kinds"]) or st3.exists():
        f.append(f"an unread public list paged, or said nothing: {r['kinds']}")
    page(row(o2), st3, ok)
    if len(sent) != n + 2:
        f.append("a day held for an unread public list never paged")
    return f, n


def _paging_state(td: pathlib.Path, sent: list, ok, n: int) -> list[str]:
    """Corrupt state is a KIND and pages the window; run() finds the minutes row; every kind is blind-prefixed."""
    f: list[str] = []
    o2 = O2
    # reviewer 638 #2: corrupt state is a KIND and pages the window (a repeat beats a miss),
    # then the state is whole again
    for bad in ("{not json", "[]", '{"paged_day": 7}', '{"paged_day": "z"}', '{"paged_day": "2062-11-11"}'):
        st4 = pathlib.Path(td) / "c.json"
        st4.write_text(bad, encoding="utf-8")
        r = row(o2)
        page(r, st4, ok)
        if not any(k.startswith("hosted-spend PAGE STATE UNREADABLE") for k in r["kinds"]) or \
                _load(st4) != ("2026-11-11", None):
            f.append(f"corrupt state {bad!r} was silent or stayed corrupt: {r['kinds']}")
    if len(sent) != n + 7:
        f.append("corrupt state did not page the window")
    st5 = pathlib.Path(td) / "c2.json"
    st5.write_text("{oops", encoding="utf-8")
    r = row({})
    page(r, st5, ok)
    if not r["kinds"] or _load(st5) != ("", None):
        f.append("corrupt state on a clean window was silent or not repaired")
    st5.write_bytes(b'\xef\xbb\xbf{"paged_day": "2026-11-11"}')
    if _load(st5) != ("2026-11-11", None):
        f.append("a BOM-seeded state file read as unreadable (it would re-page the window)")
    # run(): finds the minutes row; a crash on a CLEAN day is a kind; no minutes row is a no-op
    def crash(*a):
        raise RuntimeError("boom")
    clean = {"workflow": "hosted-minutes", "kinds": [], "evidence": {"spend_over": {}}}
    spend_run([{"workflow": "x", "kinds": []}, clean], st5, ok, _page=crash)
    if clean["kinds"] != [f"{UNDELIVERED} NOT CHECKED: crashed RuntimeError: boom"]:
        f.append(f"a crash on a clean day was not an undelivered kind: {clean['kinds']}")
    other = {"workflow": "x", "kinds": []}
    spend_run([other], st5, ok, _page=crash)
    if other["kinds"]:
        f.append("run() touched a row that is not the minutes row")
    n2 = len(sent)
    spend_run([{"workflow": "hosted-minutes", "kinds": [], "evidence": {"spend_over": {"2026-11-12": "k"}}}],
        pathlib.Path(td) / "r.json", ok)
    if len(sent) != n2 + 1:
        f.append("run() did not page an OVER minutes row")
    # every kind page() can write is UNDELIVERED-prefixed, so the audit reads it as blind
    for k in r["kinds"] + clean["kinds"]:
        if not k.startswith(UNDELIVERED):
            f.append(f"a page kind escapes the blind prefix: {k}")
    return f


def run() -> list[str]:
    f = _over() + _net()
    with tempfile.TemporaryDirectory() as td:
        sent: list[tuple[str, str]] = []

        def ok(t, m):
            sent.append((t, m))
            return True, ""
        got, n = _paging_sends(pathlib.Path(td), sent, ok)
        f += got + _paging_state(pathlib.Path(td), sent, ok, n)
    return f
