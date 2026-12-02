#!/usr/bin/env python3
"""mcp_contract -- an MCP server's `tools/list` is a contract: snapshot it, diff it, lint it.

WHY. Every client config, agent definition and hook that names a tool is written against
`tools/list`. A rename there silently disarms whatever named the old tool, and no unit suite
notices, because no unit test starts the server and asks what it serves. So the full list -- names,
descriptions, input and output schemas, annotations, `_meta` -- is committed next to the code, and
CI fails on any difference until the snapshot is regenerated IN THE SAME CHANGE, where a reviewer
sees the contract move as a diff.

THE CHECKS, on the list the server actually serves (asked through the pinned MCP Inspector CLI,
`ci_kit/mcp_inspector.py`, over stdio, HTTP or SSE):
  * the server answers and lists at least one tool, each name once;
  * every tool has a non-empty description (a model cannot choose a tool it cannot read about);
  * every tool carries MCP annotations: `readOnlyHint` always, and `destructiveHint` on every tool
    that is not read-only (a client that sees neither has to guess whether to ask first);
  * no tool name matches a forbidden pattern (`--forbid-file`: one Python regex per line, `#`
    comments, matched with re.search against the name in snake_case, so `placeOrder` is read as
    `place_order`) -- for a server that must never expose a class of verb;
  * `--check`: the served tools equal the snapshot's `tools`. Only `tools` is compared: the
    snapshot's other keys (who generated it, any notes) and the server's version and negotiated
    protocol are not the tool contract, so an SDK bump alone stays green.

A rename is reported as one tool added and one removed, both named, above a unified diff.

  ci-mcp-contract --check SNAPSHOT [--forbid-file F] [--env NAME[=VALUE] ...] [--cwd DIR]
                  [--timeout S] -- <server command ... | URL>
  ci-mcp-contract --write SNAPSHOT [same flags] -- <server command ... | URL>
  ci-mcp-contract --check SNAPSHOT --served FILE      # a saved Inspector / tools/list JSON
  ci-mcp-contract --selftest                          # every check fails on a planted defect

Exit 0 clean, 1 findings, 2 could not look (no server, the server never answered, Node.js or the
Inspector unavailable, a missing or non-JSON snapshot, an unreadable forbid file). A checker that
crashed must not read as a pass.
"""

from __future__ import annotations

import argparse
import difflib
import json
import pathlib
import re
import sys
from collections.abc import Sequence

from ci_kit import mcp_inspector
from ci_kit.mcp_inspector import CouldNotLook

GATE = "ci-mcp-contract"
NL = "\n"


