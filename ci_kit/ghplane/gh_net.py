#!/usr/bin/env python3
"""gh_net -- `gh` over a network that blinks: the ONE retried read and the ONE namer of why gh failed.

WHY THIS EXISTS (2026-11-25). The hourly PR reconciler exited 2 on two scheduled runs in a row
(17:35Z `gh api user` timed out after 15 s, 18:35Z `net/http: TLS handshake timeout`) while five
armed PRs were open, and both times the daily brief read "COULD NOT RUN (gh not authenticated:
...)". gh WAS authenticated: a hand run one minute later read 23 repos clean. Three defects, one
class, in four detectors (a PR reconciler, a CI-schedule audit, a required-checks audit, a stack scanner):

  1. THE FIRST CALL OF THE RUN WAS NOT RETRIED. Each detector opens with one probe of GitHub and
     treats its failure as "could not look". the PR reconciler's own gh read already retried a slow READ
     (11-04: one 15 s timeout was a 38 h red line) -- and the probe did not go through it.
  2. A TRANSPORT FAILURE WAS NOT A SLOW REPLY. gh_read retried our own timeout and GitHub's
     502/503/504 only. A TLS handshake that timed out, a refused or reset connection, a DNS miss
     is the same blink one layer down, and it was returned on the first attempt.
  3. THE CAUSE WAS NAMED WRONG, by us and by gh. "gh not authenticated" sends the reader to
     `gh auth login`; the fix was to wait a minute. And `gh auth status` -- the probe two of the
     four used -- says it too: measured on gh 2.105.0 with the network cut (HTTPS_PROXY at a closed
     port) it prints "The token in keyring is invalid. To re-authenticate, run: gh auth refresh".
     So no detector here probes with `gh auth status`; `whoami()` asks `gh api user`, whose
     failure is Go's own transport error or GitHub's own HTTP status.

WHAT IT GIVES A DETECTOR:
  read(call, argv)   a READ, retried while it BLINKS (classify() below: network or gateway),
                     bounded by `waits`. A write is never sent through here: one that timed out may
                     have landed. A read that fails every attempt is returned with gh's own words
                     plus "on N attempt(s)".
  whoami(call)       the run's first call: `gh api user`, ridden through a blink of about a minute
                     (PROBE_WAITS: 4 attempts, 5 + 15 + 30 s apart) -> (login, "") or (None, why).
  why(err)           the could-not-look line: "network: ..." / "auth: ..." / "rate limit: ..." /
                     "GitHub gateway error ..." / "this machine: ..." / "gh failed ...", each carrying
                     gh's own words.

A gh.exe THAT NEVER RAN (2026-11-25 20:50Z). One CI-schedule-audit run wrote 96 rows `unqueried`,
quoting `gh api graphql -f: rc 3221225794`: 0xC0000142, STATUS_DLL_INIT_FAILED. Windows could not
start gh.exe; it printed nothing, so there were no words to classify and the read was returned on
its first attempt under a bare number. read() now names any NTSTATUS exit code that came with no
output ("this machine: ...", windows_ended()), and retries the one that means the process never
ran a line (NT_UNSTARTED): the call reached nobody, so asking again is safe. An interrupt
(0xC000013A) or a crash is named and NOT retried. Whether the 20:50Z condition would have cleared
inside a retry is NOT measured (one sighting, no event-log trace): the gain that is certain is the
name, and STATS says whether a retry ever rescues one.

  ride(fn)           the same retry for a READ that is NOT gh: `fn()` over urllib (Cloudflare's API,
                     the ops API, a provider's key probe), retried while it RAISES a blink --
                     url_blink(): no answer at all, or a gateway's 502/503/504/52x. Any other HTTP
                     status is an answer and is raised once. Same bounds, same STATS.

`call(argv)` is the caller's own gh runner (so its selftest stand-ins keep working) and returns a
tuple with the exit code FIRST and the error text LAST: (rc, out, err), or (rc, out) where `out`
holds stderr on a failure. The result comes back in the same shape.

THE RUN IS BOUNDED, NOT JUST THE CALL. A detector reads dozens of times under a Task Scheduler
TimeLimit (10 min on all four), and a task killed at its limit writes NO status -- worse than
"could not look". Two bounds, both per run (reset() starts one):
  * DRY_LIMIT. After that many reads IN A ROW have each spent every retry with no answer from
    GitHub between them, later reads get ONE attempt each until any call is answered again. One
    slow query, or one 502 twice, costs the NEXT read nothing (the first cut of this tripped after
    one and called it "the network was down": a regression of the 11-04 rule, and untrue of a 502).
  * A BUDGET in seconds (reset(budget_s=...)). late() is "" inside it and the reason in words
    past it; a detector's read wrapper returns that reason instead of asking, so the rows it could
    not reach say "not asked" and the status file is still written. This is what bounds the reads
    that used to sit outside this module (a main-branch CI check, 8 reads at a 60 s timeout).
ARITHMETIC, not a measurement, for an hourly PR reconciler with GitHub hanging after the probe passed
(23 repos, 15 s timeout): 3 x 35 s, then 20 x 15 s = 405 s, then main-CI's first read (60 s) crosses
the 420 s budget and the rest are not asked: about 470 s of a 600 s limit. Before this module the
same outage was 23 x 35 s plus 8 x 120 s: killed, no status.

LIBRARY: the retry is tenacity (the caller's lock), stopped by attempt count and waited by
`wait_chain`. Checked and not used: pybreaker / circuitbreaker -- a breaker stops CALLING, and a
detector must still ask every repo once so each row carries its own reason; "stop RETRYING" is
one counter over tenacity's stop. Without tenacity `whoami()` refuses in words (the run is could-
not-look, naming the pip line) and `read()` makes one attempt and says the retry was not available.

TELEMETRY: STATS counts every retry, every read returned failed after a blink, and every read not
asked because the budget was spent. Each detector copies it into its status file as `gh_retries`;
the daily brief prints the reconciler's (one quiet line when any is
non-zero), so a run that passed only because it rode a blink is visible, and so is a retry that
never fires. The other three detectors' copies are read by a person opening the status file.

A CALL'S TIMEOUT IS PRICED BY THE RUN, NOT GUESSED (2026-11-26). the PR reconciler gave every gh call
a PR-autoland hook's 15 s -- the HOOK's number (3 calls inside a 60 s hook), not a scheduled task's. On a
loaded workstation (00:54Z, gh answering in 0.5 s at 17% CPU an hour later, measured) one repo's
`pr list` died at 15 s on both attempts and the run exited 2 incomplete. A bigger constant is not
the fix: it is wrong in the other direction on a hung network, and nothing says which one a run
is in. So a runner that opts in asks call_timeout(floor) per attempt:
  * PRICED: PRICE_X times the slowest call GitHub ANSWERED this run (read() times each one), never
    under the caller's floor. A run whose probe took 35 s gives its reads 90 s; one at 0.5 s keeps
    the floor.
  * BACKED OFF: an attempt after OUR OWN kill gets TIMEOUT_GROWTH times more (15 -> 30 -> 60 -> 90):
    a starved gh gets room on the retry it was going to get anyway.
  * BOUNDED: never over TIMEOUT_CEIL_S, and never past what is left of the run's budget (floor
    kept): a call started inside the budget ends by budget + floor.
ARITHMETIC for the hourly PR reconciler (floor 15, budget 420, task limit 600). GitHub hanging after
a 0.5 s probe: 3 reads x (15 + 5 + 30) = 150 s, then DRY_LIMIT single attempts at 15 s until 420,
the rest not asked; the last call ends by 435 s. GitHub hanging AT the probe: 15+5+30+15+60+30+90 =
245 s, plus a <=15 s start check, then exit 2 in words. gh needing 35 s to answer anything: the
probe answers on its third attempt (60 s timeout) at 15+5+30+15+35 = 100 s, the reads get 90 s each,
and the ~9 READS that fit in the 320 s left are made -- 3 or 4 repos, each costing a GraphQL query,
its refs pages and an orphan check (a reviewer's count); the rest say "not asked". No constant reads 23
repos in 420 s at 35 s a call; that run is honestly incomplete, never killed and never misnamed.
WHICH ONE WAS IT. A read whose LAST attempt died on our own kill times `gh --version` once a run
(start_cost; 0.09 s idle and 0.8-1.8 s at 100% CPU here, measured 11-26 by this session and
a reviewer): over START_SLOW_S, or not at all, the line says "this machine: ..." -- the reader goes
to the box, not to GitHub's status page. Once a run: load that arrives after the check is not seen.
TELEMETRY: TIMING (slowest answered call, longest timeout given, attempts given more than their
floor) goes to the reconciler's status file as `gh_timing`; the brief prints one quiet line when a
timeout grew. COVERAGE: the PR reconciler only. The other gh detectors keep a fixed 45-90 s timeout
(the CI-schedule and required-checks audits 45, the main-CI check and the stack scanner 60, a plugin check 90),
already over the 35 s seen; they read TIMING through read() but their runners do not ask for it.

Usage: gh_net.py --selftest
"""
from __future__ import annotations

