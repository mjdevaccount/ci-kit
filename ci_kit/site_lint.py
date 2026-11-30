"""The per-file SITE-COUNT lint, defined once: scan, fixture selftest, CLI -- and `check`, the same
CLI for a PASS/FAIL gate that has no baseline at all.

A site lint is a predicate `findings_in(source, origin) -> [line]` plus mechanics every such gate
shares: a per-file count ratchet (`RatchetCount`) or a set-of-keys one (`RatchetSet`),
`{bad,good}.py` fixtures with `# BAD` markers, and exit 0 clean / 1 grown or slack / 2 could not
look. A second site lint written as a copy of the first is what a clone gate refuses, so the mechanics live here and
each lint keeps its predicate, its baseline header and its voice (the advice printed on a
regression).

READING. `count_sites` takes an optional `read(path, rel) -> str` and defaults to `read_source`
below, which keeps the two properties that mattered: BOM-tolerant (`utf-8-sig`, so a BOM'd file is
not mistaken for broken code) and exit 2 on a file it cannot decode -- never a silent skip.
"""

from __future__ import annotations

import argparse
import collections
import os
import pathlib
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NoReturn

from ci_kit import discover
from ci_kit.ratchet import RatchetCount, RatchetSet

FindingsIn = Callable[[str, str], list[int]]
Reader = Callable[[pathlib.Path, str], str]

#: BOM-tolerant on purpose: `utf-8` turns a BOM'd file into a SyntaxError that looks like broken code.
ENCODING = "utf-8-sig"


def _blind(rel: str, exc: BaseException, *, gate: str) -> NoReturn:
    print(f"{gate}: DID NOT FINISH LOOKING -- {rel}: {type(exc).__name__}: {exc}", file=sys.stderr)
    raise SystemExit(2)


def read_source(path: pathlib.Path, rel: str, *, gate: str = "site-lint") -> str:
    """The file's text decoded `utf-8-sig`, or exit 2 naming it."""
    try:
        return path.read_text(encoding=ENCODING)
    except (OSError, UnicodeDecodeError) as exc:
        _blind(rel, exc, gate=gate)


#: What a waiver's reason is stripped of before its length is judged (an em dash included).
_WAIVER_LEAD = " :-—"


def waived_lines(text: str, waiver: str, *, min_reason: int = 8) -> tuple[set[int], list[tuple[int, str]]]:
    """(lines carrying a JUSTIFIED `waiver`, [(lineno, stripped line)] carrying a BARE one).

    A waiver must say why: the text after the marker, stripped of leading ` :-` and em dashes,
    must be at least `min_reason` characters, else the line is BARE and the gate reports it rather
    than honouring it -- a waiver that costs nothing to write reproduces the defect it waives.
    The marker matches anywhere on the line, followed by a word boundary. v1.14.0: three
    trade-data gates (`# zero-ok`, `# null-ok`, the hardcoded-None waiver) each carried this loop."""
    pattern = re.compile(re.escape(waiver) + r"\b(.*)$")
    good: set[int] = set()
    bare: list[tuple[int, str]] = []
    for i, line in enumerate(text.splitlines(), start=1):
        m = pattern.search(line)
        if not m:
            continue
        if len(m.group(1).lstrip(_WAIVER_LEAD).strip()) >= min_reason:
            good.add(i)
        else:
            bare.append((i, line.strip()))
    return good, bare


def repo_on_path(root: pathlib.Path, marker: str) -> None:
    """Put `root` first on `sys.path` when THIS checkout holds `marker` (a root-relative file).

    For a gate that imports its own repo's package (a registry it audits). Conditional on purpose:
    a must-fire fixture repo holds only SOURCES under its root and relies on the installed package,
    so an unconditional insert would shadow it with a half tree. Idempotent. v1.14.0: two
    trade-data gates (lint_llm_surfaces, lint_watched_surfaces) each carried this."""
    if (root / marker).is_file() and str(root) not in sys.path:
        sys.path.insert(0, str(root))


def gate_root(arg: pathlib.Path | None) -> pathlib.Path:
    """The checkout a gate reads: `--root`, else `$CI_KIT_ROOT`, else the git toplevel of cwd
    (exit 2 outside a checkout). v1.49.0: the order every kit gate already spelled by hand."""
    env = os.environ.get("CI_KIT_ROOT")
    return (arg or (pathlib.Path(env) if env else None) or discover.repo_root()).resolve()


