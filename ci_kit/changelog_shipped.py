#!/usr/bin/env python3
"""ci-changelog-shipped: a PR that adds lines under a changelog section whose release is already tagged.

WHY. A Keep a Changelog file collects a PR's entries under `## [Unreleased]`; a release PR renames
that heading to `## [X.Y.Z]` and the tag publishes it. A PR opened before the release and updated
after it (a bot merging main in) merges CLEANLY -- git sees the PR's lines inserted below the same
`### Added` it inserted them below before -- and the entries now sit under the shipped version,
which they were never part of. The next release's notes omit them, and nothing fails: a consumer,
2026-12-01, a feature's three entries filed under a release cut an hour earlier.

WHAT IS COMPARED. The changelog at `git merge-base <base-ref> HEAD` against the working tree. Every
non-blank line the PR ADDS is assigned to the nearest `## [<version>]` heading above it; a line
under a version whose tag (`<tag-prefix><version>`) exists is a finding. `[Unreleased]` and a
version not yet tagged (the release PR itself) are fine. Editing a shipped section on purpose is
rare and deliberate: do it in a PR that changes nothing else, and accept the red there.

Exit 0 = no added line under a tagged version (or no changelog); 1 = findings; 2 = could not look
(a shallow clone, no merge base, or added lines under a version while the checkout holds no tags
with the prefix at all -- a checkout without tags would pass blind).

  ci-changelog-shipped [--path CHANGELOG.md] [--base-ref origin/main] [--tag-prefix v]
  ci-changelog-shipped --selftest
"""
from __future__ import annotations

import argparse
import difflib
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ci_kit import discover, site_lint

GATE = "changelog-shipped"
#: A version heading: `## [1.2.3]`, `## [1.2.3] - 2026-12-01`, `## [2.0.0-rc.1]`, `## [v1.2.3]`, and the
#: unbracketed `## 1.2.3` / `## Unreleased` other generators write. Any other `## ` heading is not a section.
HEADING = re.compile(r"^##\s+(?:\[([^\]]+)\]|(v?\d+\.\d+\S*|unreleased)(?=\s|$))", re.IGNORECASE)
#: A link reference definition (`[1.2.0]: https://...`): the release PR rewrites these below the
#: oldest section, which is not an entry filed under it.
LINK_REF = re.compile(r"^\[[^\]]+\]:\s")


def _section(line: str) -> str | None:
    m = HEADING.match(line)
    return None if m is None else (m.group(1) or m.group(2)).strip()


@dataclass(frozen=True)
class Finding:
    line: int
    version: str
    text: str


def _blind(msg: str) -> None:
    print(f"{GATE}: DID NOT FINISH LOOKING -- {msg}", file=sys.stderr)
    raise SystemExit(2)


def added_under(old: str, new: str) -> list[tuple[int, str, str]]:
    """`(line number in new, section, text)` for every non-blank line `new` adds to `old`.

    The section is the nearest `## [...]` heading above the line, `""` above the first one.
    """
    a, b = old.splitlines(), new.splitlines()
    section, sections = "", []
    for line in b:
        found = _section(line)
        if found is not None:
            section = found
        sections.append(section)
    out: list[tuple[int, str, str]] = []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("insert", "replace"):
            out += [(j + 1, sections[j], b[j]) for j in range(j1, j2)
                    if b[j].strip() and _section(b[j]) is None and not LINK_REF.match(b[j])]
    return out


def _tag(version: str, prefix: str) -> str:
    """`## [v1.2.3]` already carries the prefix; `## [1.2.3]` gets it."""
    return version if prefix and version.startswith(prefix) else f"{prefix}{version}"


def findings(old: str, new: str, shipped: Callable[[str], bool]) -> list[Finding]:
    """Added lines under a version `shipped` says is tagged. `[Unreleased]` is never shipped."""
    return [Finding(n, v, t) for n, v, t in added_under(old, new)
            if v and v.lower() != "unreleased" and shipped(v)]


def _git(root: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=False, timeout=120)


