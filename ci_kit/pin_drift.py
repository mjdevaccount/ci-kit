"""ci-pin-drift: does this repo pin the NEWEST release of a kit? Exit 1 when it lags.

WHY. Once a kit lives in one place, a fix lands there and reaches a consumer only when that
consumer bumps its pin. Nothing fails when it does not: the consumer keeps running the old copy,
green. That is the drift the per-repo copies had (two copies byte-identical only by luck, a third
already diverged), moved from the code into the pin. So a consumer runs this on a schedule, and a
red scheduled run is what a schedule audit already watches.

WHAT IT READS. Every `--file` given is scanned for exact-version pins of the kit named by
`--remote` (its last path component, `.git` stripped; override with `--name`):

    <name>@v1.1.0                                pyproject / requirements / a workflow `uses:`
    <name>?tag=v1.1.0  <name>.git?tag=v1.1.0     uv.lock's git source
    <name>/releases/download/v1.1.0/<asset>      a release-asset wheel URL (pyproject / uv.lock)
    <name>==1.1.0  <name>[extra,...]==1.1.0      a PEP 508 exact pin of a kit on an index (PyPI),
                                                 read as tag v1.1.0; the name PEP 503-normalized

A WORKSPACE RELEASING PACKAGES BY THEIR OWN TAGS (`--package PKG`, v1.108.0). A repo that tags
each package `<pkg>-vX.Y.Z` (one repo, several packages, each on its own release line) is read per
package: the pins are `<name>@<pkg>-vX.Y.Z` / `?tag=<pkg>-vX.Y.Z` / a release asset under that tag,
and the newest release is the highest `<pkg>-vX.Y.Z` tag, so another package's release is never
this one's lag. An index pin (`<pkg>==X.Y.Z`) is not read in this mode: such a package is installed
from the repo, not an index.

Moving refs (`@v1`) and SHA pins are deliberately NOT pins here: `v1` cannot lag by construction,
and a SHA says nothing comparable. Neither is a range (`>=1.1.0`) or a pre-release (`==1.1.0rc1`).
The newest release is the highest `vX.Y.Z` tag on `--remote` (`git ls-remote --tags`), so a
runner reads it with the same credential that installs the package.

GRACE (`--grace-hours`, default 48 since v1.35.0, 24 before; 2026-11-09). A pin is STALE only once the FIRST release past
it is older than the grace; until then it is PENDING: printed, exit 0. Renovate bumps a kit pin
"at any time" (renovate/default.json5 "first-party kits"), but hosted Renovate runs on its own
cadence and the bump PR then waits in the CI queue, so a daily cron read the lag the day after
every kit release (a consumer's pin-drift red 11-08 and 11-09, each a fresh tag Renovate had not
reached yet) -- red that cleared itself is noise that teaches a reader to skip the red. Moving
the cron after Renovate cannot fix that: Renovate's run time is not ours. The age is the
release's (an annotated tag's tagger date, a lightweight tag's commit date), read by a blobless
depth-1 fetch of just those tags into a throwaway repo. A pin is PENDING only if EVERY release
newer than it has a date and every one is younger than the grace -- by DATE, not by version: a
tag made late or re-made (a consumer kit's v1.19.0 is dated after its v1.20.0) must not let a fresh low
version hide a stale pin. A release date it cannot read, or one in the FUTURE (clock skew), gets
NO grace: unknown is not "young". A pin naming no release is never graced. The throwaway repo
holds no credential, so a PRIVATE kit's dates are unreadable and its lag fails closed (strict).
`--grace-hours 0` is the old strict check. 48h since v1.35.0: Renovate now opens a kit bump only in
its DAILY window (renovate/default.json5 "first-party kits", 00:00-11:59 ET since 2026-11-20), so a
release just after the window waits ~12h for it and then the queue's landing time; 24h would go red
on every such release that the next morning lands. The window is a filter on runs Mend starts, so a
repo Mend runs rarely can miss one window: 48h gives it two.

A REMOTE READ IS TRIED THREE TIMES, EACH BOUNDED (v1.47.0). `git ls-remote` and the date fetch
each ran once with a 120s limit; a connection that stalled (a consumer's nightly, 2026-11-26: one
ssh that never answered, the next remote read fine a second later) spent the whole limit and the
run went red as "could not look". Now each try gets 40s, so three tries fit in the old limit, a
failed try is printed, and an answer that needed a retry is a `::warning::` on the run -- a stall
that recovered must still be SEEN. Three failures are still exit 2 (ls-remote) or no grace (dates).
Each date-fetch try gets its OWN bare repo: a fetch killed at its limit leaves `shallow.lock`, and a
second fetch into that repo fails on the lock at once, whatever the remote does.

EXIT. 0 every pin is the newest tag, or lags only within the grace - 1 a pin is stale, or names
no release tag (each printed with file:line) - 2 could not look: a file missing, NO pin found in
any file (a check that found nothing to compare has verified nothing), the remote unreachable,
or no semver tag on it.
"""