def dir_floors(values: Sequence[str], *, gate: str, default: int = 1) -> dict[str, int]:
    """`--dir DIR[:FLOOR]` values as {dir: floor}, each dir its OWN scan floor (v1.49.0).

    PER DIR, because a total hides a directory the scan read nothing from: `service/` alone clears
    any total floor whether `sources/` was read or not (trade-data row 33, 2026-10-03). No `--dir`
    at all is exit 2: a gate told to rule nothing has verified nothing."""
    out: dict[str, int] = {}
    for v in values:
        d, sep, n = v.rpartition(":") if ":" in v else (v, "", "")
        d = norm_dir(d)
        if sep and not (n.strip().isdigit() and int(n) >= 1):
            print(f"{gate}: --dir {v!r}: the floor after ':' must be a whole number >= 1 -- a floor "
                  f"of 0 is a directory the gate may read nothing from and still pass", file=sys.stderr)
            raise SystemExit(2)
        out[d] = int(n) if sep else default
    if not out:
        print(f"{gate}: no --dir given -- a gate that rules no directory cannot look", file=sys.stderr)
        raise SystemExit(2)
    return out


def norm_dir(d: str) -> str:
    """A repo-relative dir as `discover` spells it: `/` separators, no `./`, no trailing `/`; `.` = root."""
    d = d.strip().replace(chr(92), "/")
    while d.startswith("./"):
        d = d[2:]
    return d.strip("/") or "."


class _ArgsFileParser(argparse.ArgumentParser):
    """`@FILE` reads one argument per line; a blank line or a `#` comment line is skipped, so an
    args file can say WHY a flag is there (argparse's default reads both as an argument)."""

    def convert_arg_line_to_args(self, arg_line: str) -> list[str]:
        s = arg_line.strip()
        return [] if not s or s.startswith("#") else [s]


def args_parser(prog: str, doc: str | None) -> argparse.ArgumentParser:
    """`@FILE` (one argument per line, `#` comments skipped) + `--root` (v1.50.0): the base of
    `gate_parser`, for a gate that takes no `--dir` (an args file must read the same everywhere)."""
    ap = _ArgsFileParser(prog=prog, fromfile_prefix_chars="@", description=(doc or "").split("\n", 1)[0])
    ap.add_argument("--root", type=pathlib.Path, default=None)
    return ap


def gate_parser(prog: str, doc: str | None, *, baseline: str | None = None,
                dir_meta: str = "DIR[:FLOOR]") -> argparse.ArgumentParser:
    """The flags every python-tree gate shares (v1.49.0): `@FILE` (one argument per line), `--root`,
    `--dir` (repeatable, see `dir_floors`), `--selftest`; with a default `baseline` path also
    `--baseline` and `--write-baseline` (alias `--write`, the spelling the source repo shipped)."""
    ap = args_parser(prog, doc)
    ap.add_argument("--dir", action="append", default=[], metavar=dir_meta)
    ap.add_argument("--selftest", action="store_true")
    if baseline is not None:
        ap.add_argument("--baseline", type=pathlib.Path, default=pathlib.Path(baseline))
        ap.add_argument("--write-baseline", "--write", action="store_true", dest="write")
        ap.add_argument("--slack-ok", default=None, metavar="REASON", dest="slack_ok",
                        help="let a baseline row stay looser than the tree; the REASON is required")
    return ap


def ratchet_argv(a: argparse.Namespace) -> list[str]:
    """The flags a `gate_parser` CLI forwards to `run` (v1.81.0): `--write`, `--slack-ok REASON`."""
    out = ["--write"] if getattr(a, "write", False) else []
    reason = getattr(a, "slack_ok", None)
    return out + (["--slack-ok", reason] if reason is not None else [])


def _slack_reason(argv: Sequence[str], slack_ok: str | None, *, gate: str) -> str | None:
    """The reason slack is allowed: `--slack-ok REASON` in argv, else the `slack_ok` kwarg, else
    None (slack fails). A reason under 8 characters is exit 2: an opt-out that costs nothing to
    write is the loose baseline it waives (the `waived_lines` rule)."""
    reason = slack_ok
    for i, arg in enumerate(argv):
        if arg == "--slack-ok":
            reason = argv[i + 1] if i + 1 < len(argv) else ""
        elif arg.startswith("--slack-ok="):
            reason = arg.split("=", 1)[1]
    if reason is not None and len(reason.lstrip(_WAIVER_LEAD).strip()) < 8:
        print(f"{gate}: --slack-ok needs a reason of 8+ characters, got {reason!r}", file=sys.stderr)
        raise SystemExit(2)
    if reason is not None and reason.startswith("-"):
        # run() finds its mode flags by membership in argv: a reason spelled `--selftest` or
        # `--write` would switch the mode instead of explaining the slack.
        print(f"{gate}: --slack-ok reason may not start with '-', got {reason!r}", file=sys.stderr)
        raise SystemExit(2)
    return reason


