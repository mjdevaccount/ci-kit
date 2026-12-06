"""The dollar line: PAGE when a UTC day's gross hosted-Actions spend on PRIVATE repos passes a budget.

WHY. A month's hosted-Actions bill is first heard about from GitHub's budget email when the only
other signal is a minutes-over-budget line in a report: a line is read, not delivered. So one
number pages: private gross $ for a UTC day. GROSS, not net: the plan's included minutes make net
$0 early in a month whatever the jobs do. PRIVATE only: a public repo's gross is discounted to $0
every day, and counted it would page daily on a free line.

THE WINDOW, not yesterday. The audit runs on a workstation; a day it does not run (machine off,
billing API failing) must still page later. So every run re-reads the last WINDOW_DAYS complete
UTC days from the billing API and pages every OVER day after `paged_day`, the latest day already
delivered. State is that one date: a failed send changes nothing and the next run re-reads the
same days from GitHub, which is the source of truth -- no queue of unsent text to lose. A day
older than the window when it finally could be sent is dropped; every run before that put
`hosted-spend PAGE NOT SENT` on the row, which the caller's report and exit code read.

What fails silently, and what watches it: the caller's `pager` reports a hand-off, not that a
phone rang; the audit dying stops this check entirely and only the caller's staleness watch on
its status file shows that. GitHub's own budget email (Billing > Budgets, 75/90/100%) is the
OUTSIDE backstop and stays armed. Two overlapping runs can page the same day twice (no lock).

Libraries checked: GitHub budget alerts email on MONTH thresholds only, cannot name the repo, and
cannot alert on a day. The pager is the caller's (`pager(title, body) -> (ok, err)`).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import tempfile
from collections.abc import Callable

SKUS = ("Actions Linux", "Actions Windows")
# The default private gross $/day that pages. Set it from what is LEFT hosted on purpose: about 2x
# that floor pages a job that came back, not the floor. Callers pass their own (`budget_usd`).
DAY_BUDGET_USD = 1.00
WINDOW_DAYS = 7
TOP = 5

Fetch = Callable[[str], object]   # billing API path -> parsed JSON, or None when unreadable
# Every kind this module puts on the row starts with it, and the audit counts such a row BLIND (exit
# 2), not findings (exit 1): while the spend is OVER every day, exit 1 is the norm and a page that
# was not delivered must not hide inside it (reviewer 644).
UNDELIVERED = "hosted-spend PAGE"


def over_kind(items: list[dict], day: dt.date, public: set[str] | None,
              budget_usd: float = DAY_BUDGET_USD) -> tuple[float, str | None]:
    """ONE day's usageItems -> (private gross $, the OVER kind or None). Pure. `public` None = the
    visibility list was unread: every repo counts (the caller refuses to page on that sum)."""
    gross: dict[str, float] = {}
    for it in items:
        if it.get("product") != "actions" or it.get("sku") not in SKUS:
            continue
        repo = str(it.get("repositoryName") or "?")
        if public and repo in public:
            continue
        gross[repo] = gross.get(repo, 0.0) + float(it.get("grossAmount") or 0)
    spend = round(sum(gross.values()), 2)
    if spend <= budget_usd:
        return spend, None
    who = ", ".join(f"{r} ${g:.2f}" for r, g in sorted(gross.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP])
    return spend, (f"hosted-spend OVER: ${spend:.2f} gross on private repos on {day} > "
                   f"${budget_usd:.2f}/day ({who})")


def window(yesterday: dt.date) -> list[dt.date]:
    return [yesterday - dt.timedelta(days=n) for n in range(WINDOW_DAYS - 1, -1, -1)]


def read_window(fetch: Fetch, owner: str, yesterday: dt.date) -> list[dict] | None:
    """Every usageItem of the window's month(s) -- the 1st of a month reaches back into the last
    one. One month unreadable = None: a partial read could call an OVER day clean."""
    items: list[dict] = []
    for y, m in sorted({(d.year, d.month) for d in window(yesterday)}):
        got = fetch(f"/users/{owner}/settings/billing/usage?year={y}&month={m}")
        part = got.get("usageItems") if isinstance(got, dict) else None
        if not isinstance(part, list):
            return None
        items += [i for i in part if isinstance(i, dict)]
    return items


def on_day(items: list[dict], day: dt.date) -> list[dict]:
    return [i for i in items if str(i.get("date") or "")[:10] == day.isoformat()]


def over_days(items: list[dict], yesterday: dt.date, public: set[str] | None,
              budget_usd: float = DAY_BUDGET_USD) -> dict[str, str]:
    """{day: OVER kind} for every complete day in the window. Pure."""
    out = {}
    for d in window(yesterday):
        _, k = over_kind(on_day(items, d), d, public, budget_usd)
        if k:
            out[d.isoformat()] = k
    return out


# THE BILL, not the gross. GitHub's billing usage view grouped by repository shows month-to-date
# GROSS per repo, public repos in it. What is CHARGED is the NET: every public repo is discounted to
# $0, and early in a month the included minutes discount private repos too. Against that view, the
# over_kind line above is a private-gross sum over a threshold: it names no repo under the top five
# and shows no month, so a public repo's large gross reads as a charge nobody can place.
# This line uses the SAME source (billing/usage, every product, not only Actions minutes): any NET
# dollar billed on a UTC day is a finding, with EVERY repo that billed named, the month-to-date net per
# repo, and the gross-only ($0 net) repos that make the operator's view look bigger.
NET_KIND = "billing NET"
FREE_TOP = 5


def _per_repo(items: list[dict], field: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for it in items:
        repo = str(it.get("repositoryName") or "(no repo)")
        out[repo] = out.get(repo, 0.0) + float(it.get(field) or 0)
    return out


def _named(by: dict[str, float], top: int | None = None, mark: set[str] | None = None) -> str:
    """'repo $1.23, ...' -- every repo at or over a cent, largest first (or the first `top`)."""
    kept = sorted(((r, v) for r, v in by.items() if v >= 0.005), key=lambda kv: (-kv[1], kv[0]))
    out = [f"{r}{' (public)' if mark and r in mark else ''} ${v:.2f}" for r, v in kept[:top]]
    # sub-cent charges still bill: a sum of them must never read as a line naming nobody (924 A3)
    tiny = sum(1 for v in by.values() if 0 < v < 0.005)
    if tiny and top is None:
        out.append(f"+{tiny} repo(s) under 1c")
    return ", ".join(out)


def net_view(items: list[dict], day: dt.date, public: set[str] | None) -> tuple[dict, str | None]:
    """Every usageItem of `day`'s month (read_window's months; other days ignored) -> (evidence, the
    NET kind or None). Pure. The kind fires when `day` billed any net dollar. Its text names every
    repo that billed that day, the month-to-date net per repo, and the gross-only repos."""
    iso, month = day.isoformat(), day.isoformat()[:7]
    mtd = [i for i in items if month == str(i.get("date") or "")[:7] and str(i.get("date") or "")[:10] <= iso]
    yday = _per_repo(on_day(mtd, day), "netAmount")
    net, gross = _per_repo(mtd, "netAmount"), _per_repo(mtd, "grossAmount")
    free = {r: g for r, g in gross.items() if net.get(r, 0.0) < 0.005}
    ev = {"day": iso, "day_net_usd": round(sum(yday.values()), 2),
          "mtd_net_usd": round(sum(net.values()), 2), "mtd_gross_usd": round(sum(gross.values()), 2),
          "mtd_net_by_repo": {r: round(v, 2) for r, v in sorted(net.items()) if v >= 0.005}}
    if ev["day_net_usd"] < 0.01:
        return ev, None
    text = (f"{NET_KIND}: ${ev['day_net_usd']:.2f} net on {iso} ({_named(yday)}); "
            f"{day:%b} 1-{day.day} ${ev['mtd_net_usd']:.2f} net ({_named(net)})")
    if _named(free):
        text += (f"; GitHub's per-repo view is GROSS ${ev['mtd_gross_usd']:.2f}, $0 net on "
                 f"{_named(free, FREE_TOP, public)}")
    return ev, text


def _load(path: pathlib.Path) -> tuple[str, str | None]:
    """-> (paged_day, problem). A missing file is a first run, not a problem."""
    if not path.exists():
        return "", None
    try:
        # utf-8-sig: a file seeded by Windows PowerShell's Set-Content -Encoding UTF8 carries a BOM
        mem = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        return "", f"{type(e).__name__}: {e}"
    pd = mem.get("paged_day", "") if isinstance(mem, dict) else None
    try:
        # a string that is not a date ("z", a typo'd year) would compare greater than every day
        # and silence the page (reviewer 644 #4)
        if not isinstance(pd, str) or (pd and dt.date.fromisoformat(pd) > dt.datetime.now(dt.UTC).date()):
            raise ValueError
    except ValueError:
        return "", f"paged_day is not a past ISO date: {str(mem)[:60]}"
    return pd, None


def save_json(path: pathlib.Path, mem: dict) -> None:
    """Atomic JSON write: a crash mid-write leaves the old file whole, never a half one. Public: a
    caller writing its own status file next to this state uses the same write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(mem, fh)
        os.replace(tmp, path)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise


def page(row: dict, state_path, pager, budget_usd: float = DAY_BUDGET_USD,
         hint: str = "") -> None:
    """Page every OVER day in the row's window after the last day delivered; say on the row what
    happened. `row["evidence"]["spend_over"]` is over_days(), or None when billing was unread (the
    row is then `unqueried` already). `pager(title, body) -> (ok, err)`; a raise is a failed send.
    `hint`: one line appended to the body (where to dig)."""
    ev = row.setdefault("evidence", {})
    over = ev.get("spend_over")
    if over is None:
        return
    path = pathlib.Path(state_path)
    paged_day, problem = _load(path)
    if problem:
        # unknown paged_day: every OVER day in the window pages (again) -- a repeat beats a miss
        row["kinds"].append(f"hosted-spend PAGE STATE UNREADABLE ({problem})"[:200]
                            + ": the window's OVER days page again")
    todo = {d: k for d, k in over.items() if d > paged_day}
    if not todo:
        if problem:
            save_json(path, {"paged_day": ""})
        return
    if ev.get("public_unknown"):
        # the sum would count free public minutes; the next run re-reads the list and the days
        row["kinds"].append(f"hosted-spend PAGE NOT SENT: public repo list unread, the sum counts free "
                            f"minutes ({len(todo)} day(s), re-read next run)")
        return
    days = sorted(todo)
    title = f"ACTIONS SPEND over ${budget_usd:.2f}/day: {days[-1]}"
    if len(days) > 1:
        title += f" (+{len(days) - 1} earlier day(s))"
    # yesterday's job split (hosted_minutes.name_jobs) rides the page, so the page says WHICH JOB;
    # the pointer stays for the earlier days, which it does not cover
    body = "\n".join([*(todo[d] for d in days), *ev.get("jobs_named", []),
                      hint or "-- ci-gh-minutes --repo <owner/repo> --since <day> --days 1 names the jobs"])
    try:
        ok, err = pager(title, body)
    except Exception as e:  # noqa: BLE001 -- a pager crash is a failed send; GitHub keeps the days
        ok, err = False, f"pager crashed {type(e).__name__}: {e}"
    if not ok:
        ev["page_error"] = (err or "pager failed")[:160]
        row["kinds"].append(f"hosted-spend PAGE NOT SENT: {ev['page_error']} ({len(days)} day(s), "
                            f"re-read and retried next run while inside the {WINDOW_DAYS}-day window)")
        return
    at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")
    ev["paged"] = at
    try:
        save_json(path, {"paged_day": days[-1], "paged_at": at})
    except OSError as e:
        row["kinds"].append(f"hosted-spend PAGE STATE NOT SAVED ({e}): the next run pages these days again")


def run(rows: list[dict], state_path, pager, _page=page, **kw) -> None:
    """The audit's one call: page from the minutes row; ANY crash is an undelivered kind on it, on a
    clean day too. `kw` (budget_usd, hint) is passed to page()."""
    row = next((r for r in rows if r.get("workflow") == "hosted-minutes"), None)
    if row is None:
        return
    try:
        _page(row, state_path, pager, **kw)
    except Exception as e:  # noqa: BLE001
        row.setdefault("kinds", []).append(f"{UNDELIVERED} NOT CHECKED: crashed {type(e).__name__}: {e}"[:200])


def selftest() -> list[str]:
    """Every rule above (ci_kit/ghplane/hosted_spend_selftest.py)."""
    from ci_kit.ghplane import hosted_spend_selftest

    return hosted_spend_selftest.run()