import re
import ssl
import sys
import time
import urllib.error
from collections.abc import Callable

try:
    import tenacity
except ImportError:  # named in whoami()'s answer, never a traceback at import
    tenacity = None

#: seconds between attempts. A read mid-run: one retry (the 11-04 rule). The run's first call:
#: three, so a blink of ~50 s (up to ~110 s when every attempt also runs to a 15 s timeout) passes.
READ_WAITS: tuple[float, ...] = (5.0,)
PROBE_WAITS: tuple[float, ...] = (5.0, 15.0, 30.0)
MISSING_DEP = "tenacity is not installed (install the caller's locked dependencies: `uv sync --locked`)"
#: swapped by a selftest so a stubbed blink costs no real seconds
SLEEP: Callable[[float], None] = time.sleep
#: reads in a row, each failed on a blink with no answer between, before retries stop
DRY_LIMIT = 3
#: seconds of a run a detector under a 10 min TimeLimit may spend before it stops asking
RUN_BUDGET_S = 420.0
#: swapped by a selftest to move time
CLOCK: Callable[[], float] = time.monotonic
STATS = {"retries": 0, "exhausted": 0, "not_asked": 0}
#: a call's timeout: PRICE_X x the slowest answered call this run, never under the caller's floor;
#: x TIMEOUT_GROWTH per kill of ours in the same read; never over TIMEOUT_CEIL_S (A CALL'S TIMEOUT
#: IS PRICED above). 3x: gh answered in 0.47-0.53 s over 9 calls here (2026-11-26), one run's
#: slowest is its own evidence of the load it is under, and 3x leaves a call two more of it.
PRICE_X = 3.0
TIMEOUT_GROWTH = 2.0
TIMEOUT_CEIL_S = 90.0
#: `gh --version` slower than this (0.09 s idle, 0.8-1.8 s at 100% CPU, measured 11-26) = the machine
START_SLOW_S = 5.0
#: what the run's timeouts were (status file `gh_timing`): grown = attempts given over their floor
TIMING = {"slowest_s": 0.0, "longest_timeout_s": 0, "grown": 0}
_STATE: dict = {"dry": 0, "t0": None, "budget": None, "kills": 0}

