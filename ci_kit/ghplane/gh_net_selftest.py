"""gh_net's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`gh_net.selftest()` calls `run()`.
"""
from __future__ import annotations

import contextlib
import ssl
import urllib.error
from collections.abc import Callable, Iterator
from http.client import IncompleteRead, RemoteDisconnected

from ci_kit.ghplane import gh_net as N

Check = Callable[[str, bool], None]

OK3, OK2 = (0, "me\n", ""), (0, "me\n")
UNSTARTED = 0xC0000142


def _seq(*answers: tuple):
    calls: list = []
    it = iter(answers)

    def call(argv: list[str]) -> tuple:
        calls.append(argv)
        return next(it, answers[-1])
    return call, calls


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://x.invalid/", code, "x", None, None)  # type: ignore[arg-type]


def _raising(*outcomes):
    calls: list = []

    def fn():
        calls.append(1)
        o = outcomes[min(len(calls), len(outcomes)) - 1]
        if isinstance(o, BaseException):
            raise o
        return o
    return fn, calls


@contextlib.contextmanager
def _clock() -> Iterator[list[float]]:
    """A fake clock patched onto the module object (never a copied name); restored on the way out."""
    held, t = N.CLOCK, [1000.0]
    N.CLOCK = lambda: t[0]  # noqa: E731
    try:
        yield t
    finally:
        N.CLOCK = held


def _classify(check: Check) -> None:
    check("tenacity is importable (the caller's lock): without it nothing here retries", N.tenacity is not None)
    for key, want in N.WANT.items():
        check(f"classify {key}: {N.classify(N.LIVE[key])} != {want}", N.classify(N.LIVE[key]) == want)
    check("why() says network for a transport failure, in gh's words",
          N.why(N.LIVE["tls"]).startswith("network: ") and "TLS handshake timeout" in N.why(N.LIVE["tls"]))
    check("why() says auth for a 401 and for no login, never network",
          all(N.why(N.LIVE[k]).startswith("auth: ") for k in ("401", "nologin", "nohosts")))
    check("why() keeps a 404 as gh's own answer", N.why(N.LIVE["404"]) == "gh failed (gh: Not Found (HTTP 404))")
    check("why() names a rate limit apart from auth", N.why(N.LIVE["rate"]).startswith("rate limit: "))
    check("words() is one line", "\n" not in N.words(N.LIVE["dns"]) and N.words("") == "no error text")


def _blinks_and_answers(check: Check) -> None:
    # a blink, then an answer: retried, one wait, counted
    for key in ("tls", "refused", "dns", "reset", "kill", "502", "h2", "runs", "workflows", "job"):
        N.reset()
        slept: list = []
        call, calls = _seq((1, "", N.LIVE[key]), OK3)
        got = N.read(call, ["api", "x"], sleep=slept.append)
        check(f"{key} then success -> recovered after one wait: {got} {slept}",
              got == OK3 and len(calls) == 2 and slept == [N.READ_WAITS[0]] and N.STATS["retries"] == 1
              and not N._STATE["dry"])
    # an ANSWER is returned once, untouched, in both tuple shapes
    for key in ("401", "nologin", "404", "rate", "403", "404eof", "missing"):
        N.reset()
        slept = []
        call, calls = _seq((1, "", N.LIVE[key]))
        got = N.read(call, ["api", "x"], sleep=slept.append)
        check(f"{key} is not retried, gh's words kept: {got}",
              got == (1, "", N.LIVE[key]) and len(calls) == 1 and not slept)
        call, calls = _seq((1, N.LIVE[key]))
        check(f"{key} (rc, out) shape is not retried",
              N.read(call, ["x"], sleep=slept.append) == (1, N.LIVE[key]) and not slept)