def snake(name: str) -> str:
    """`placeSimpleOrder` -> `place_simple_order`; any non-alphanumeric run -> one `_`."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def load_patterns(path: pathlib.Path) -> list[re.Pattern[str]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CouldNotLook(f"--forbid-file {path}: {exc}") from None
    out = []
    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if line and not line.startswith("#"):
            try:
                out.append(re.compile(line))
            except re.error as exc:
                raise CouldNotLook(f"--forbid-file {path}:{n}: not a regex ({exc})") from None
    if not out:
        raise CouldNotLook(f"--forbid-file {path} holds no pattern: it would forbid nothing")
    return out


def lint(tools: Sequence[dict], forbid: Sequence[re.Pattern[str]]) -> list[str]:
    out: list[str] = []
    if not tools:
        out.append("tools/list returned ZERO tools: the server runs but exposes nothing")
    seen: set[str] = set()
    for t in sorted(tools, key=lambda t: str(t.get("name", ""))):
        name = str(t.get("name") or "?")
        if name in seen:
            out.append(f"{name}: served more than once (a client keeps one and drops the other)")
        seen.add(name)
        if not str(t.get("description") or "").strip():
            out.append(f"{name}: empty description (a model cannot choose it correctly)")
        ann = t.get("annotations") or {}
        if not isinstance(ann.get("readOnlyHint"), bool):
            out.append(f"{name}: no readOnlyHint annotation")
        elif ann["readOnlyHint"] is False and not isinstance(ann.get("destructiveHint"), bool):
            out.append(f"{name}: not read-only and no destructiveHint annotation")
        out.extend(f"{name}: name matches forbidden pattern {p.pattern!r}" for p in forbid if p.search(snake(name)))
    return out


def snapshot_doc(tools: Sequence[dict]) -> dict:
    """Sorted by name, so serving order never reads as a contract change."""
    return {"generated_by": GATE, "tools": sorted(tools, key=lambda t: str(t.get("name", "")))}


def render(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + NL


def load_snapshot(path: pathlib.Path) -> list[dict]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CouldNotLook(f"{path}: {exc} (create it with --write)") from None
    except json.JSONDecodeError as exc:
        raise CouldNotLook(f"{path} is not JSON: {exc}") from None
    tools = doc.get("tools") if isinstance(doc, dict) else None
    if not isinstance(tools, list):
        raise CouldNotLook(f"{path} has no `tools` list")
    return tools


def snapshot_diff(committed: Sequence[dict], served: Sequence[dict]) -> list[str]:
    """Empty when equal; else the names added/removed (a rename is one of each), then a diff."""
    old_doc, new_doc = snapshot_doc(committed), snapshot_doc(served)
    old_text, new_text = render(old_doc), render(new_doc)
    if old_text == new_text:  # the JSON text, never dict equality: in Python 1 == True and 0 == False
        return []
    old = {str(t.get("name")) for t in committed}
    new = {str(t.get("name")) for t in served}
    summary = []
    if new - old:
        summary.append(f"tools added: {sorted(new - old)}")
    if old - new:
        summary.append(f"tools removed: {sorted(old - new)}")
    if not summary:
        summary.append("same tool names; a description, schema or annotation changed")
    diff = difflib.unified_diff(old_text.splitlines(), new_text.splitlines(),
                                "committed", "served", lineterm="", n=2)
    return summary + list(diff)[:200]


def served_tools(served: pathlib.Path | None, target: Sequence[str], env: Sequence[str], cwd: str | None,
                 timeout_s: float) -> list[dict]:
    if served is None:
        return mcp_inspector.list_tools(target, env=env, cwd=cwd, timeout_s=timeout_s)
    if target:
        raise CouldNotLook("--served and a server command are exclusive: which list is the contract?")
    return load_snapshot(served)


def run(mode: str, snapshot: pathlib.Path, *, forbid_file: pathlib.Path | None = None,
        served: pathlib.Path | None = None, target: Sequence[str] = (), env: Sequence[str] = (),
        cwd: str | None = None, timeout_s: float = 120.0) -> int:
    try:
        forbid = load_patterns(forbid_file) if forbid_file else []
        committed = load_snapshot(snapshot) if mode == "check" else None
        tools = served_tools(served, target, env, cwd, timeout_s)
    except CouldNotLook as exc:
        print(f"{GATE}: DID NOT LOOK -- {exc}")
        return 2
    findings = lint(tools, forbid)
    if committed is None:
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text(render(snapshot_doc(tools)), encoding="utf-8", newline=NL)
        print(f"{GATE}: wrote {len(tools)} tool(s) to {snapshot}")
    else:
        diff = snapshot_diff(committed, tools)
        if diff:
            findings.append(f"tools/list differs from {snapshot}. If the change is intended, announce it: re-run with "
                            f"--write {snapshot} and commit the snapshot in this change."
                            + "".join(NL + "      " + ln for ln in diff))
    if findings:
        print(f"{GATE}: {len(tools)} tool(s) served, {len(findings)} finding(s):")
        for f in findings:
            print(f"  - {f}")
        return 1
    print(f"{GATE}: clean -- {len(tools)} tool(s), snapshot {'written' if committed is None else 'matches'}, "
          f"{len(forbid)} forbidden pattern(s) checked")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a cp1252 console must not turn a report into a crash (exit 1)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args_in = list(sys.argv[1:] if argv is None else argv)
    target: list[str] = []
    if "--" in args_in:
        at = args_in.index("--")
        args_in, target = args_in[:at], args_in[at + 1:]
    ap = argparse.ArgumentParser(prog=GATE, description=(__doc__ or "").split(NL)[0],
                                 epilog="the server command (or URL) goes after `--`")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", metavar="SNAPSHOT", type=pathlib.Path, help="fail on any difference from SNAPSHOT")
    mode.add_argument("--write", metavar="SNAPSHOT", type=pathlib.Path, help="(re)write SNAPSHOT from the served list")
    mode.add_argument("--selftest", action="store_true", help="prove every check fires and a clean server passes")
    ap.add_argument("--forbid-file", type=pathlib.Path, help="regexes (one per line, # comments) no tool name may match")
    ap.add_argument("--served", type=pathlib.Path, help="read the served list from this JSON instead of starting a server")
    ap.add_argument("--env", action="append", default=[], metavar="NAME[=VALUE]",
                    help="pass to the server (it does NOT inherit this environment); NAME alone inherits its value")
    ap.add_argument("--cwd", help="the server's working directory (stdio)")
    ap.add_argument("--timeout", type=float, default=120.0, metavar="S", help="seconds for the server to answer (default 120)")
    args = ap.parse_args(args_in)
    if args.selftest:
        if target or args.served or args.forbid_file or args.env:
            print(f"{GATE}: --selftest takes no other flag or server: it would exit 0 without checking it")
            return 2
        from ci_kit.mcp_contract_selftest import selftest

        return selftest()
    mode_name, snap = ("check", args.check) if args.check else ("write", args.write)
    return run(mode_name, snap, forbid_file=args.forbid_file, served=args.served, target=target,
               env=args.env, cwd=args.cwd, timeout_s=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