from __future__ import annotations

import argparse
import pathlib
import re
import subprocess
import sys
import tempfile
import time

#: a `--package` name: hyphen-joined lowercase words, never ending `-v` (the tag's own separator)
PACKAGE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*(?<!-v)")
REMOTE_TRIES = 3        # one stalled connection must not decide the verdict
REMOTE_TRY_S = 40       # per try: three fit inside the 120s the single try had
REMOTE_PAUSE_S = 2      # between tries: three failures in one second are one look, not three
_sleep = time.sleep


def name_of(remote: str) -> str:
    """The kit's repo name as it appears in a pin: the remote's last path component, no `.git`."""
    tail = remote.replace(chr(92), "/").rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return tail[:-4] if tail.endswith(".git") else tail


def prefix_of(package: str) -> str:
    """The text before X.Y.Z in a release tag: `v`, or `<package>-v` for a per-package release line."""
    return f"{package}-v" if package else "v"


def tag_re(prefix: str = "v") -> re.Pattern[str]:
    """An `ls-remote --tags` line naming a release tag of this shape, the tag captured."""
    return re.compile(r"refs/tags/(" + re.escape(prefix) + r"\d+\.\d+\.\d+)$")


def pin_re(name: str, prefix: str = "v") -> re.Pattern[str]:
    """`name` as a whole word (not `my-name`), optionally `.git`, then EITHER a GitHub release
    asset (`name/releases/download/v1.1.0/<wheel>`: a kit no index publishes) OR an optional path
    inside the repo (a reusable workflow: `name/.github/workflows/x.yml@v1.1.0`) and `@` or
    `?tag=` -- then an EXACT vX.Y.Z (or `<prefix>X.Y.Z`), not a pre-release (`-rc1`), not a longer
    dotted string."""
    tag = r"(" + re.escape(prefix) + r"\d+\.\d+\.\d+)"
    return re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?:\.git)?(?:"
                      + r"/releases/download/" + tag + r"/"
                      + r"|(?:/[^@\s?#\"']*)?(?:@|\?tag=)" + tag + r"(?![\w.-]))")


def index_pin_re(name: str) -> re.Pattern[str]:
    """A PEP 508 exact pin of `name` on a package index: `name==1.1.0` or `name[a,b]==1.1.0`.
    The name is matched PEP 503-normalized (`-`, `_`, `.` runs equal, any case), so
    `my_kit==1.0.0` pins `my-kit`. Only `==` with an EXACT X.Y.Z counts: a range, a
    pre-release (`==1.0.0rc1`) or a local/post version is not a release pin."""
    parts = [re.escape(p) for p in re.split(r"[-_.]+", name) if p]
    return re.compile(r"(?<![\w.-])" + r"[-_.]+".join(parts) + r"(?:\s*\[[^\]]*\])?\s*==\s*"
                      + r"(\d+\.\d+\.\d+)(?![\w.+!-])", re.IGNORECASE)


def _ver(tag: str) -> tuple[int, ...]:
    return tuple(int(x) for x in tag.rsplit("v", 1)[1].split("."))


def pins_in(text: str, name: str, package: str = "") -> list[tuple[int, str]]:
    """(line number, pinned tag) for every exact-version pin of `name` in `text`, in line order.
    An index pin's `1.1.0` is reported as the tag it was released from, `v1.1.0`; with `package`,
    only `<package>-vX.Y.Z` pins are read and no index pin is."""
    rx, ix = pin_re(name, prefix_of(package)), None if package else index_pin_re(name)
    out: list[tuple[int, int, str]] = []
    for i, ln in enumerate(text.splitlines(), 1):
        out += [(i, m.start(), m.group(1) or m.group(2)) for m in rx.finditer(ln)]
        out += [(i, m.start(), "v" + m.group(1)) for m in ix.finditer(ln)] if ix else []
    return [(i, tag) for i, _, tag in sorted(out)]