def _unstarted(check: Check) -> None:
    # A gh.exe WINDOWS COULD NOT START (2026-11-25 20:50Z, rc 3221225794 and no output): this
    # machine's blink. Retried, and named -- never a bare number, never "network" or "auth".
    for shape, good in (((UNSTARTED, "", ""), OK3), ((UNSTARTED, ""), OK2)):
        N.reset()
        slept: list = []
        call, calls = _seq(shape, good)
        got = N.read(call, ["api", "graphql"], sleep=slept.append)
        check(f"gh.exe did not start, then did -> recovered after one wait: {got} {slept}",
              got == good and len(calls) == 2 and slept == [N.READ_WAITS[0]] and N.STATS["retries"] == 1)
    N.reset()
    slept = []
    call, calls = _seq((UNSTARTED, "", ""))
    got = N.read(call, ["api", "graphql"], sleep=slept.append)
    check(f"gh.exe never starting is bounded and NAMED: {got}",
          got[:2] == (UNSTARTED, "") and len(calls) == 2 and N.classify(got[2]) == "local" and N.STATS["exhausted"] == 1
          and got[2] == "this machine: gh.exe could not start (exit 0xC0000142 STATUS_DLL_INIT_FAILED) on 2 attempt(s)"
          and N.why(got[2]) == got[2])   # what a status file carries is the WHOLE line, code and count kept
    N.reset()
    call, calls = _seq((UNSTARTED, "", ""))
    who = N.whoami(call, sleep=lambda s: None)
    check(f"the probe over a gh.exe that never starts: this machine, not auth, not network: {who}",
          who[0] is None and who[1].startswith("this machine: ") and len(calls) == len(N.PROBE_WAITS) + 1
          and who[1].endswith(f"(exit 0xC0000142 STATUS_DLL_INIT_FAILED) on {len(N.PROBE_WAITS) + 1} attempt(s)"))


def _nt_codes(check: Check) -> None:
    for code, word in ((0xC000013A, "interrupted"), (0xC0000005, "Windows ended gh.exe")):
        N.reset()
        slept: list = []
        call, calls = _seq((code, "", ""))
        got = N.read(call, ["api", "x"], sleep=slept.append)
        check(f"0x{code:08X} is named and NOT retried (only a process that never ran is asked again): {got}",
              len(calls) == 1 and not slept and got[:2] == (code, "") and word in got[2]
              and f"0x{code:08X}" in got[2] and "attempt" not in got[2] and N.classify(got[2]) == "local")
    # ...and only an NTSTATUS code WITH NO WORDS is Windows's: words decide, a plain failure is gh's
    for res in ((UNSTARTED, "", N.LIVE["404"]), (1, "", ""), (1, ""), (-9, "", ""), (0xBFFFFFFF, "", "")):
        N.reset()
        slept = []
        call, calls = _seq(res)
        check(f"{res} is not a gh.exe Windows ended: returned once, untouched",
              N.read(call, ["api", "x"], sleep=slept.append) == res and len(calls) == 1 and not slept)
    # THE EDGES of that rule, each one a mutant that survived the first mutation run: where the
    # words go a runner may put None or bare whitespace, and the (rc, out) shape has no third slot
    for res in ((UNSTARTED, "", None), (UNSTARTED, "", "\n"), (UNSTARTED, " \r\n")):
        N.reset()
        slept = []
        call, calls = _seq(res)
        got = N.read(call, ["api", "x"], sleep=slept.append)
        check(f"{res!r}: no words at all is still a gh.exe that never ran -- retried, named, same shape: {got}",
              len(calls) == 2 and len(got) == len(res) and got[:-1] == res[:-1]
              and "could not start" in got[-1] and got[-1].endswith("on 2 attempt(s)"))


def _nt_shapes(check: Check) -> None:
    N.reset()
    call, calls = _seq((0xC000013A, ""))
    got = N.read(call, ["api", "x"], sleep=lambda s: None)
    check(f"an interrupt in the (rc, out) shape is named in place, still two slots: {got}",
          len(calls) == 1 and len(got) == 2 and got[0] == 0xC000013A and "interrupted" in got[1])
    N.reset()
    call, calls = _seq((N.NT_FAILURE, "", ""))
    got = N.read(call, ["api", "x"], sleep=lambda s: None)
    check(f"the lowest NTSTATUS failure code is Windows's too: {got}",
          len(calls) == 1 and got[2] == "this machine: Windows ended gh.exe (exit 0xC0000000)")
    for res in ((None, "", ""), ("1", "", "")):
        N.reset()
        call, calls = _seq(res)
        check(f"{res!r}: an rc that is not a number is not compared with one: returned once, untouched",
              N.read(call, ["api", "x"], sleep=lambda s: None) == res and len(calls) == 1)
    check("gh's own words are the network's even when they quote ours",
          N.classify("dial tcp 203.0.113.7:443: this machine: connectex refused") == "network")


