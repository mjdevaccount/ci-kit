"""branch_landed's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`branch_landed.selftest()` calls `run()`.
"""
from __future__ import annotations

import base64
import json
from collections.abc import Callable

from ci_kit.ghplane.branch_landed import _RAW, DNM, RAW_MAX_BYTES, assess, git_oid, share, verdict

# fixtures shared by every concern below
base = "def a():\n    return 1\n\ndef b():\n    return 2\n"
work = base + "\ndef c():\n    return compute_three()\n\ndef d():\n    return compute_four()\n"
edit = work.replace("return compute_three()", "return compute_3()")
blob = lambda text, oid="x", **k: {"oid": oid, "text": text, "isBinary": False, "isTruncated": False, **k}  # noqa: E731

def fake(commits, per_commit, raw=None):
    """commits: compare list; per_commit: sha -> (files, {alias: blob}); raw: oid -> REST text"""
    calls: list = []
    _RAW.clear()

    def gh(argv):
        calls.append(argv)
        path = argv[1]
        if "/git/blobs/" in path:
            oid = path.rsplit("/", 1)[1]
            if not (raw and oid in raw):
                return 1, "", "404 Not Found"
            body = base64.b64encode(raw[oid].encode()).decode()
            return 0, json.dumps({"sha": oid, "encoding": "base64", "content": body}), ""
        if "/compare/" in path:
            return 0, json.dumps({"ahead_by": len(commits), "commits": commits}), ""
        sha = path.rsplit("/", 1)[1]
        files, _ = per_commit[sha]
        return 0, json.dumps({"parents": [{"sha": f"{sha}~"}], "files": files}), ""

    def gql(q, **v):
        calls.append(q)
        sha = next(s for s in per_commit if f'"{s}:' in q)
        return {"repository": per_commit[sha][1]}, ""
    return gh, gql, calls


def cm(sha, msg="wip", parents=1):
    return {"sha": sha, "parents": [{"sha": "p"}] * parents, "commit": {"message": msg}}


work6 = work + "\ndef e():\n    return compute_five()\n"          # 6 change lines
other6 = base + "".join(f"\ndef z{i}():\n    return unrelated_{i}()\n" for i in range(3))
landed1 = ([{"filename": "f.py"}], {"b0": blob(base), "t0": blob(work6), "m0": blob(work6), "p0": blob(work6)})
live2 = ([{"filename": "g.py"}], {"b0": blob(base), "t0": blob(other6), "m0": blob(base), "p0": blob(base)})
trunc = lambda oid: blob(None, oid, isTruncated=True)  # noqa: E731

def tb(text):  # a truncated blob whose oid is the text's real git id
    return blob(None, git_oid(text.encode()), isTruncated=True, byteSize=len(text.encode()))

def served(*texts, short=None):  # REST git/blobs, keyed by real oid; `short` replies cut off
    out = {git_oid(t.encode()): t for t in texts}
    if short:
        out[git_oid(short.encode())] = short[:20]
    return out

fetches = lambda calls: [c[1] for c in calls if isinstance(c, list) and "/git/blobs/" in c[1]]  # noqa: E731
main_more = work6 + "\ndef extra():\n    return other_thing()\n"  # main made the change, and more

def api_(main=main_more, tip=work6):  # fresh each case: a fetch fills the reply's dicts in place
    return ([{"filename": "docs/openapi.json"}], {"b0": tb(base), "t0": tb(tip), "m0": tb(main), "p0": tb(main)})