def _base_text(root: pathlib.Path, path: str, base_ref: str) -> str:
    if _git(root, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        _blind("shallow clone: the merge base is not visible; CI needs fetch-depth: 0")
    mb = _git(root, "merge-base", base_ref, "HEAD")
    sha = mb.stdout.strip()
    if mb.returncode != 0 or not sha:
        _blind(f"no merge base between {base_ref} and HEAD ({mb.stderr.strip() or 'empty'})")
    shown = _git(root, "show", f"{sha}:{path}")
    return shown.stdout if shown.returncode == 0 else ""


SELFTEST_OLD = "# Changelog\n\n## [Unreleased]\n\n## [1.1.0] - 2026-12-01\n\n### Added\n\n- shipped thing\n"
SELFTEST_MISFILED = ("# Changelog\n\n## [Unreleased]\n\n## [1.1.0] - 2026-12-01\n\n### Added\n\n"
                     "- new thing\n- shipped thing\n")
SELFTEST_GOOD = ("# Changelog\n\n## [Unreleased]\n\n### Added\n\n- new thing\n\n## [1.1.0] - 2026-12-01\n\n"
                 "### Added\n\n- shipped thing\n")
SELFTEST_RELEASE = "# Changelog\n\n## [Unreleased]\n\n## [1.2.0] - 2026-12-02\n\n### Added\n\n- new thing\n\n" \
                   "## [1.1.0] - 2026-12-01\n\n### Added\n\n- shipped thing\n"
SELFTEST_LINKS_OLD = SELFTEST_GOOD + "\n[Unreleased]: u/compare/v1.1.0...HEAD\n[1.1.0]: u/releases/v1.1.0\n"
SELFTEST_LINKS_RELEASE = SELFTEST_RELEASE + ("\n[Unreleased]: u/compare/v1.2.0...HEAD\n[1.2.0]: u/compare/v1.1.0...v1.2.0\n"
                                             "[1.1.0]: u/releases/v1.1.0\n")
SELFTEST_BARE_OLD = "# Changelog\n\n## 1.1.0\n\n- shipped thing\n"
SELFTEST_BARE_MISFILED = "# Changelog\n\n## 1.1.0\n\n- new thing\n- shipped thing\n"


def selftest() -> list[str]:
    fails: list[str] = []
    tagged = {"1.1.0"}.__contains__
    bad = findings(SELFTEST_OLD, SELFTEST_MISFILED, tagged)
    if [(f.version, f.text) for f in bad] != [("1.1.0", "- new thing")]:
        fails.append(f"a line added under the tagged 1.1.0 was not the one finding: {bad}")
    if findings(SELFTEST_OLD, SELFTEST_GOOD, tagged):
        fails.append("a line added under [Unreleased] fired")
    if findings(SELFTEST_GOOD, SELFTEST_RELEASE, tagged):
        fails.append("a release PR moving [Unreleased] to the untagged 1.2.0 fired")
    if findings(SELFTEST_LINKS_OLD, SELFTEST_LINKS_RELEASE, tagged):
        fails.append("a release PR updating the link references below the oldest section fired")
    if [f.version for f in findings(SELFTEST_BARE_OLD, SELFTEST_BARE_MISFILED, tagged)] != ["1.1.0"]:
        fails.append("a line added under the unbracketed `## 1.1.0` was not found")
    if _tag("v1.1.0", "v") != "v1.1.0" or _tag("1.1.0", "v") != "v1.1.0":
        fails.append("a `v`-prefixed heading is not looked up as its own tag")
    if not findings(SELFTEST_OLD, SELFTEST_MISFILED, lambda _v: True):
        fails.append("blind: nothing fired with every version tagged")
    return fails


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="ci-changelog-shipped", description=__doc__.split("\n", 1)[0])
    ap.add_argument("--path", default=None, help="the changelog, repo-relative (default CHANGELOG.md; a path "
                    "given explicitly must exist)")
    ap.add_argument("--base-ref", default=os.environ.get("CI_KIT_CHANGELOG_BASE_REF") or "origin/main")
    ap.add_argument("--tag-prefix", default="v", help="a version's tag is <prefix><version>")
    ap.add_argument("--root", type=pathlib.Path, default=None)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)
    path = args.path or "CHANGELOG.md"
    state: dict[str, Any] = {"note": "", "checked": 0}

    def scan() -> list[Finding]:
        root = discover.repo_root((args.root or pathlib.Path.cwd()).resolve())
        new_path = root / path
        if not new_path.exists():
            if args.path is not None:
                _blind(f"--path {path} does not exist in the working tree: a wrong path would pass forever")
            state["note"] = f" -- no {path} in the working tree"
            return []
        old = _base_text(root, path, args.base_ref)
        new = new_path.read_text(encoding="utf-8")
        tags = set(_git(root, "tag", "-l", f"{args.tag_prefix}*").stdout.split())
        versioned = [x for x in added_under(old, new) if x[1] and x[1].lower() != "unreleased"]
        if versioned and not tags:
            _blind(f"lines were added under a version, but the checkout holds no `{args.tag_prefix}*` tag; "
                   "fetch tags (actions/checkout fetch-depth: 0)")
        state["checked"] = len(added_under(old, new))
        return findings(old, new, lambda v: _tag(v, args.tag_prefix) in tags)

    return site_lint.check(
        ["--selftest"] if args.selftest else [], gate=GATE, scan=scan, selftest=selftest,
        header=lambda n: f"{GATE}: {n} line(s) added under a version that is already tagged in {path}:",
        describe=lambda f: f"{path}:{f.line} [{f.version}] {f.text.strip()[:100]}",
        advice=["a release already shipped this section; these lines were never part of it (often a clean",
                "merge of main after a release renamed [Unreleased]). Move them under ## [Unreleased]."],
        ok=lambda: f"{GATE}: OK -- {state['checked']} added line(s), none under a tagged version{state['note']}")


if __name__ == "__main__":
    raise SystemExit(main())