def _dry_unstarted(check: Check) -> None:
    # ...an unstarted gh.exe AFTER the run went dry gets one attempt and says why, like any blink
    N.reset()
    for _ in range(N.DRY_LIMIT):
        call, calls = _seq((UNSTARTED, "", ""))
        N.read(call, ["api", "x"], sleep=lambda s: None)
    call, calls = _seq((UNSTARTED, "", ""))
    got = N.read(call, ["api", "x"], sleep=lambda s: None)
    check(f"a gh.exe that never starts on a dry run: one attempt, named, and why it was not retried: {got}",
          len(calls) == 1 and got[2].startswith("this machine: ")
          and got[2].endswith(f"on 1 attempt(s) (not retried: {N.DRY_LIMIT} reads in a row had already spent every retry)"))
    # (with tenacity missing the note is longer and IS cut, mid pip path: code and count come first)
    check(f"...and that line still fits what a status file carries, whole ({len(got[2])} chars)",
          N.why(got[2]) == got[2])
    # ...a crash is not an ANSWER: it does not re-arm a run that went dry (reviewer finding)
    call, calls = _seq((0xC0000005, "", ""))
    N.read(call, ["api", "x"], sleep=lambda s: None)
    call, calls = _seq((UNSTARTED, "", ""))
    N.read(call, ["api", "x"], sleep=lambda s: None)
    check(f"a gh.exe crash on a dry run leaves it dry: the next read still gets one attempt ({len(calls)})",
          len(calls) == 1 and N._STATE["dry"] >= N.DRY_LIMIT)
    call, calls = _seq((1, "", N.LIVE["404"]), (UNSTARTED, "", ""))
    N.read(call, ["api", "x"], sleep=lambda s: None)
    N.read(call, ["api", "x"], sleep=lambda s: None)
    check(f"...while a real answer (a 404) does re-arm it: the next unstarted read is retried ({len(calls)})",
          len(calls) == 3)


def _exhausted(check: Check) -> None:
    # a blink on EVERY attempt: bounded, in words, the network marked down
    N.reset()
    slept: list = []
    call, calls = _seq((1, "", N.LIVE["tls"]))
    got = N.read(call, ["api", "x"], waits=N.PROBE_WAITS, sleep=slept.append)
    check(f"a transport failure on every attempt is bounded and says so: {got} {slept}",
          got[0] == 1 and len(calls) == len(N.PROBE_WAITS) + 1 and slept == list(N.PROBE_WAITS)
          and got[2] == f"{N.LIVE['tls']} on {len(N.PROBE_WAITS) + 1} attempt(s)" and N.classify(got[2]) == "network"
          and N.STATS == {"retries": len(N.PROBE_WAITS), "exhausted": 1, "not_asked": 0} and N._STATE["dry"] == 1)
    N.reset()
    call, calls = _seq((127, "", N.LIVE["kill"]))
    got = N.read(call, ["api", "x"], sleep=lambda s: None)
    check(f"our own timeout is named in words, never the command line: {got}",
          got[2] == "gh timed out (15s) on 2 attempt(s)" and N.classify(got[2]) == "network")
    N.reset()
    call, calls = _seq((1, N.LIVE["kill_type"]))
    got = N.read(call, ["x"], sleep=lambda s: None)
    check(f"a bare TimeoutExpired (a held-PR-gates runner) is a timeout too: {got}",
          got == (1, "gh timed out on 2 attempt(s)"))
    N.reset()
    call, calls = _seq((1, "", N.LIVE["502"]))
    got = N.read(call, ["api", "x"], sleep=lambda s: None)
    check(f"a gateway error on every attempt keeps gh's words: {got}",
          got[2] == "gh: Server Error (HTTP 502) on 2 attempt(s)" and N.classify(got[2]) == "gateway")
    # a long URL does not eat the cause: the exhausted read still says EOF, and names no query string
    N.reset()
    call, calls = _seq((1, N.LIVE["runs"]))
    got = N.read(call, ["run", "list"], sleep=lambda s: None)
    check(f"a prefixed transport error keeps its CAUSE past a long URL: {got}",
          got == (1, 'failed to get runs: Get "https://api.github.com/...": EOF on 2 attempt(s)')
          and N.classify(got[1]) == "network")


