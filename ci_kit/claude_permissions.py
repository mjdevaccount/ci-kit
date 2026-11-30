"""ci-claude-permissions: a Claude Code `permissions.deny` list denies every destructive command and
no routine one.

MOVED FROM a consumer (v1.76.0). `.claude/settings.json` is a guard path: its deny list is what stops
a headless session, holding broad `git` / `uv` / `python` allows, from pushing the default branch,
force-pushing, skipping a hook or discarding a working tree. Three review rounds in the source repo
each found the previous round's patterns either missed a spelling (`-n` for `--no-verify`) or
over-matched prose (`git commit * -n *` denied any message containing ` -n `). Each round's only
proof was a hand emulation; this is that emulation, committed, so a pattern edit is judged in CI.

THE MATCHER, emulated from the permissions documentation (Claude Code's own matcher is not
installable in CI): `Bash(prefix:*)` is a raw prefix match; otherwise `*` matches any run of
characters, spaces included; a non-`Bash(...)` rule (an MCP tool, `PowerShell(...)`) matches no
shell command. One assumption is pinned: `prefix:*` has no word boundary, so `git clean:*` also
denies `git cleanup-x`. That errs toward the ROUTINE side, so a DESTRUCTIVE entry must never rely
on it (write every prefix rule's command with its trailing space).

THE CONTRACT is two command lists the repo keeps beside its settings, one command per line, `#`
comments: every ROUTINE command (what a session runs every turn) is denied by no rule, and every
DESTRUCTIVE command is denied by at least one. A new deny that swallows a routine command fails
here before it stops a session; a destructive spelling a reviewer finds goes into the list with
the pattern that closes it.

  ci-claude-permissions --routine FILE --destructive FILE [--settings .claude/settings.json]
                        [--root DIR] [--selftest]

Exit 0 clean, 1 findings, 2 could not look (settings missing, not JSON, or no permissions.deny
list; a command list missing or empty).
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
from collections.abc import Sequence

from ci_kit import site_lint

GATE = "ci-claude-permissions"
_RULE = re.compile(r"^Bash\((.*)\)$", re.S)


def compile_rule(rule: str) -> re.Pattern[str] | None:
    """The documented matcher: `prefix:*` is a prefix; otherwise `*` is any run of characters."""
    m = _RULE.match(rule)
    if not m:
        return None  # a non-Bash rule matches no shell command
    body = m.group(1)
    if body.endswith(":*"):
        return re.compile("^" + re.escape(body[:-2]) + ".*$", re.S)
    return re.compile("^" + ".*".join(re.escape(p) for p in body.split("*")) + "$", re.S)


def findings(deny: Sequence[str], routine: Sequence[str], destructive: Sequence[str]) -> list[str]:
    rules = [(r, compile_rule(r)) for r in deny]
    out = []
    for cmd in routine:
        hits = [r for r, rx in rules if rx and rx.match(cmd)]
        if hits:
            out.append(f"routine command denied: {cmd!r} by {hits}")
    for cmd in destructive:
        if not any(rx and rx.match(cmd) for _, rx in rules):
            out.append(f"destructive command not denied: {cmd!r}")
    return out


def load_deny(path: pathlib.Path) -> list[str] | None:
    """The deny list, or None when the file is missing, not JSON, or has no list (the blind case)."""
    try:
        deny = json.loads(path.read_text(encoding="utf-8"))["permissions"]["deny"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return list(deny) if isinstance(deny, list) else None


def load_commands(path: pathlib.Path) -> list[str] | None:
    """One command per line, `#` comment lines and blanks skipped; None when missing or empty."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    cmds = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    return cmds or None


def selftest() -> list[str]:
    """Both directions on inputs built here."""
    f = []
    bad = findings(["Bash(git commit:*)"], ["git commit -m x"], ["git push -f origin x"])
    if len(bad) != 2 or "routine" not in bad[0] or "destructive" not in bad[1]:
        f.append(f"a swallowing deny and an unmet destructive command should be two findings, got {bad}")
    if findings(["Bash(git push -f*)"], ["git commit -m x"], ["git push -f origin x"]):
        f.append("a deny that meets its destructive command and spares the routine one should be clean")
    if findings(["Bash(git commit * -n *)"], [], ["git commit -m wip -n x"]):
        f.append("a mid-pattern `*` must match a run that contains spaces")
    if compile_rule("mcp__x__y") is not None or compile_rule("PowerShell(git push -f*)") is not None:
        f.append("a non-Bash rule must match no shell command")
    return f


def main(argv: Sequence[str] | None = None) -> int:
    ap = site_lint.args_parser("ci-claude-permissions", __doc__)
    ap.add_argument("--settings", type=pathlib.Path, default=pathlib.Path(".claude/settings.json"))
    ap.add_argument("--routine", type=pathlib.Path, default=None, metavar="FILE")
    ap.add_argument("--destructive", type=pathlib.Path, default=None, metavar="FILE")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        return site_lint.selftest_exit(GATE, selftest)
    root = site_lint.gate_root(a.root)
    seen: dict[str, int] = {}

    def scan() -> list[str]:
        if a.routine is None or a.destructive is None:
            print(f"{GATE}: could not look: --routine FILE and --destructive FILE are both required")
            raise SystemExit(2)
        deny = load_deny(site_lint.under(root, a.settings))
        if deny is None:
            print(f"{GATE}: could not look: {a.settings} is missing, not JSON, or has no permissions.deny list")
            raise SystemExit(2)
        lists = {}
        for name, p in (("routine", a.routine), ("destructive", a.destructive)):
            cmds = load_commands(site_lint.under(root, p))
            if cmds is None:
                print(f"{GATE}: could not look: the {name} list {p} is missing or empty")
                raise SystemExit(2)
            lists[name] = cmds
        seen.update(deny=len(deny), routine=len(lists["routine"]), destructive=len(lists["destructive"]))
        return findings(deny, lists["routine"], lists["destructive"])

    return site_lint.check(
        [], gate=GATE, scan=scan, selftest=selftest,
        ok=lambda: (f"{GATE}: OK ({seen['deny']} deny rules; {seen['routine']} routine commands pass, "
                    f"{seen['destructive']} destructive denied)"))


if __name__ == "__main__":
    sys.exit(main())