# The shapes below are pinned by LIVE (the selftest's table says which were captured, which built).
#: Go's url.Error -- `Get "https://api.github.com/user": net/http: TLS handshake timeout` -- and
#: gh's own DNS line. The request got NO answer: whatever words follow, it is the network. A gh
#: subcommand prefixes its own words (`failed to get runs: Get "...": EOF`), so the verb is matched
#: at the start of a line OR after ": " (anchored at the line start only, `gh run list` over a
#: blink read as `other` and was returned on its first attempt).
_NO_ANSWER = re.compile(r'(?m)(?:^|: )(?:Get|Post|Put|Patch|Delete|Head) "https?://[^"\s]+": |^error connecting to ')
#: a quoted URL, for words(): a long one is cut to its host so the CAUSE after it survives a limit
_URL = re.compile(r'"(https?://[^/"\s]+)[^"\s]*"')
_HTTP = re.compile(r"\bHTTP (\d{3})\b")
_AUTH = re.compile(r"gh auth (?:login|refresh)|not logged in|bad credentials", re.I)
_RATE = re.compile(r"rate limit", re.I)
#: our own kill: a PR-autoland hook's gh runner says "TimeoutExpired: Command ... timed out after 15 seconds",
#: a CI-schedule audit's runner drops the type name, a held-PR-gates runner keeps ONLY the type name
_TIMEOUT = re.compile(r"^TimeoutExpired\b|timed out after \d+(?:\.\d+)? seconds|^gh timed out\b")
#: a failure AFTER the request line (a body read) carries no url.Error prefix: Go's net vocabulary
_NET_WORDS = re.compile(r"net/http: |\bdial tcp\b|\b(?:read|write) tcp\b|i/o timeout|connection (?:reset|refused)"
                        r"|forcibly closed|TLS handshake|no such host|unexpected EOF|(?m:^EOF$)|stream error"
                        r"|context deadline exceeded|\bhttp2: ")