def _dry_limit(check: Check) -> None:
    # THE RUN IS BOUNDED (1): DRY_LIMIT reads in a row with no answer, then one attempt each
    N.reset()
    slept: list = []
    call, calls = _seq((1, "", N.LIVE["tls"]))
    for i in range(N.DRY_LIMIT):
        got = N.read(call, [f"r{i}"], sleep=slept.append)
        check(f"read {i + 1} of an outage still has its retry: {got}", got[2].endswith("on 2 attempt(s)"))
    got = N.read(call, ["next"], sleep=slept.append)
    check(f"after {N.DRY_LIMIT} exhausted reads in a row the next gets ONE attempt and says why: {got} {len(calls)}",
          len(calls) == 2 * N.DRY_LIMIT + 1 and len(slept) == N.DRY_LIMIT
          and got[2].endswith(f"on 1 attempt(s) (not retried: {N.DRY_LIMIT} reads in a row had already spent every retry)")
          and "network was" not in got[2])
    call, calls = _seq((1, "", N.LIVE["404"]), (1, "", N.LIVE["tls"]), OK3)
    N.read(call, ["c"], sleep=slept.append)
    got = N.read(call, ["d"], sleep=slept.append)
    check(f"an ANSWER (even a 404) re-arms the retry: {got} {slept}", got == OK3 and len(slept) == N.DRY_LIMIT + 1)
    # ONE exhausted read strips nothing from the next (reviewer F1: a 502 twice, or one slow query
    # killed twice, then a read that blinks once -- it must still be retried to its answer)
    for first in ("502", "kill"):
        N.reset()
        slept = []
        call, calls = _seq((1, "", N.LIVE[first]), (1, "", N.LIVE[first]), (127, "", N.LIVE["kill"]), OK3)
        spent = N.read(call, ["slow"], sleep=slept.append)
        got = N.read(call, ["next"], sleep=slept.append)
        check(f"{first} x2, then a timeout then success, recovers: {spent} {got}",
              spent[0] != 0 and "on 2 attempt(s)" in spent[2] and "not retried" not in spent[2]
              and got == OK3 and len(calls) == 4 and len(slept) == 2)


def _budget_late(check: Check) -> None:
    # THE RUN IS BOUNDED (2): the budget. Inside it late() is silent; past it, the reason in words
    with _clock() as t:
        N.reset()
        t[0] += 10 ** 6
        check("no budget -> never late", N.late() == "" and N.STATS["not_asked"] == 0)
        N.reset(budget_s=N.RUN_BUDGET_S)
        t[0] += N.RUN_BUDGET_S
        check("at the budget -> not late yet", N.late() == "")
        t[0] += 11
        check(f"past the budget -> late, in words, counted, and not a blink: {N.late()}",
              N.late() == f"not asked: this run had spent 431s of the {N.RUN_BUDGET_S:.0f}s it may spend asking GitHub"
              and N.STATS["not_asked"] == 2 and N.classify(N.late()) == "other")
        N.reset(budget_s=N.RUN_BUDGET_S)
        check("reset() restarts the clock", N.late() == "" and N.STATS["not_asked"] == 0)
        # a read that blinks INSIDE the budget and comes back past it is not asked a second time
        N.reset(budget_s=N.RUN_BUDGET_S)
        slept: list = []

        def slow_blink(argv: list[str]) -> tuple:
            t[0] += N.RUN_BUDGET_S + 1  # one 60 s-class call that carried the run over its budget
            return 1, "", N.LIVE["tls"]
        got = N.read(slow_blink, ["x"], sleep=slept.append)
        check(f"a retry is not STARTED past the budget: {got} {slept}",
              got[0] == 1 and not slept and got[2].endswith("on 1 attempt(s)") and N.STATS["retries"] == 0)