def parse_gate(ap: argparse.ArgumentParser, argv: Sequence[str] | None, *, gate: str,
               selftest: Callable[[], list[str]]) -> tuple[argparse.Namespace, pathlib.Path, dict[str, int]]:
    """Parse a `gate_parser` CLI -> (args, root, {dir: floor}) (v1.50.0). `--selftest` EXITS here
    (0 passed, 2 failed), so no gate can forget to short-circuit it before touching the tree."""
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        raise SystemExit(selftest_exit(gate, selftest))
    return a, gate_root(a.root), dir_floors(a.dir, gate=gate)


def selftest_exit(gate: str, selftest: Callable[[], list[str]]) -> int:
    """`--selftest` for a gate whose CLI parses its own flags: 0 passed, 2 failed (never 1)."""
    return check(["--selftest"], gate=gate, scan=list, selftest=selftest, selftest_fail=2)


def under(root: pathlib.Path, p: pathlib.Path) -> pathlib.Path:
    """A baseline path as given on the command line, relative to the gated checkout's root."""
    return p if p.is_absolute() else root / p


def count_sites(root: pathlib.Path, scan_dirs: Sequence[str], exempt: Iterable[str],
                findings_in: FindingsIn, *, gate: str,
                read: Reader | None = None) -> tuple[dict[str, int], int]:
    """({tracked file: site count} for files with any, number of files scanned)."""
    skip = set(exempt)
    counts: dict[str, int] = collections.Counter()
    files = [f for f in discover.tracked(scan_dirs, root=root) if f not in skip]
    for rel in files:
        text = read(root / rel, rel) if read else read_source(root / rel, rel, gate=gate)
        n = len(findings_in(text, rel))
        if n:
            counts[rel] = n
    return dict(counts), len(files)


def fixture_selftest(root: pathlib.Path, fixtures: pathlib.Path, findings_in: FindingsIn,
                     *, noun: str) -> list[str]:
    """Both directions, on the checked-in fixtures: every `# BAD` line of bad.py is flagged and
    nothing else there is; good.py is silent."""
    fails: list[str] = []
    bad_p, good_p = fixtures / "bad.py", fixtures / "good.py"
    for p in (bad_p, good_p):
        if not p.exists():
            return [f"fixture missing: {p.relative_to(root).as_posix()}"]
    bad = bad_p.read_text(encoding="utf-8")
    want = [i for i, ln in enumerate(bad.splitlines(), 1) if ln.rstrip().endswith("# BAD")]
    got = findings_in(bad, "bad.py")
    if not want:
        fails.append("bad.py has no `# BAD` lines - the fixture proves nothing")
    for ln in sorted(set(want) - set(got)):
        fails.append(f"MISSED {noun} at bad.py:{ln}")
    for ln in sorted(set(got) - set(want)):
        fails.append(f"flagged an unmarked line bad.py:{ln}")
    for ln in findings_in(good_p.read_text(encoding="utf-8"), "good.py"):
        fails.append(f"FALSE POSITIVE at good.py:{ln}")
    return fails