RETRYABLE = frozenset({"network", "gateway"})
#: A Windows NTSTATUS failure code as a process exit code (0xC0000000 and up): WINDOWS ended the
#: process. gh's own exit codes are 0, 1, 2, 4 and 8.
NT_FAILURE = 0xC0000000
#: (what happened, Windows's own name). SHORT on purpose: the line is read through words(), which
#: cuts at 160, and the exit code and the attempt count sit at its END (a reviewer, 2026-11-26: a 191-character
#: name lost both). No cause is given: why Windows could not start it is not measured.
NT_NAMES = {
    0xC0000142: ("gh.exe could not start", "STATUS_DLL_INIT_FAILED"),
    0xC000013A: ("gh.exe was interrupted", "STATUS_CONTROL_C_EXIT"),
}
#: of those, the codes that mean the process never ran a line: the call reached nobody, so a READ
#: is asked again. Only what has been SEEN here is listed.
NT_UNSTARTED = frozenset({0xC0000142})
#: what read() writes where gh's words would be; classify() reads it back as `local`
_LOCAL = "this machine: "


def windows_ended(res: tuple) -> int:
    """The NTSTATUS code when Windows, not gh, ended the call AND it printed nothing; else 0.
    With words (gh got far enough to say something) the words decide, as for any other failure."""
    rc = res[0]
    return rc if isinstance(rc, int) and rc >= NT_FAILURE and not str(res[-1] or "").strip() else 0


def _nt_words(code: int) -> str:
    what, status = NT_NAMES.get(code, ("Windows ended gh.exe", ""))
    return f"{_LOCAL}{what} (exit 0x{code:08X}{' ' + status if status else ''})"


def classify(err: str) -> str:
    """What kind of failure gh's words describe: network | gateway | auth | rate | local | other.

    ORDER IS THE RULE. No answer at all (url.Error, DNS) is the network whatever else the text
    says. An HTTP status is an ANSWER, read before any word match: a 404 whose message happens to
    contain "EOF" is not a blink. 502/503/504 is GitHub's edge giving up on a read (gateway,
    retried); 401 is auth; a 403/429 that says "rate limit" is that; any other status is `other`
    and is returned once with gh's own words, as before."""
    err = str(err or "")
    if err.startswith(_LOCAL):
        return "local"  # read()'s own words for a gh.exe Windows ended: not GitHub, not the network
    if _NO_ANSWER.search(err):
        return "network"
    m = _HTTP.search(err)
    if m:
        code = m.group(1)
        if code in ("502", "503", "504"):
            return "gateway"
        if code == "401":
            return "auth"
        return "rate" if code in ("403", "429") and _RATE.search(err) else "other"
    if _AUTH.search(err):
        return "auth"
    if _RATE.search(err):
        return "rate"
    if _TIMEOUT.search(err) or _NET_WORDS.search(err):
        return "network"
    return "other"


def words(err: str, limit: int = 160) -> str:
    """gh's own first line, on one line: what a status file and a report row can carry. A URL longer
    than 48 characters is cut to its host: in `Get "<200 chars>": EOF` the cause is the LAST word."""
    for line in str(err or "").splitlines():
        if line.strip():
            line = _URL.sub(lambda m: m.group(0) if len(m.group(0)) <= 48 else f'"{m.group(1)}/..."', line)
            return " ".join(line.split())[:limit]
    return "no error text"