def _budget_waits(check: Check) -> None:
    with _clock() as t:
        # ...and the wait before the retry is part of "started": 3 s short of the budget with a 5 s
        # wait ahead is not retried; 6 s short is
        for short, want_naps in ((N.READ_WAITS[0] - 2, []), (N.READ_WAITS[0] + 1, [N.READ_WAITS[0]])):
            N.reset(budget_s=N.RUN_BUDGET_S)
            slept: list = []
            answers = iter(((1, "", N.LIVE["tls"]), OK3))

            def near(argv: list[str], short: float = short, answers=answers) -> tuple:
                t[0] += N.RUN_BUDGET_S - short if t[0] == N._STATE["t0"] else 0  # the FIRST attempt is the slow one
                return next(answers)
            got = N.read(near, ["x"], sleep=slept.append)
            check(f"{short:.0f}s short of the budget, a {N.READ_WAITS[0]:.0f}s wait ahead -> naps {want_naps}: {got} {slept}",
                  slept == want_naps and (got == OK3) == bool(want_naps))
        # ...and in a plan of SEVERAL waits (the run's first call) the wait weighed is the one about
        # to be slept, at every attempt. Each row: what one dead attempt costs under a 100 s budget
        # -> the waits slept. 43 s: after two attempts 91 s are gone, 15 more is past the budget
        # (5 would not be). 88 s: after one, 5 more fits (15 or 30 would not).
        waits3 = (5.0, 15.0, 30.0)
        for cost, want_naps in ((10.0, list(waits3)), (43.0, [5.0]), (88.0, [5.0])):
            N.reset(budget_s=100.0)
            slept = []

            def dead(argv: list[str], cost: float = cost) -> tuple:
                t[0] += cost
                return 1, "", N.LIVE["tls"]

            def nap(s: float, slept: list = slept) -> None:  # a wait costs the run its seconds, as a real one does
                slept.append(s)
                t[0] += s
            got = N.read(dead, ["x"], waits=waits3, sleep=nap)
            check(f"three waits planned, {cost:.0f}s an attempt, 100s budget -> naps {want_naps}: {got} {slept}",
                  slept == want_naps and got[2].endswith(f"on {len(want_naps) + 1} attempt(s)"))
    check("the budget leaves room under a 10 min task limit: one call in flight at the slowest timeout here "
          "(60 s), then the status write", N.RUN_BUDGET_S + 60 + 60 <= 600)


def _ride(check: Check) -> None:
    # ride(): the same loop for a READ that raises (urllib) -- a blink is ridden, an answer is not
    blinks = (urllib.error.URLError(TimeoutError("timed out")), urllib.error.URLError("getaddrinfo failed"),
              TimeoutError("The read operation timed out"), ConnectionResetError(10054, "reset"), _http(502), _http(522),
              ssl.SSLEOFError(8, "EOF occurred in violation of protocol"))
    for b in blinks:
        N.reset()
        slept: list = []
        fn, calls = _raising(b, "ok")
        got = N.ride(fn, sleep=slept.append)
        check(f"ride: {type(b).__name__} {getattr(b, 'code', '')} then an answer -> ridden, one wait",
              got == "ok" and len(calls) == 2 and slept == [N.READ_WAITS[0]] and N.STATS["retries"] == 1 and N.url_blink(b))
    for a in (_http(401), _http(403), _http(404), _http(500), ValueError("bad json"), RuntimeError("exit_code 1")):
        N.reset()
        slept = []
        fn, calls = _raising(a)
        try:
            N.ride(fn, sleep=slept.append)
            raised = None
        except Exception as e:  # noqa: BLE001
            raised = e
        check(f"ride: an ANSWER ({type(a).__name__} {getattr(a, 'code', '')}) is raised once, unchanged",
              raised is a and len(calls) == 1 and not slept and not N.url_blink(a) and N.STATS["exhausted"] == 0)
    N.reset()
    slept = []
    dead = urllib.error.URLError("no route")
    fn, calls = _raising(dead)
    try:
        N.ride(fn, waits=N.PROBE_WAITS, sleep=slept.append)
        raised = None
    except urllib.error.URLError as e:
        raised = e
    check(f"ride: a blink on every attempt is bounded and re-raised as itself: {len(calls)} {slept}",
          raised is dead and len(calls) == len(N.PROBE_WAITS) + 1 and slept == list(N.PROBE_WAITS)
          and N.STATS == {"retries": len(N.PROBE_WAITS), "exhausted": 1, "not_asked": 0})


