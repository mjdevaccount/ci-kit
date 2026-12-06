"""public_leak_tree's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`public_leak_tree.selftest()` calls `run()`.
"""
from __future__ import annotations

import pathlib
import tempfile

from ci_kit.ghplane.public_leak_tree import findings, keys, read

G = "consumer-words"
TWO = ("CONSUMER a.md:3: word sha256:aaaaaaaaaaaa\nCONSUMER b/c.py:name: word sha256:aaaaaaaaaaaa\n"
       f"{G}: 2 finding(s). A package names no consumer: use a generic word ...\n")


def _parse(f: list[str]) -> None:
    if findings(1, TWO) != [("a.md", "3", "word sha256:aaaaaaaaaaaa"), ("b/c.py", "name", "word sha256:aaaaaaaaaaaa")]:
        f.append(f"the gate's CONSUMER lines were misread: {findings(1, TWO)}")
    if findings(0, f"{G}: OK -- 4 tracked text file(s) clean (0 binary)\n") != []:
        f.append("a clean tree verdict was not a read")
    for rc, bad, why in [(1, TWO.replace("2 finding", "3 finding"), "a count that disagrees"),
                         (2, "CONSUMER a.md:1: x\n", "exit 2 (did not finish looking)"),
                         (1, "Traceback ...\n", "a crash"), (0, TWO, "rc 0 with findings"),
                         (1, TWO + "trailing noise\n", "a verdict that is not the last line"),
                         (1, f"CONSUMER garbage\n{G}: 1 finding(s). x\n", "an unparseable finding")]:
        if findings(rc, bad) is not None:
            f.append(f"{why} read as a tree read")


def _keys(f: list[str], wt: pathlib.Path, sha) -> None:
    dom = sha("mail.example.com")[:12]
    (wt / "a.md").write_text("x\nwrite to one@mail.example.com or two@mail.example.com\n", encoding="utf-8")
    (wt / "b.md").write_text("one@mail.example.com\n", encoding="utf-8")
    ek = f"email address (domain sha256:{dom})"
    got, _w = keys([("a.md", "2", ek), ("b.md", "1", ek)], wt)
    one, two_ = (f"tree|email address sha256:{sha(a)[:12]}" for a in ("one@mail.example.com", "two@mail.example.com"))
    if not got or got.get(one) != 2 or got.get(two_) != 1:
        f.append(f"a second address at a known domain was not its own key: {got}")
    pa, pb = (f"tree:path sha256:{sha(p)[:12]}|{ek}" for p in ("a.md", "b.md"))
    if not got or pa not in got or pb not in got:
        f.append("a known finding in one more file was not its own key")
    if any("mail.example" in k or "a.md" in k for k in got or {}):
        f.append("a tree key spells an address or a path")
    lk = keys([("npm/package-lock.json", "9", "word sha256:aaaaaaaaaaaa"),
               ("npm/package.json", "2", "word sha256:aaaaaaaaaaaa")], wt)[0]
    if lk != {f"tree:path sha256:{sha('npm/package.json')[:12]}|word sha256:aaaaaaaaaaaa": 1}:
        f.append(f"a lockfile hash was keyed, or its manifest was not: {lk}")
    if keys([("a.md", "1", ek)], wt)[0] is not None:
        f.append("an email finding whose line holds no address read as a read")
    if keys([("gone.md", "1", ek)], wt)[0] is not None:
        f.append("an email finding whose file is gone read as a read")


def _read(f: list[str], wt: pathlib.Path, sha) -> None:
    calls: list[list] = []

    def world(gate_rc: int | None, gate_out: str, add_rc: int | None = 0):
        def cmd(argv, cwd, timeout):
            calls.append(argv)
            if argv[3:5] == ["worktree", "add"]:
                if add_rc == 0:
                    pathlib.Path(argv[-2]).mkdir(parents=True, exist_ok=True)
                return add_rc, "", "nope"
            if "worktree" in argv:
                return 0, "", ""
            return gate_rc, gate_out, "e"
        return cmd
    m = wt / "lib.git"
    m.mkdir()
    r = read(world(1, TWO), m, "h", wt / "deny.json", lambda w: w)
    if r[0] != {f"tree:path sha256:{sha('a.md')[:12]}|word sha256:aaaaaaaaaaaa": 1,
                f"tree:path sha256:{sha('b/c.py')[:12]}|word sha256:aaaaaaaaaaaa": 1}:
        f.append(f"read() did not key the gate's findings: {r}")
    if (wt / "lib.tree").exists() or not any(c[3:5] == ["worktree", "remove"] for c in calls[-3:]):
        f.append("the tree checkout was not removed after the read")
    for cmd_, why in [(world(2, "CONSUMER a.md:1: x\n"), "a gate exit 2"),
                      (world(None, ""), "a gate timeout"),
                      (world(0, "", add_rc=128), "a failed checkout")]:
        if read(cmd_, m, "h", wt / "deny.json", lambda w: w)[0] is not None or (wt / "lib.tree").exists():
            f.append(f"{why} read as a tree read or left the checkout behind")
    if read(world(0, f"{G}: OK -- 1\n"), m, "h", wt / "deny.json", lambda w: 1)[0] is not None:
        f.append("a read with no time left ran anyway")


def run() -> list[str]:
    f: list[str] = []
    _parse(f)
    try:
        from ci_kit.consumer_words import sha
    except ImportError:
        return f + ["ci_kit is not importable: the tree read cannot run"]
    with tempfile.TemporaryDirectory() as d:
        wt = pathlib.Path(d)
        _keys(f, wt, sha)
        _read(f, wt, sha)
    return f
