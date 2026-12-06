"""branch_acks -- a pushed-never-PR'd branch a reviewer JUDGED superseded says so, pinned to its tip.

WHY. A reconciler's `orphan` finding (a pushed branch with no PR) has two exits: a PR, or
branch_landed's PRUNABLE measure (most of the branch's change already on main). Between them sit
branches whose work DID land, rebuilt by review past what a line measure can see (a WIP rework
shipped refined; a PR that deleted the service the branch only switched off; a design branch whose
lines review rewrote). Each can be proven superseded by hand -- and is then re-reported every hour
if the verdict lives in a notes file nothing reads.

THE SHAPE. An ack file (JSON, the caller's path) lists {repo, branch, tip, by, why, acked}. An
orphan whose repo + branch + tip match moves to the reconciler's quiet PRUNABLE list carrying
`superseded_by` and `why`. PINNED TO THE TIP: a commit pushed after the verdict is work no verdict
has seen, so the orphan fires again and says the ack is for an older tip. An ack whose branch is
no longer an orphan (deleted, PR'd, or aged past the window) is STALE: listed so the file shrinks.
An unreadable or invalid file is a FINDING and acks nothing: an ack file that failed open would
mute every orphan it ever named.

An ack is a claim someone can check, never a mute: `by` must name the landing PR(s) as
`<repo>#<n>` and `why` must say in words what superseded what.

Usage: python -m ci_kit.ghplane.branch_acks ACKS.json   print the acks and whether the file is valid
       python -m ci_kit.ghplane.branch_acks --selftest
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

_SHA = re.compile(r"^[0-9a-f]{40}$")
_PR = re.compile(r"[A-Za-z][\w.-]*#\d+")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
WHY_MIN = 20  # a reason shorter than this is a mute wearing a reason

Key = "tuple[str, str]"  # (owner/name, branch)


def invalid(row: object) -> str:
    """'' when the row is a checkable claim, else what is wrong with it."""
    if not isinstance(row, dict):
        return "not an object"
    repo, branch, tip = row.get("repo"), row.get("branch"), row.get("tip")
    if not (isinstance(repo, str) and repo.count("/") == 1 and all(repo.split("/"))):
        return f"repo {repo!r} is not owner/name"
    if not (isinstance(branch, str) and branch.strip()):
        return "branch missing"
    if not (isinstance(tip, str) and _SHA.match(tip)):
        return f"{branch}: tip {tip!r} is not a full 40-hex sha"
    if not (isinstance(row.get("by"), str) and _PR.search(row["by"])):
        return f"{branch}: `by` {row.get('by')!r} names no landing PR (<repo>#<n>)"
    if not (isinstance(row.get("why"), str) and len(row["why"].strip()) >= WHY_MIN):
        return f"{branch}: `why` is missing or under {WHY_MIN} chars"
    if not (isinstance(row.get("acked"), str) and _DATE.match(row["acked"])):
        return f"{branch}: `acked` {row.get('acked')!r} is not YYYY-MM-DD"
    return ""


def parse(text: str) -> tuple[dict | None, str]:
    """({(repo, branch): row}, "") or (None, why). ALL or nothing: one bad row voids the file, so
    a typo can never quietly ack a branch nobody judged."""
    try:
        rows = json.loads(text).get("acks")
    except (ValueError, AttributeError) as exc:
        return None, f"not a JSON object with `acks`: {type(exc).__name__}"
    if not isinstance(rows, list):
        return None, "`acks` is not a list"
    out: dict = {}
    for row in rows:
        bad = invalid(row)
        if bad:
            return None, bad
        key = (row["repo"], row["branch"])
        if key in out:
            return None, f"{row['branch']}: acked twice"
        out[key] = row
    return out, ""


def load(path: pathlib.Path) -> tuple[dict | None, str]:
    """A missing file is no acks (valid, empty); an unreadable one is (None, why)."""
    if not path.exists():
        return {}, ""
    try:
        return parse(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, f"unreadable: {exc}"[:160]


def match(acks: dict, repo: str, branch: str, tip: str | None) -> tuple[dict | None, str]:
    """(ack, "") when this exact tip was judged; (None, note) when an ack exists for another tip;
    (None, "") when nothing was acked."""
    ack = acks.get((repo, branch))
    if not ack:
        return None, ""
    if tip and ack["tip"] == tip:
        return ack, ""
    return None, (f"acked superseded at {ack['tip'][:8]} ({ack['by']}), but the tip is now "
                  f"{(tip or '?')[:8]}: commits since the verdict")


def stale(acks: dict, queried: list[str], orphans: set) -> list[dict]:
    """Acks in a QUERIED repo whose branch was not an orphan this run -- deleted, PR'd, or aged out.
    A repo that could not be read proves nothing about its branches, so its acks are never stale."""
    return [{"repo": r, "branch": b, "tip": a["tip"], "acked": a["acked"]}
            for (r, b), a in acks.items() if r in queried and (r, b) not in orphans]


def selftest() -> list[str]:
    fails: list[str] = []

    def check(name: str, cond: bool) -> None:
        if not cond:
            fails.append(name)

    sha, sha2 = "a" * 40, "b" * 40
    good = {"repo": "o/app", "branch": "wip", "tip": sha, "by": "app#2736 + app#2744",
            "why": "squash-landed from a fresh branch, refined in review", "acked": "2026-11-10"}
    acks, why = parse(json.dumps({"acks": [good]}))
    check(f"a good file parses {why}", acks == {("o/app", "wip"): good})
    for field, val, frag in (("tip", "abc123", "40-hex"), ("by", "landed somewhere", "landing PR"),
                             ("why", "dup", "under"), ("acked", "11/10", "YYYY"), ("repo", "app", "owner/name"),
                             ("branch", " ", "branch")):
        got, why = parse(json.dumps({"acks": [good, {**good, "branch": "x", field: val}]}))
        check(f"bad {field} voids the WHOLE file ({why})", got is None and frag in why)
    got, why = parse(json.dumps({"acks": [good, good]}))
    check(f"a branch acked twice voids the file {why}", got is None and "twice" in why)
    for bad in ("", "[]", "{\"acks\": {}}", "not json"):
        got, why = parse(bad)
        check(f"malformed {bad!r} -> None with a reason", got is None and why != "")
    got, why = load(pathlib.Path(__file__).with_name("no-such-branch-acks.json"))
    check("a missing file is no acks, not an error", got == {} and why == "")
    ack, note = match(acks, "o/app", "wip", sha)
    check("same tip -> acked", ack == good and note == "")
    ack, note = match(acks, "o/app", "wip", sha2)
    check(f"moved tip -> NOT acked, and it says so {note}", ack is None and "aaaaaaaa" in note and "bbbbbbbb" in note)
    ack, note = match(acks, "o/app", "wip", None)
    check("no tip -> not acked", ack is None and note)
    ack, note = match(acks, "o/app", "wip", sha[:8])
    check(f"a short-sha tip is not the judged tip -> NOT acked {note}", ack is None and note)
    check("unacked -> nothing", match(acks, "o/app", "other", sha) == (None, ""))
    check("no longer an orphan in a queried repo -> stale",
          [s["branch"] for s in stale(acks, ["o/app"], set())] == ["wip"])
    check("still an orphan -> not stale", stale(acks, ["o/app"], {("o/app", "wip")}) == [])
    check("an unqueried repo proves nothing -> not stale", stale(acks, [], set()) == [])
    return fails


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--selftest" in argv:
        fails = selftest()
        for f in fails:
            print(f"FAIL {f}")
        print(f"branch_acks selftest: {'FAIL' if fails else 'OK'} ({len(fails)} failed)")
        return 1 if fails else 0
    if len(argv) != 1:
        print("usage: python -m ci_kit.ghplane.branch_acks ACKS.json | --selftest", file=sys.stderr)
        return 2
    acks, why = load(pathlib.Path(argv[0]))
    if acks is None:
        print(f"{argv[0]} INVALID: {why}")
        return 2
    for (repo, branch), a in sorted(acks.items()):
        print(f"{repo} {branch} @{a['tip'][:8]} acked {a['acked']}: {a['by']} -- {a['why']}")
    print(f"{len(acks)} ack(s), valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