def _sent_blink(check: Check) -> None:
    # every gateway code is a blink for a READ, by name (a set that lost one must fail here)
    for code in (502, 503, 504, 520, 521, 522, 523, 524):
        check(f"url_blink: HTTP {code} is a gateway giving up on a read", N.url_blink(_http(code)))
    check("url_blink: the gateway set is exactly those eight", len(N.GATEWAY_CODES) == 8)
    # sent_blink: only what provably did NOT arrive is asked again
    for name, exc, want in (
            ("a connect timeout (URLError)", urllib.error.URLError(TimeoutError("connect")), True),
            ("a refused / reset connect (URLError)", urllib.error.URLError(ConnectionResetError(10054, "reset")), True),
            ("DNS (URLError)", urllib.error.URLError("getaddrinfo failed"), True),
            ("a read timeout after the send", TimeoutError("read timed out"), False),
            ("a reset while reading the reply", ConnectionResetError(10054, "reset"), False),
            ("a dropped connection while reading the reply", RemoteDisconnected("closed"), False),
            ("a short body", IncompleteRead(b""), False),
            ("a TLS error while reading the reply", ssl.SSLEOFError(8, "EOF"), False),
            *((f"HTTP {c}", _http(c), c in (521, 522, 523)) for c in (401, 404, 500, 502, 503, 504, 520, 521, 522, 523, 524))):
        check(f"sent_blink: {name} -> {'asked again' if want else 'NOT asked again'}", N.sent_blink(exc) is want)
    N.reset()
    fn, calls = _raising(TimeoutError("ran long"), "ok")
    try:
        N.ride(fn, blink=N.sent_blink, sleep=lambda s: None)
        raised = None
    except TimeoutError as e:
        raised = e
    check("ride(blink=sent_blink): a command that ran long is raised once, never re-run", raised and len(calls) == 1)


def _ride_rearm(check: Check) -> None:
    # ride(): an ANSWER that is raised (a 404) re-arms the retry after an outage, as read()'s does
    N.reset()
    slept: list = []
    dead = urllib.error.URLError("no route")
    for _ in range(N.DRY_LIMIT):
        try:
            N.ride(_raising(dead)[0], sleep=slept.append)
        except urllib.error.URLError:
            pass
    check(f"ride: {N.DRY_LIMIT} dead reads in a row stop the retry",
          N._STATE["dry"] == N.DRY_LIMIT and len(slept) == N.DRY_LIMIT)
    try:
        N.ride(_raising(_http(404))[0], sleep=slept.append)
    except urllib.error.HTTPError:
        pass
    fn, calls = _raising(dead, "ok")
    check("ride: a raised ANSWER (404) re-arms the retry for the next read",
          N.ride(fn, sleep=slept.append) == "ok" and len(calls) == 2 and len(slept) == N.DRY_LIMIT + 1)
    check("stats() is STATS while the retry is available", N.stats() == N.STATS and "unavailable" not in N.stats())
    N.reset()
    boom = RuntimeError("the caller's own runner raised")
    try:
        N.read(lambda argv: (_ for _ in ()).throw(boom), ["x"], sleep=lambda s: None)
        raised = None
    except RuntimeError as e:
        raised = e
    check("read(): an exception from the caller's gh runner propagates as itself", raised is boom)


def _whoami(check: Check) -> None:
    # whoami: the first call of a run rides a blink of about a minute
    N.reset()
    slept: list = []
    call, calls = _seq((1, "", N.LIVE["tls"]), (127, "", N.LIVE["kill"]), OK3)
    check("whoami rides two blinks and answers",
          N.whoami(call, sleep=slept.append) == ("me", "") and slept == [5.0, 15.0])
    check("the probe's waits cover a blink of about a minute, bounded",
          45 <= sum(N.PROBE_WAITS) <= 90 and len(N.PROBE_WAITS) == 3)
    N.reset()
    call, calls = _seq((1, N.LIVE["dns"]))
    me, reason = N.whoami(call, sleep=lambda s: None)
    check(f"whoami on a dead network -> None + network wording, bounded: {reason}",
          me is None and reason.startswith("network: GitHub unreachable (error connecting to")
          and "4 attempt(s)" in reason and len(calls) == 4)
    N.reset()
    call, calls = _seq((1, "", N.LIVE["401"]))
    me, reason = N.whoami(call, sleep=lambda s: None)
    check(f"whoami on a 401 -> None + auth wording, ONE call: {reason}",
          me is None and reason == "auth: gh's credential is missing or was refused (gh: Bad credentials (HTTP 401))"
          and len(calls) == 1)
    N.reset()
    check("whoami with an empty login is not a pass", N.whoami(_seq((0, "\n", ""))[0])[0] is None)
    check("whoami reads (rc, out) too", N.whoami(_seq(OK2)[0]) == ("me", ""))


def _answering(t: list[float], cost: float, res: tuple = OK3):
    def call(argv: list[str]) -> tuple:
        t[0] += cost
        return res
    return call