def _share_and_verdict(check: Callable[[str, bool], None]) -> None:
    """share(), verdict() and the DO NOT MERGE matcher."""
    check("squash-landed copy is landed", share([(base, work, work)]) == (4, 4))
    refined = work.replace("compute_four()", "compute_four(strict=True)")
    check("review-refined copy mostly landed", share([(base, work, refined)]) == (3, 4))
    check("main untouched -> 0 landed", share([(base, work, base)])[0] == 0)
    other = base + "\ndef z():\n    return unrelated_work()\n"
    check("main changed OTHER lines -> 0 landed", share([(base, work, other)])[0] == 0)
    moved = "def b():\n    return 2\n\ndef a():\n    return 1\n"
    check("pure move -> no change counted", share([(base, moved, base)]) == (0, 0))
    check("shared removal is landed", share([(work, base, base)]) == (4, 4))
    check("removal main did NOT make is unlanded", share([(work, base, work)]) == (0, 4))
    check("braces/blank ignored", share([("", "}\n\n)\nfi\n", "}\n\n)\nfi\n")]) == (0, 0))
    check("path gone on main lands nothing", share([(work, edit, None)], (True,)) == (0, 2))
    # verdict: overall share AND a cap on what the below-threshold commits leave behind
    check("thin branch never prunable", not verdict([(3, 3)]))
    check("threshold", verdict([(6, 10)]) and not verdict([(5, 10)]))
    check("stacked part2 (part1 landed, part2 12 new lines) BLOCKS", not verdict([(20, 20), (0, 12)]))
    check("a 6-line renumber commit at 3/6 does not block", verdict([(881, 1000), (3, 6)]))
    check("several small strays add up and block", not verdict([(500, 500), (0, 3), (0, 3)]))
    check("DNM upper only", bool(DNM.match("DO NOT MERGE: proof")) and bool(DNM.match("[DO NOT MERGE] x"))
          and not DNM.match("do not merge until CI is green") and not DNM.match("docs: DO NOT MERGE drafts"))


def _assess_core(check: Callable[[str, bool], None]) -> None:
    """assess() over landed, live, contained, renamed, dropped, deleted and unreadable branches."""
    gh, gql, calls = fake([cm("c1"), cm("mrg", parents=2), cm("dnm", "DO NOT MERGE: proof")], {"c1": landed1})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"landed branch prunable; merge + DNM skipped {row} {why}",
          row and row["prunable"] and row["commits"] == 1 and "1 merge" in row["note"] and "1 DO NOT MERGE" in row["note"])
    gh, gql, _ = fake([cm("c1"), cm("c2")], {"c1": landed1, "c2": live2})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"landed commit + live commit on top -> NOT prunable {row}", row and not row["prunable"])
    # a tip that is an ancestor of main (0 ahead): contained, never prunable, never "unmeasured"
    gh, gql, _ = fake([], {})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"0 ahead -> contained, not prunable {row} {why!r}",
          row and row.get("contained") and not row["prunable"] and why == "")
    gh, gql, _ = fake([cm("mrg", parents=2)], {})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"only a merge ahead is NOT contained (it may carry work) {row} {why!r}",
          row is None and "no commits to score" in why)
    # rename on the branch, main never touched the file: main is read at the OLD path
    ren = ([{"filename": "new.py", "previous_filename": "old.py", "status": "renamed"}],
           {"b0": blob(work), "t0": blob(edit), "m0": None, "p0": blob(work)})
    gh, gql, calls = fake([cm("r1")], {"r1": ren})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"rename main never made -> unlanded {row}", row and not row["prunable"] and row["landed"] == 0.0)
    check("rename reads main at the old path too", '"main:old.py"' in calls[-1] and '"r1~:old.py"' in calls[-1])
    # main dropped/moved the file, branch edited it: nothing landed
    drop = ([{"filename": "f.py"}], {"b0": blob(work), "t0": blob(edit), "m0": None, "p0": None})
    gh, gql, _ = fake([cm("d1")], {"d1": drop})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"file gone on main -> unlanded {row}", row and not row["prunable"])
    # branch deleted a file main also deleted: landed
    both = ([{"filename": "f.py", "status": "removed"}], {"b0": blob(work6), "t0": None, "m0": None, "p0": None})
    gh, gql, _ = fake([cm("x1")], {"x1": both})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"shared deletion -> landed {row}", row and row["prunable"])
    # a gitlink (submodule) or binary: non-Blob -> unknown, never "identical"
    sub = ([{"filename": "vendor/lib"}], {"b0": {}, "t0": {}, "m0": {}, "p0": {}})
    gh, gql, _ = fake([cm("s1")], {"s1": sub})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"submodule bump -> unknown {why}", row is None and "readable" in why)
    mixed = ([{"filename": "f.py"}, {"filename": "x.png"}],
             {"b0": blob(base), "t0": blob(work6), "m0": blob(work6), "p0": blob(work6),
              "b1": blob(None, "y0", isBinary=True), "t1": blob(None, "y1", isBinary=True), "m1": blob(None, "y2", isBinary=True)})
    gh, gql, _ = fake([cm("m1")], {"m1": mixed})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"one landed file + one binary -> unknown, not prunable {why}", row is None)