def why(err: str) -> str:
    """The could-not-look reason, naming the CAUSE first so the reader goes to the right fix."""
    w = words(err)
    return {"network": f"network: GitHub unreachable ({w})",
            "gateway": f"GitHub gateway error ({w})",
            "local": w,  # already "this machine: ..."
            "auth": f"auth: gh's credential is missing or was refused ({w})",
            "rate": f"rate limit: GitHub refused the call ({w})"}.get(classify(err), f"gh failed ({w})")


def reset(budget_s: float | None = None) -> None:
    """Start a run: forget what earlier calls learned and start the clock. `budget_s` is how long
    this run may keep asking GitHub (late() below); None = no budget, the caller bounds itself."""
    _STATE.update(dry=0, t0=CLOCK(), budget=budget_s, kills=0)
    _STATE.pop("start", None)
    STATS.update(retries=0, exhausted=0, not_asked=0)
    TIMING.update(slowest_s=0.0, longest_timeout_s=0, grown=0)


def call_timeout(floor_s: float) -> int:
    """The timeout, in whole seconds, for the gh call about to be made (A CALL'S TIMEOUT IS PRICED).
    A runner asks this per call; inside read() it knows how many of the read's attempts we killed."""
    t = max(floor_s, PRICE_X * TIMING["slowest_s"]) * TIMEOUT_GROWTH ** _STATE["kills"]
    t = min(t, max(TIMEOUT_CEIL_S, floor_s))
    budget, t0 = _STATE["budget"], _STATE["t0"]
    if budget is not None and t0 is not None:
        t = min(t, max(floor_s, budget - (CLOCK() - t0)))  # a call begun in the budget ends by budget + floor
    t = int(-(-t // 1))  # whole seconds, rounded up: subprocess prints "timed out after 30 seconds"
    TIMING["longest_timeout_s"] = max(TIMING["longest_timeout_s"], t)
    TIMING["grown"] += t > floor_s
    return t


def _own_kill(res: tuple) -> bool:
    """Our own timeout ended this call (never gh's or Go's, which carry a url.Error)."""
    err = str(res[-1] or "")
    return res[0] != 0 and bool(_TIMEOUT.search(err)) and not _NO_ANSWER.search(err)


def start_cost(call: Callable[[list[str]], tuple]) -> float | None:
    """Seconds `call(["--version"])` took -- gh starting, no network -- or None when it failed."""
    t0 = CLOCK()
    res = call(["--version"])
    return CLOCK() - t0 if res[0] == 0 else None


def late(who: str = "GitHub") -> str:
    """"" while the run is inside its budget, else why the next read is NOT asked, in words
    (`who` = the far end a ride() caller is asking, when that is not GitHub).

    A read wrapper returns this as its failure instead of calling gh, so a run in an outage ends
    with its status written and each unreached row saying so, never killed at the task's limit."""
    spent = _over()
    if spent is None:
        return ""
    STATS["not_asked"] += 1
    return f"not asked: this run had spent {spent:.0f}s of the {_STATE['budget']:.0f}s it may spend asking {who}"


def _over(ahead: float = 0.0) -> float | None:
    """Seconds this run has spent, when that (plus `ahead`, a wait about to be slept) is past its
    budget; else None. Counts nothing."""
    budget, t0 = _STATE["budget"], _STATE["t0"]
    if budget is None or t0 is None:
        return None
    spent = CLOCK() - t0
    return spent if spent + ahead > budget else None


def stats() -> dict:
    """STATS for a status file. Says so when the retry itself is missing: without tenacity ride()
    makes one attempt and raises as before, and three zeroes would read as "nothing blinked"."""
    return {**STATS, **({"unavailable": MISSING_DEP} if tenacity is None else {})}


def _blinked(res: tuple) -> bool:
    return res[0] != 0 and (classify(str(res[-1])) in RETRYABLE or windows_ended(res) in NT_UNSTARTED)


def _spent(err: str, attempts: int, note: str) -> str:
    """The exhausted read in words: never the command line (a consumer's parity lint quoted a token-bearing argv)."""
    if _TIMEOUT.search(err) and not _NO_ANSWER.search(err):
        m = re.search(r"timed out after (\d+)", err)  # absent when only the type name survived
        return f"gh timed out{f' ({m.group(1)}s)' if m else ''} on {attempts} attempt(s){note}"
    return f"{words(err, 100)} on {attempts} attempt(s){note}"


def _attempt(fn: Callable[[], object], blink: Callable[[BaseException], bool], waits: tuple[float, ...],
             sleep: Callable[[float], None] | None,
             answered: Callable[[object], bool] = lambda val: True) -> tuple[object, Exception | None, int, str]:
    """The ONE retry loop: `fn()` until it stops RAISING a blink or `waits` is spent.
    -> (value, None, attempts, "") or (None, the last exception, attempts, why it was not retried).
    Counts STATS and the run's dry streak; read() and ride() are its two faces."""
    dry = _STATE["dry"] >= DRY_LIMIT
    plan = () if (dry or tenacity is None) else tuple(waits)
    note = (f" (not retried: {DRY_LIMIT} reads in a row had already spent every retry)" if dry
            else f" (not retried: {MISSING_DEP})" if tenacity is None else "")
    made = 0

    def once() -> object:
        nonlocal made
        made += 1
        return fn()

    try:
        if plan:
            val = tenacity.Retrying(
                retry=tenacity.retry_if_exception(blink),
                # ...and a retry is never STARTED past the run's budget: a 60 s read begun at 419 s
                # would otherwise cost 60 + 5 + 60 more (reviewer, 2026-11-25). The wait that would
                # be slept first counts: the retry starts AFTER it.
                stop=tenacity.stop_any(tenacity.stop_after_attempt(len(plan) + 1),
                                       lambda rs: _over(plan[min(rs.attempt_number, len(plan)) - 1]) is not None),
                wait=tenacity.wait_chain(*(tenacity.wait_fixed(w) for w in plan)),
                sleep=sleep or SLEEP, reraise=True)(once)
        else:
            val = once()
    except Exception as exc:  # noqa: BLE001 -- handed back to the caller, which re-raises or words it
        STATS["retries"] += made - 1
        if blink(exc):
            _STATE["dry"] += 1
            STATS["exhausted"] += 1
        else:
            _STATE["dry"] = 0  # an ANSWER, even a refusal: the far end is reachable
        return None, exc, made, note
    STATS["retries"] += made - 1
    if answered(val):  # a value nobody at the far end produced (a gh.exe crash) leaves a dry run dry
        _STATE["dry"] = 0
    return val, None, made, ""


class _Blinked(Exception):
    """A gh result that blinked, carried through _attempt (whose retry is on what is RAISED)."""

    def __init__(self, res: tuple) -> None:
        super().__init__("gh blinked")
        self.res = res


def read(call: Callable[[list[str]], tuple], argv: list[str], waits: tuple[float, ...] = READ_WAITS,
         sleep: Callable[[float], None] | None = None,
         start: Callable[[], float | None] | None = None) -> tuple:
    """`call(argv)` for a READ, retried while it blinks; the result in the caller's own shape.

    Each attempt is timed: one GitHub ANSWERED prices the run's later timeouts (call_timeout), one
    WE killed backs off the next attempt's. `start` (start_cost over the caller's runner) is asked
    only when the read died on our own kill every time: a slow or failed start is named the machine."""
    def once() -> tuple:
        t0 = CLOCK()
        res = call(argv)
        if _own_kill(res):
            _STATE["kills"] += 1
        elif not _blinked(res) and not windows_ended(res):
            TIMING["slowest_s"] = max(TIMING["slowest_s"], round(CLOCK() - t0, 2))
        if _blinked(res):
            raise _Blinked(res)
        return res

    # a result Windows ended is not an ANSWER: _attempt does not let it re-arm a run that went dry
    _STATE["kills"] = 0
    try:
        val, exc, made, note = _attempt(once, lambda e: isinstance(e, _Blinked), waits, sleep,
                                        answered=lambda v: not windows_ended(v))
    finally:
        _STATE["kills"] = 0
    if exc is not None and isinstance(exc, _Blinked) and start is not None and _own_kill(exc.res):
        if "start" not in _STATE:  # once a run: in an outage every read dies this way, and each check costs a gh start
            _STATE["start"] = start()
        took = _STATE["start"]
        if took is None or took > START_SLOW_S:
            said = "could not print its version" if took is None else f"took {took:.0f}s to print its version"
            return (*exc.res[:-1], f"{_LOCAL}gh {said} (normally <1 s), not GitHub -- "
                                   f"{_spent(str(exc.res[-1]), made, note)}")
    if exc is None:
        code = windows_ended(val)  # ended by Windows and NOT retried (an interrupt, a crash): named
        return (*val[:-1], _nt_words(code)) if code else val  # else GitHub answered (even a 404)
    if not isinstance(exc, _Blinked):
        raise exc  # the caller's own runner raised: its bug, not a blink
    code = windows_ended(exc.res)
    if code:
        return (*exc.res[:-1], f"{_nt_words(code)} on {made} attempt(s){note}")
    return (*exc.res[:-1], _spent(str(exc.res[-1]), made, note))


#: a gateway giving up on a read: HTTP's three, and Cloudflare's "the origin did not answer" (the
#: services behind such a tunnel)
GATEWAY_CODES = frozenset({502, 503, 504, 520, 521, 522, 523, 524})
#: of those, the ones that say the gateway never REACHED the origin (Cloudflare 521 "web server is
#: down", 522 "connection timed out", 523 "origin is unreachable"): the request was not delivered.
#: Every other gateway status may follow a delivered request: 504 / 524 are the gateway giving up
#: WAITING, 520 is an answer it could not read, 502 / 503 do not say which.
UNSENT_CODES = frozenset({521, 522, 523})


def url_blink(exc: BaseException) -> bool:
    """Is this urllib failure a blink? No answer at all -- a URLError that is not an HTTP status (DNS,
    refused, TLS, a connect timeout), a timeout, a dropped connection or a TLS error while the
    reply was being read -- or a gateway status.
    Every other HTTP status is an ANSWER (a 401 is a verdict on the credential, asked once)."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in GATEWAY_CODES
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, ssl.SSLError))


def sent_blink(exc: BaseException) -> bool:
    """The blink test for a call that RUNS something on the far end (`POST /ops/exec`): asked again
    ONLY when the request provably did not arrive, because asking again runs the command twice.

    urllib tells the two halves apart by TYPE: an error while connecting or sending (DNS, refused,
    TLS, a connect timeout) is wrapped in URLError; one raised while reading the reply -- a bare
    TimeoutError, ConnectionResetError or RemoteDisconnected -- comes after the whole request went
    out, and is never retried (measured by the reviewer against a server that reads the POST and
    then drops the connection: the first cut of this re-sent it). Of the HTTP statuses, only
    UNSENT_CODES."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in UNSENT_CODES
    return isinstance(exc, urllib.error.URLError)


def scripted_door(*script: object) -> tuple[Callable[..., object], list[int]]:
    """SELFTEST ONLY: a stand-in for `urllib.request.urlopen` that plays `script` in order (the last
    step repeats): an exception is raised, anything else is called for its reply.
    -> (door, [times asked]). One copy, shared by the detectors that stub the same door."""
    steps, asked = list(script), [0]

    def door(_req: object, timeout: float = 0) -> object:  # noqa: ARG001
        asked[0] += 1
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if isinstance(step, BaseException):
            raise step
        return step()

    return door, asked


def ride(fn: Callable[[], object], blink: Callable[[BaseException], bool] = url_blink,
         waits: tuple[float, ...] = READ_WAITS, sleep: Callable[[float], None] | None = None) -> object:
    """`fn()` for a READ over any transport, retried while it raises a blink; then its value, or the
    last exception re-raised unchanged so the caller's own handlers and wording still apply."""
    val, exc, _made, _note = _attempt(fn, blink, waits, sleep)
    if exc is not None:
        raise exc
    return val


def whoami(call: Callable[[list[str]], tuple], waits: tuple[float, ...] = PROBE_WAITS,
           sleep: Callable[[float], None] | None = None,
           start: Callable[[], float | None] | None = None) -> tuple[str | None, str]:
    """The run's first call: who gh is logged in as -> (login, "") or (None, why it could not say)."""
    if tenacity is None:
        return None, f"setup: {MISSING_DEP}"
    res = read(call, ["api", "user", "--jq", ".login"], waits, sleep, start)
    if res[0] != 0:
        return None, why(str(res[-1]))
    login = str(res[1]).strip()
    return (login, "") if login else (None, "gh failed (`gh api user` answered with no login)")


# ---- selftest ---------------------------------------------------------------------------------
#: gh's own output. CAPTURED on this workstation, gh 2.105.0, 2026-11-25: tls (the 18:35Z status
#: file), kill (the 17:35Z report), 502 (the 11-13 report), refused / dns (HTTPS_PROXY at a closed port /
#: an unresolvable proxy), 401 (a bad GH_TOKEN), nologin / nohosts (an empty GH_CONFIG_DIR), 404.
#: CONSTRUCTED from Go's and GitHub's documented wording, not seen here: reset, rate, 403, 404eof, missing,
#: h2. PREFIXES from the reviewer's read of gh 2.105.0 (`gh run list` / `gh workflow list` / `gh run
#: view --log` over a cut network), their causes constructed: runs, workflows, job.
LIVE = {
    "tls": 'Get "https://api.github.com/user": net/http: TLS handshake timeout',
    "refused": ('Post "https://api.github.com/graphql": proxyconnect tcp: dial tcp 127.0.0.1:9: connectex: No '
                "connection could be made because the target machine actively refused it."),
    "dns": "error connecting to nonexistent.invalid\ncheck your internet connection or https://githubstatus.com",
    "reset": "read tcp 198.51.100.7:51234->203.0.113.6:443: wsarecv: An existing connection was forcibly closed by the remote host.",
    "kill": "TimeoutExpired: Command '['gh', 'api', 'user', '--jq', '.login']' timed out after 15 seconds",
    "kill_bare": "Command '['gh', 'auth', 'status']' timed out after 15 seconds",
    "kill_type": "TimeoutExpired",
    "502": "gh: Server Error (HTTP 502)",
    "401": "gh: Bad credentials (HTTP 401)",
    "nologin": ("To get started with GitHub CLI, please run:  gh auth login\nAlternatively, populate the GH_TOKEN "
                "environment variable with a GitHub API authentication token."),
    "nohosts": "You are not logged into any GitHub hosts. To log in, run: gh auth login",
    "404": "gh: Not Found (HTTP 404)",
    "rate": "gh: API rate limit exceeded for user ID 1. (HTTP 403)",
    "403": "gh: Resource not accessible by personal access token (HTTP 403)",
    "404eof": "gh: unexpected EOF in the path you asked for (HTTP 404)",
    "missing": "FileNotFoundError: [WinError 2] The system cannot find the file specified",
    "h2": "http2: client connection lost",
    "runs": ('failed to get runs: Get "https://api.github.com/repos/o/r/actions/workflows/ci.yml/runs?branch=main'
             '&per_page=20&exclude_pull_requests=true": EOF'),
    "workflows": 'could not get workflows: Get "https://api.github.com/repos/o/r/actions/workflows?per_page=100": EOF',
    "job": 'failed to get job: Get "https://api.github.com/repos/o/r/actions/jobs/1": http2: client connection lost',
}
WANT = {"tls": "network", "refused": "network", "dns": "network", "reset": "network", "kill": "network",
        "kill_bare": "network", "kill_type": "network", "502": "gateway", "401": "auth", "nologin": "auth",
        "nohosts": "auth", "404": "other", "rate": "rate", "403": "other", "404eof": "other", "missing": "other",
        "h2": "network", "runs": "network", "workflows": "network", "job": "network"}


def selftest() -> list[str]:
    """Every rule above (ci_kit/ghplane/gh_net_selftest.py): the failures, [] when clean."""
    from ci_kit.ghplane import gh_net_selftest

    return gh_net_selftest.run()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        fails = selftest()
        for f in fails:
            print(f"FAIL {f}")
        print(f"gh_net selftest: {'FAIL' if fails else 'OK'} ({len(fails)} failed)")
        sys.exit(1 if fails else 0)
    print(__doc__)
    sys.exit(2)