def _priced_answers(check: Check) -> None:
    """A CALL'S TIMEOUT IS PRICED: priced, and an answer's cost (not a blink's) is what prices it."""
    with _clock() as t:
        N.reset()
        check(f"an idle run gives the floor, nothing grown: {N.call_timeout(15)} {N.TIMING}",
              N.call_timeout(15) == 15 and N.TIMING["grown"] == 0 and N.TIMING["longest_timeout_s"] == 15)
        N.read(_answering(t, 10.0), ["x"])
        priced = N.call_timeout(15)
        check(f"a 10 s answer prices the next call at 3x: {priced} {N.TIMING}",
              N.TIMING["slowest_s"] == 10.0 and priced == 30 and N.TIMING["grown"] == 1
              and N.TIMING["longest_timeout_s"] == 30)
        N.read(_answering(t, 40.0, (1, "", N.LIVE["404"])), ["x"])  # a 404 is an ANSWER: its cost counts
        check(f"a 40 s answer (even a 404) prices up to the ceiling, never past it: {N.call_timeout(15)}",
              N.TIMING["slowest_s"] == 40.0 and N.call_timeout(15) == N.TIMEOUT_CEIL_S)
        N.reset()
        N.TIMING["slowest_s"] = 10.3
        priced = N.call_timeout(15)
        check(f"a timeout is whole seconds, rounded UP (30.9 -> 31): {priced!r}", priced == 31 and type(priced) is int)
        N.reset()
        N.read(_answering(t, 30.0, (0xC000013A, "", "")), ["x"])  # Windows interrupted gh: nobody answered
        check(f"a call Windows ended prices nothing: {N.TIMING}", N.TIMING["slowest_s"] == 0.0)
        N.reset()
        check("_own_kill: our kill is ours; a url.Error that says 'timed out after' is the network's",
              N._own_kill((127, "", N.LIVE["kill"])) and not N._own_kill(
                  (1, "", 'Get "https://api.github.com/x": read timed out after 10 seconds')))
        check("a caller's floor over the ceiling is kept", N.call_timeout(120) == 120)
        N.read(_answering(t, 30.0, (1, "", N.LIVE["tls"])), ["x"], sleep=lambda s: None)
        check(f"a blink's cost prices nothing (no answer came): {N.TIMING}", N.TIMING["slowest_s"] == 0.0)


def _priced_backoff(check: Check) -> None:
    kill = N.LIVE["kill"]
    with _clock() as t:
        # BACKED OFF: each attempt after our own kill gets twice the last; the kills are not answers
        N.reset()
        given: list = []
        script = iter(((127, "", kill), (127, "", kill), OK3))

        def starved(argv: list[str]) -> tuple:
            given.append(N.call_timeout(15))
            res = next(script)
            t[0] += given[-1] if res[0] else 1.0
            return res
        got = N.read(starved, ["x"], waits=N.PROBE_WAITS, sleep=lambda s: None)
        check(f"killed twice -> 15, 30, 60, then answered; the kills price nothing: {given} {got} {N.TIMING}",
              given == [15, 30, 60] and got == OK3 and N.TIMING["slowest_s"] == 1.0 and N._STATE["kills"] == 0
              and N.call_timeout(15) == 15)
        # BOUNDED by the run's budget: never past what is left of it, floor kept
        N.reset(budget_s=100.0)
        N.TIMING["slowest_s"] = 20.0
        t[0] += 60.0
        check(f"40 s left, priced 60 -> 40: {N.call_timeout(15)}", N.call_timeout(15) == 40)
        t[0] += 35.0
        check(f"5 s left -> the floor, so a call begun in the budget ends by budget + floor: {N.call_timeout(15)}",
              N.call_timeout(15) == 15)