def _assess_files(check: Callable[[str, bool], None]) -> None:
    """assess() over lock files, binaries and truncated files."""
    # a lock file is not scored (uv.lock comes back truncated); a byte-equal binary is landed;
    # a truncated file that DIFFERS from main is unknown
    trunc = lambda oid: blob(None, oid, isTruncated=True)  # noqa: E731
    lock = ([{"filename": "f.py"}, {"filename": "svc/uv.lock"}],
            {"b0": blob(base), "t0": blob(work6), "m0": blob(work6), "p0": blob(work6),
             "b1": trunc("l0"), "t1": trunc("l1"), "m1": trunc("l2"), "p1": trunc("l2")})
    gh, gql, _ = fake([cm("k1")], {"k1": lock})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"lock file skipped, rest scored {row} {why}", row and row["prunable"] and row["lines"] == 6)
    same = ([{"filename": "f.py"}, {"filename": "logo.png"}],
            {"b0": blob(base), "t0": blob(work6), "m0": blob(work6), "p0": blob(work6),
             "b1": blob(None, "i0", isBinary=True), "t1": blob(None, "i1", isBinary=True),
             "m1": blob(None, "i1", isBinary=True)})
    gh, gql, _ = fake([cm("e1")], {"e1": same})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"binary main holds byte-for-byte -> landed {row} {why}", row and row["prunable"])
    differ = ([{"filename": "f.py"}, {"filename": "docs/openapi.json"}],
              {"b0": blob(base), "t0": blob(work6), "m0": blob(work6), "p0": blob(work6),
               "b1": trunc("o0"), "t1": trunc("o1"), "m1": trunc("o2")})
    gh, gql, _ = fake([cm("o1")], {"o1": differ})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"truncated file whose REST fetch fails -> unknown {why}", row is None and "openapi" in why)


def _assess_fetch(check: Callable[[str, bool], None]) -> None:
    """assess() reading a truncated text blob whole by oid."""
    # 2026-11-10: a truncated TEXT blob is read whole by oid (REST git/blobs), PROVEN by its git hash
    check("git_oid is git's blob id", git_oid(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a")

    gh, gql, calls = fake([cm("w1")], {"w1": api_()}, raw=served(base, work6, main_more))
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"truncated text blob fetched whole -> scored, landed {row} {why}", row and row["prunable"] and row["lines"] == 6)
    check(f"m and p share an oid: fetched once {fetches(calls)}", len(fetches(calls)) == 3)
    gh, gql, _ = fake([cm("w2")], {"w2": api_(main=base)}, raw=served(base, work6))
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"truncated, fetched, main lacks it -> live, not prunable {row} {why}", row and not row["prunable"])
    gh, gql, _ = fake([cm("w3")], {"w3": api_()}, raw=served(base, main_more, short=work6))
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"a reply that does not hash to the oid (cut short) -> unknown {why}", row is None and "openapi" in why)
    crlf = work6.replace("\n", "\r\n")
    crlf_more = main_more.replace("\n", "\r\n")
    gh, gql, _ = fake([cm("w4")], {"w4": api_(main=crlf_more, tip=crlf)}, raw=served(base, crlf, crlf_more))
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"a CRLF blob is hashed on its own bytes and scored {row} {why}", row and row["prunable"])
    huge = ([{"filename": "docs/openapi.json"}],
            {"b0": blob(None, "h0", isTruncated=True, byteSize=RAW_MAX_BYTES + 1), "t0": tb(work6), "m0": tb(work6)})
    gh, gql, calls = fake([cm("w5")], {"w5": huge}, raw=served(base, work6))
    assess("o", "n", "main", "tip", gh, gql)
    check(f"byte-equal truncated tip/main is landed without a fetch {fetches(calls)}", not fetches(calls))
    huge2 = ([{"filename": "docs/openapi.json"}],
             {"b0": blob(None, "h0", isTruncated=True, byteSize=RAW_MAX_BYTES + 1), "t0": tb(work6),
              "m0": tb(main_more)})
    gh, gql, calls = fake([cm("w6")], {"w6": huge2}, raw={**served(work6, main_more), "h0": base})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"over RAW_MAX_BYTES -> not fetched, unknown {why}", row is None
          and not any(f.endswith("/h0") for f in fetches(calls)))
    binr = ([{"filename": "x.bin"}], {"b0": blob(None, "z0", isBinary=True, isTruncated=True),
                                       "t0": blob(None, "z1", isBinary=True, isTruncated=True),
                                       "m0": blob(None, "z2", isBinary=True, isTruncated=True)})
    gh, gql, calls = fake([cm("w7")], {"w7": binr}, raw={"z0": "a", "z1": "b", "z2": "c"})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"a binary is never fetched as text -> unknown {why}", row is None
          and not any("/git/blobs/" in c[1] for c in calls if isinstance(c, list)))