def run(argv: Sequence[str], *, gate: str, scan: Callable[[], Mapping[str, int] | Iterable[str]],
        scanned: Callable[[], int], scan_dirs: Sequence[str], ratchet: RatchetCount | RatchetSet,
        selftest: Callable[[], list[str]], gained: str, advice: Sequence[str],
        floor: int = 100, selftest_fail: int = 1, write_flags: Sequence[str] = ("--write",),
        header: Callable[[int], str] | None = None, describe: Callable[..., str] | None = None,
        ok: Callable[[Any, list[Any]], str] | None = None,
        written: Callable[[Any], str] | None = None,
        hard: Callable[[Any], list[str]] | None = None, slack_ok: str | None = None) -> int:
    """The CLI: `--selftest`, `--write`, or check. Exit 0 clean - 1 findings - 2 could not look.

    SLACK FAILS (v1.81.0). A baseline row looser than the tree (a count above the file's sites, a
    key no longer found) leaves the gate armed at the OLD height: the file can regrow to it and
    pass. So slack is a finding and the row tightens in the same PR (the write flag). A gate whose
    baseline may stay loose says why: `--slack-ok REASON` in argv (`gate_parser` adds it and
    `ratchet_argv` forwards it), or `slack_ok=` for a gate whose `hard()` already reports slack in
    its own words. A reason under 8 characters is exit 2.

    `floor` is the fewest files the scan must have read (see `discover.require_scanned`); 100 is
    what the first two site lints over a `service/` tree shipped with.

    TWO RATCHET SHAPES, ONE CLI. With a `RatchetCount`, `scan()` returns {key: count} and a new
    key or a grown count fails. With a `RatchetSet`, `scan()` returns the current keys (any
    iterable -- a mapping counts by its keys) and a key the baseline does not list fails.
    Everything else is the same: the selftest flag, exit 2 on a crashed scan, the floor, the write,
    the shrink note. A check that must refuse beyond the ratchet (a second floor, a missing input)
    raises from `scan` -- `SystemExit(2)` passes through, any other exception is reported as 2.

    THE VOICE STAYS THE CALLER'S. Every hook is optional and has the default this module always
    printed:
      header(n)          the line above the regressions
      describe(...)      one regression: (key, now, base) for a count ratchet, (key) for a set
      ok(current, slack) the clean line; slack = `shrunk()` rows (count) or gone keys (set)
      written(current)   the line after a baseline write
    `hard(current)` returns findings NO baseline can grant (a waiver with no reason, a baselined key
    that vanished from the scan): each is printed and fails the run alongside the regressions.
    `selftest_fail` is the exit code of a failing `--selftest` (gates that shipped 2 keep 2);
    `write_flags` are the spellings that re-freeze the baseline (`--write`, `--write-baseline`).
    """
    slack_reason = _slack_reason(argv, slack_ok, gate=gate)  # first: a reason may not pose as a mode flag
    if "--selftest" in argv:
        fails = selftest()
        for f in fails:
            print(f"  SELFTEST FAIL: {f}")
        print(f"{gate}: selftest {'FAILED' if fails else 'OK'}")
        return selftest_fail if fails else 0
    try:
        current = scan()
    except Exception as e:                              # noqa: BLE001 - exit 2 IS the report
        print(f"{gate}: DID NOT FINISH LOOKING - {type(e).__name__}: {e}")
        return 2
    discover.require_scanned(scanned(), gate=gate, dirs=scan_dirs, floor=floor)
    is_set = isinstance(ratchet, RatchetSet)
    if any(f in argv for f in write_flags):
        ratchet.path.parent.mkdir(parents=True, exist_ok=True)
        n = ratchet.write(set(current) if is_set else current)  # type: ignore[arg-type]
        print(written(current) if written else _written(gate, n, current, is_set=is_set))
        return 0
    if is_set:
        keys = set(current)
        grown: list[Any] = ratchet.regressions(keys)
        slack: list[Any] = sorted(ratchet.load() - keys)
    else:
        grown = ratchet.regressions(current)  # type: ignore[arg-type]
        slack = ratchet.shrunk(current)  # type: ignore[arg-type,union-attr]
    unbaselined = hard(current) if hard else []
    loose = slack if slack_reason is None else []
    if grown or unbaselined or loose:
        if grown:
            print(header(len(grown)) if header else (
                f"{gate}: {len(grown)} new {gained} the baseline does not list:" if is_set
                else f"{gate}: {len(grown)} file(s) gained {gained}:"))
        for row in grown:
            print(f"  {_describe(row, describe, is_set=is_set)}")
        for line in unbaselined:
            print(f"  {line}")
        if grown or unbaselined:
            for line in advice:
                print(f"  {line}")
        if loose:
            print(_slack_header(gate, len(loose), ratchet.path.name, write_flags, is_set=is_set))
            for row in loose:
                print(f"  {row}" if is_set else f"  {row[0]}: {row[1]} site(s), baseline {row[2]}")
        return 1
    print(ok(current, slack) if ok else _ok(gate, scanned(), current, slack, write_flags[0], is_set=is_set))
    return 0


def _slack_header(gate: str, n: int, baseline: str, write_flags: Sequence[str], *, is_set: bool) -> str:
    what = "key(s) no longer found" if is_set else "row(s) above the file's count"
    fix = (f"run {write_flags[0]} in the same PR (or pass --slack-ok REASON)" if write_flags
           else f"delete or lower the row(s) in {baseline} in the same PR")
    return (f"{gate}: {n} baseline {what} -- the gate stays armed at the old height until it "
            f"tightens; {fix}:")