def _priced_which(check: Check) -> None:
    kill = N.LIVE["kill"]
    with _clock():
        # WHICH ONE WAS IT: a read that died on our own kills asks how long gh takes to start
        for took, want in ((40.0, "this machine: gh took 40s to print its version (normally <1 s), not GitHub -- "
                                  "gh timed out (15s) on 2 attempt(s)"),
                           (None, "this machine: gh could not print its version (normally <1 s), not GitHub -- "
                                  "gh timed out (15s) on 2 attempt(s)"),
                           (0.1, "gh timed out (15s) on 2 attempt(s)")):
            N.reset()
            asked: list = []
            got = N.read(_seq((127, "", kill))[0], ["x"], sleep=lambda s: None,
                         start=lambda took=took, asked=asked: (asked.append(1), took)[1])
            check(f"killed every time, gh starts in {took} -> {got[2]!r}",
                  got[2] == want and N.classify(got[2]) == ("network" if took == 0.1 else "local") and asked == [1])
        N.reset()
        asked = []
        call = _seq((127, "", kill))[0]
        for _ in range(3):
            got = N.read(call, ["x"], sleep=lambda s: None, start=lambda: (asked.append(1), 40.0)[1])
        check(f"the start is checked ONCE a run (an outage kills every read): {asked} {got[2]!r}",
              asked == [1] and got[2].startswith("this machine: gh took 40s"))
        N.reset()
        asked = []
        N.read(_seq((1, "", N.LIVE["tls"]))[0], ["x"], sleep=lambda s: None, start=lambda: (asked.append(1), 40.0)[1])
        N.read(_seq(OK3)[0], ["x"], start=lambda: (asked.append(1), 40.0)[1])
        check("no start check for a blink gh named, or an answer", not asked)
        N.reset()
        me, reason = N.whoami(_seq((127, "", kill))[0], sleep=lambda s: None, start=lambda: 40.0)
        check(f"the probe on a starved machine names the machine, its attempt count kept: {reason}",
              me is None and reason.startswith("this machine: gh took 40s") and reason.endswith("on 4 attempt(s)")
              and len(reason) <= 160)


def _priced_arithmetic(check: Check) -> None:
    kill = N.LIVE["kill"]
    with _clock() as t:
        # THE ARITHMETIC (module docstring): GitHub hanging AT the probe, every attempt killed at its
        # priced timeout, every wait slept, then the start check at the floor -- inside the budget
        N.reset(budget_s=N.RUN_BUDGET_S)

        def hung(argv: list[str]) -> tuple:
            t[0] += N.call_timeout(15)
            return 127, "", kill

        def nap(s: float) -> None:
            t[0] += s
        t0 = t[0]
        N.whoami(hung, sleep=nap, start=lambda: N.start_cost(hung))
        check(f"a probe into a hang costs 15+5+30+15+60+30+90 + a 15 s start check = 260 s: {t[0] - t0:.0f}",
              t[0] - t0 == 260 and t[0] - t0 < N.RUN_BUDGET_S)


def _no_tenacity(check: Check) -> None:
    # without tenacity: whoami refuses in words, read makes one attempt and says the retry was missing
    held = N.tenacity
    N.tenacity = None
    try:
        N.reset()
        call, calls = _seq(OK3)
        me, reason = N.whoami(call)
        check(f"no tenacity -> whoami is could-not-look naming the pip line, gh never asked: {reason}",
              me is None and reason == f"setup: {N.MISSING_DEP}" and not calls)
        call, calls = _seq((1, "", N.LIVE["tls"]), OK3)
        got = N.read(call, ["x"], sleep=lambda s: None)
        check(f"no tenacity -> read is one attempt, saying so: {got}", len(calls) == 1 and N.MISSING_DEP in got[2])
        dead = urllib.error.URLError("no route")
        fn, calls = _raising(dead, "ok")
        try:
            N.ride(fn, sleep=lambda s: None)
            raised = None
        except urllib.error.URLError as e:
            raised = e
        check("no tenacity -> ride is one attempt, and stats() says the retry is missing",
              raised is dead and len(calls) == 1 and N.stats().get("unavailable") == N.MISSING_DEP)
    finally:
        N.tenacity = held
        N.reset()


_CONCERNS = (
    _classify, _blinks_and_answers, _unstarted, _nt_codes, _nt_shapes, _dry_unstarted, _exhausted, _dry_limit,
    _budget_late, _budget_waits, _ride, _sent_blink, _ride_rearm, _whoami,
    _priced_answers, _priced_backoff, _priced_which, _priced_arithmetic, _no_tenacity,
)


def run() -> list[str]:
    fails: list[str] = []

    def check(name: str, ok: bool) -> None:
        if not ok:
            fails.append(name)

    for concern in _CONCERNS:
        try:
            concern(check)
        except Exception as e:  # noqa: BLE001 -- a concern that crashed is a failure, not a traceback
            fails.append(f"{concern.__name__} crashed: {type(e).__name__}: {e}")
    return fails