def read_remote(argv, what: str, run=None) -> tuple[subprocess.CompletedProcess | None, str]:
    """(the answer, "") or (None, why the last try failed). Each try is bounded; a git that is not
    there raises OSError to the caller (retrying cannot install it). `argv` is the command, or a
    function of the try number that returns it -- for a read that must not reuse what a killed
    try left behind."""
    why = ""
    for n in range(1, REMOTE_TRIES + 1):
        if n > 1:
            _sleep(REMOTE_PAUSE_S)
        try:
            r = (run or subprocess.run)(argv(n) if callable(argv) else argv,
                                        capture_output=True, check=False, timeout=REMOTE_TRY_S)
        except subprocess.TimeoutExpired:
            why = f"no answer in {REMOTE_TRY_S}s"
        else:
            if r.returncode == 0:
                if n > 1:
                    print(f"::warning::ci-pin-drift: {what} answered on try {n}/{REMOTE_TRIES} "
                          f"(the try before it: {why}) -- a remote read that needs a second look "
                          f"is the runner's network or the host's, not this repo's pins")
                return r, ""
            detail = r.stderr.decode("utf-8", errors="replace").strip().splitlines()
            why = detail[-1] if detail else "no output"
        print(f"ci-pin-drift: {what}: try {n}/{REMOTE_TRIES} failed ({why})", file=sys.stderr)
    return None, why


def release_tags(remote: str, prefix: str = "v") -> list[str]:
    """Every `<prefix>X.Y.Z` tag on `remote` (`vX.Y.Z` by default), or exit 2."""
    try:
        r, why = read_remote(["git", "ls-remote", "--tags", "--refs", remote], f"git ls-remote {remote}")
    except OSError as exc:
        print(f"ci-pin-drift: could not run git ls-remote on {remote}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if r is None:
        print(f"ci-pin-drift: git ls-remote {remote} failed {REMOTE_TRIES} time(s) "
              f"({why}) -- exit 2, could not look", file=sys.stderr)
        raise SystemExit(2)
    rx = tag_re(prefix)
    tags = [m.group(1) for ln in r.stdout.decode("utf-8", errors="replace").splitlines()
            if (m := rx.search(ln.strip()))]
    if not tags:
        print(f"ci-pin-drift: no {prefix}X.Y.Z tag on {remote} -- exit 2, nothing to compare against",
              file=sys.stderr)
        raise SystemExit(2)
    return tags


def tag_dates(remote: str, tags: list[str]) -> dict[str, int]:
    """Unix creation time of each of `tags` on `remote` (annotated: tagger date; lightweight: the
    commit's), from a blobless depth-1 fetch of only those tags into a throwaway repo. A tag it
    cannot read is simply absent: the caller gives it no grace."""
    if not tags:
        return {}
    try:  # the temp dir itself (create AND cleanup) is inside: a crash here is no grace, never exit 1
        with tempfile.TemporaryDirectory(prefix="ci-pin-drift-", ignore_cleanup_errors=True) as d:
            repos: list[str] = []

            def g(repo: str, *args: str) -> subprocess.CompletedProcess:
                return subprocess.run(["git", "-C", repo, *args], capture_output=True, check=False, timeout=30)

            def fetch(n: int) -> list[str]:
                # a FRESH repo per try: a fetch killed at its limit leaves `shallow.lock` behind, and
                # every later fetch into that repo fails on the lock at once -- a retry that cannot work
                repos.append(str(pathlib.Path(d) / f"try{n}"))
                subprocess.run(["git", "init", "-q", "--bare", repos[-1]], capture_output=True, check=False,
                               timeout=30)
                return ["git", "-C", repos[-1], "fetch", "-q", "--no-tags", "--depth=1", "--filter=blob:none",
                        remote, *[f"+refs/tags/{t}:refs/tags/{t}" for t in tags]]
            r, why = read_remote(fetch, f"release dates from {remote}")
            if r is None:
                print(f"ci-pin-drift: could not fetch release dates from {remote} "
                      f"({why}) -- no grace applied", file=sys.stderr)
                return {}
            out = g(repos[-1], "for-each-ref", "--format=%(refname:short) %(creatordate:unix)", "refs/tags")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"ci-pin-drift: could not read release dates: {exc} -- no grace applied", file=sys.stderr)
        return {}
    dates: dict[str, int] = {}
    for ln in out.stdout.decode("utf-8", errors="replace").splitlines():
        tag, _, ts = ln.strip().partition(" ")
        if tag in tags and ts.isdigit():
            dates[tag] = int(ts)
    return dates


def newer_than(pin: str, tags: list[str]) -> list[str]:
    """Every release this pin is missing."""
    return [t for t in tags if _ver(t) > _ver(pin)]


def pending_age_h(pin: str, tags: list[str], dates: dict[str, int], grace_h: float,
                  now: float) -> float | None:
    """Hours since the OLDEST (by date) release `pin` is missing, if EVERY missing release is
    dated and in [0, grace) -- else None: stale, or a date that cannot be trusted (unread, future)."""
    ages = [(now - dates[t]) / 3600 if t in dates else None for t in newer_than(pin, tags)]
    if not ages or any(h is None or not 0 <= h < grace_h for h in ages):
        return None
    return max(h for h in ages if h is not None)