def _assess_tail(check: Callable[[str, bool], None]) -> None:
    """assess() over lock-only commits, directories, renames at the old path, and caps."""
    only_lock = ([{"filename": "uv.lock"}], {"b0": trunc("a"), "t0": trunc("b"), "m0": trunc("c"), "p0": trunc("c")})
    gh, gql, _ = fake([cm("u1")], {"u1": only_lock})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"a lock-file-only branch is never prunable (nothing scored) {row}", row and not row["prunable"])
    # main turned the path into a DIRECTORY ({} from `... on Blob`): unknown, never "removals landed"
    dir_ = ([{"filename": "cfg"}], {"b0": blob(work6), "t0": blob(edit), "m0": {}, "p0": {}})
    gh, gql, _ = fake([cm("dd")], {"dd": dir_})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"directory on main -> unknown {row} {why}", row is None and "cfg" in why)
    # a rename whose edit main made at the OLD path is landed (proves the old-path lookup is USED)
    ren_landed = ([{"filename": "new.py", "previous_filename": "old.py", "status": "renamed"}],
                  {"b0": blob(base), "t0": blob(work6), "m0": None, "p0": blob(work6)})
    gh, gql, _ = fake([cm("r2")], {"r2": ren_landed})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"rename main made at the old path -> landed {row}", row and row["prunable"])
    # DO NOT MERGE is skipped only at the HEAD; buried under later work it is scored
    gh, gql, _ = fake([cm("c1"), cm("c2", "DO NOT MERGE: wip part 2"), cm("c3")],
                      {"c1": landed1, "c2": live2, "c3": landed1})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"a non-head DO NOT MERGE commit is scored, and blocks {row}", row and not row["prunable"] and "note" not in row)
    # a lock-only commit main never took (a CVE pin) blocks; one main holds byte-for-byte does not
    bump = ([{"filename": "uv.lock"}], {"b0": trunc("a"), "t0": trunc("b"), "m0": trunc("c"), "p0": trunc("c")})
    held = ([{"filename": "uv.lock"}], {"b0": trunc("a"), "t0": trunc("b"), "m0": trunc("b"), "p0": trunc("b")})
    gh, gql, _ = fake([cm("c1"), cm("lk")], {"c1": landed1, "lk": bump})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"lock-only bump main lacks -> blocks {row}", row and not row["prunable"])
    gh, gql, _ = fake([cm("c1"), cm("lk")], {"c1": landed1, "lk": held})
    row, _ = assess("o", "n", "main", "tip", gh, gql)
    check(f"lock-only bump main holds -> fine {row}", row and row["prunable"])
    # caps and failures -> unknown
    gh, gql, _ = fake([cm(f"c{i}") for i in range(250)], {})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"250-commit compare -> unknown {why}", row is None and "truncated" in why)
    big = ([{"filename": f"f{i}"} for i in range(300)], {})
    gh, gql, _ = fake([cm("b1")], {"b1": big})
    row, why = assess("o", "n", "main", "tip", gh, gql)
    check(f"300-file commit -> unknown {why}", row is None and "truncated" in why)
    row, why = assess("o", "n", "main", "tip", lambda a: (1, "", "404 Not Found"), gql)
    check(f"compare failure -> unknown, gh's words kept {why}", row is None and "404" in why)
    gh, _, _ = fake([cm("c1")], {"c1": landed1})
    row, why = assess("o", "n", "main", "tip", gh, lambda q, **v: (None, "rate limited"))
    check(f"blob failure -> unknown {why}", row is None and "rate limited" in why)



def run() -> list[str]:
    fails: list[str] = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    _share_and_verdict(check)
    _assess_core(check)
    _assess_files(check)
    _assess_fetch(check)
    _assess_tail(check)
    return fails