def _written(gate: str, n: int, current: Any, *, is_set: bool) -> str:
    if is_set:
        return f"{gate}: baseline written, {n} key(s)"
    return f"{gate}: baseline written, {n} file(s), {sum(current.values())} site(s)"


def _describe(row: Any, describe: Callable[..., str] | None, *, is_set: bool) -> str:
    if is_set:
        return describe(row) if describe else str(row)
    rel, now, base = row
    return describe(rel, now, base) if describe else f"{rel}: {now} site(s), baseline {base}"


def _ok(gate: str, scanned: int, current: Any, slack: list[Any], write_flag: str, *, is_set: bool) -> str:
    if is_set:
        tail = f", {len(slack)} baseline key(s) gone - tighten with {write_flag}" if slack else ""
        return f"{gate}: OK - {scanned} scanned, {len(set(current))} grandfathered, none new{tail}"
    tail = f", {len(slack)} file(s) shrank - tighten with {write_flag}" if slack else ""
    return (f"{gate}: OK - {scanned} scanned, {sum(current.values())} grandfathered site(s) "
            f"in {len(current)} file(s), none new{tail}")


def check(argv: Sequence[str], *, gate: str, scan: Callable[[], Sequence[Any]],
          selftest: Callable[[], list[str]], selftest_fail: int = 1,
          selftest_report: Callable[[list[str]], str | None] | None = None,
          modes: Mapping[str, Callable[[], int]] | None = None,
          scanned: Callable[[], int] | None = None, scan_dirs: Sequence[str] = (), floor: int = 1,
          header: Callable[[int], str] | None = None, describe: Callable[[Any], str] | None = None,
          advice: Sequence[str] = (), ok: Callable[[], str] | None = None,
          report: Callable[[Sequence[Any]], None] | None = None) -> int:
    """The PASS/FAIL CLI: `--selftest`, a gate's own mode flags, or check. Exit 0 clean - 1
    findings - 2 could not look. The sibling of `run` for a gate with NO baseline: every finding
    fails and nothing can grandfather one, so there is no write flag unless a mode adds one.

    `scan()` returns the findings (any sequence; empty = clean). A scan that cannot look prints
    its own reason and raises `SystemExit(2)` -- it passes through; any other exception is printed
    as DID NOT FINISH LOOKING and is 2. With `scanned`, the scan must have read at least `floor`
    inputs (`discover.require_scanned`): a gate that read nothing has verified nothing.

    `modes` maps a flag to a callable returning the exit code (`--list-allowed`, `--report`, a
    refused `--write`); the first flag present in `argv` runs instead of the check. Flags that
    carry a VALUE (`--dsn X`, `--today D`) are the gate's to parse before it calls `check`.

    THE VOICE STAYS THE CALLER'S. On findings the default prints `header(n)` (else
    `<gate>: N finding(s)`), each `describe(f)` indented two spaces (else `str(f)`), then
    `advice`; clean prints `ok()` (else `<gate>: OK`). A gate whose output does not fit that shape
    (stderr, a summary after the list, an OK line that still exits 1) passes `report(findings)`,
    which is called on BOTH outcomes and prints everything itself -- the exit code stays the kit's.
    `selftest_report(fails)` replaces the selftest's lines (None prints nothing);
    `selftest_fail` is a failing selftest's exit code (gates that shipped 2 keep 2).
    """
    if "--selftest" in argv:
        fails = selftest()
        if selftest_report is not None:
            text = selftest_report(fails)
            if text is not None:
                print(text)
        else:
            for f in fails:
                print(f"  SELFTEST FAIL: {f}")
            print(f"{gate}: selftest {'FAILED' if fails else 'OK'}")
        return selftest_fail if fails else 0
    for flag, mode in (modes or {}).items():
        if flag in argv:
            return mode()
    try:
        findings = list(scan())
    except Exception as e:                              # noqa: BLE001 - exit 2 IS the report
        print(f"{gate}: DID NOT FINISH LOOKING - {type(e).__name__}: {e}")
        return 2
    if scanned is not None:
        discover.require_scanned(scanned(), gate=gate, dirs=scan_dirs, floor=floor)
    if report is not None:
        report(findings)
    elif findings:
        print(header(len(findings)) if header else f"{gate}: {len(findings)} finding(s)")
        for f in findings:
            print(f"  {describe(f) if describe else f}")
        for line in advice:
            print(f"  {line}")
    else:
        print(ok() if ok else f"{gate}: OK")
    return 1 if findings else 0