def _name(a: argparse.Namespace) -> str | None:
    """The kit's name in a pin, or None (printed why) when it cannot be named or `--package` is no name."""
    name = a.name or name_of(a.remote)
    if not name:
        print(f"ci-pin-drift: cannot derive a kit name from {a.remote!r}; pass --name", file=sys.stderr)
        return None
    if a.package and not PACKAGE.fullmatch(a.package):
        print(f"ci-pin-drift: --package {a.package!r} is not a package name ([a-z0-9-])", file=sys.stderr)
        return None
    return name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ci-pin-drift", description=__doc__.splitlines()[0])
    ap.add_argument("--file", action="append", required=True,
                    help="file to scan for <name>@vX.Y.Z pins (repeatable)")
    ap.add_argument("--remote", required=True, help="the kit's git remote (its tags are the releases)")
    ap.add_argument("--name", default="", help="the kit's name in a pin (default: from --remote)")
    ap.add_argument("--package", default="",
                    help="read <name>@<package>-vX.Y.Z pins against the <package>-vX.Y.Z tags "
                         "(a workspace that releases each package on its own tag)")
    ap.add_argument("--grace-hours", type=float, default=48.0,
                    help="a lag whose every missing release is younger than this is PENDING, "
                         "not a finding (default 48; 0 = strict)")
    a = ap.parse_args(argv)
    if a.grace_hours < 0:
        print("ci-pin-drift: --grace-hours must be >= 0", file=sys.stderr)
        return 2
    name = _name(a)
    if name is None:
        return 2
    prefix = prefix_of(a.package)

    found: list[tuple[str, int, str]] = []
    for f in a.file:
        p = pathlib.Path(f)
        if not p.is_file():
            print(f"ci-pin-drift: {f} does not exist -- exit 2, could not look", file=sys.stderr)
            return 2
        try:
            text = p.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"ci-pin-drift: could not read {f}: {exc} -- exit 2, could not look", file=sys.stderr)
            return 2
        found += [(f, ln, tag) for ln, tag in pins_in(text, name, a.package)]
    if not found:
        print(f"ci-pin-drift: no {name}@{prefix}X.Y.Z pin in {a.file} -- exit 2: a drift check that "
              f"found no pin has verified nothing (did the pin move to a file not listed?)", file=sys.stderr)
        return 2

    tags = release_tags(a.remote, prefix)
    name = f"{name} {a.package}" if a.package else name   # the release line, in every message below
    newest = max(tags, key=_ver)
    # A pin that names no release (a typo, a bump past the newest tag, a deleted tag) is a
    # finding too: nothing installs from a workflow comment or a doc, so nothing else would fail.
    phantom = [(f, ln, tag) for f, ln, tag in found if tag not in tags]
    lag = [(f, ln, tag) for f, ln, tag in found if tag in tags and _ver(tag) < _ver(newest)]
    pending: list[tuple[str, int, str, float]] = []
    if lag and a.grace_hours > 0:
        missing = sorted({t for _, _, tag in lag for t in newer_than(tag, tags)}, key=_ver)
        dates, now = tag_dates(a.remote, missing), time.time()
        ages = {tag: pending_age_h(tag, tags, dates, a.grace_hours, now) for _, _, tag in lag}
        pending = [(f, ln, tag, ages[tag]) for f, ln, tag in lag if ages[tag] is not None]
        lag = [(f, ln, tag) for f, ln, tag in lag if ages[tag] is None]
    if pending:
        print(f"ci-pin-drift: PENDING - {len(pending)} pin(s) behind {name} {newest}, within the "
              f"{a.grace_hours:g}h grace (the bump is Renovate's; red if still behind after it):")
        for f, ln, tag, age in pending:
            print(f"  {f}:{ln}: {tag} (oldest missing release {age:.1f}h ago)")
    if phantom:
        print(f"ci-pin-drift: {len(phantom)} pin(s) name no {name} release tag (newest is {newest}):")
        for f, ln, tag in phantom:
            print(f"  {f}:{ln}: {tag}")
    if lag:
        print(f"ci-pin-drift: {len(lag)} pin(s) behind {name} {newest}:")
        for f, ln, tag in lag:
            print(f"  {f}:{ln}: {tag}")
        print("  bump the pin (and the lockfile) -- a kit fix that never reaches this repo is not a fix here")
    if phantom or lag:
        return 1
    if not pending:
        print(f"ci-pin-drift: OK - {len(found)} pin(s), all at the newest {name} tag {newest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
