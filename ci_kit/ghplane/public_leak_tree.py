"""public_leak_tree -- the TREE read at each public head: keys per (path, word) and per email ADDRESS.

WHY. A history read (public_leak) reads every public HISTORY, but its keys are per KIND
(`blob|word sha256:x`), and ci-kit keys an email by its DOMAIN (a finding never prints the address).
That left two named holes: an already-public word landing in ONE MORE FILE added no key, and a
SECOND ADDRESS at a domain already baselined added none either. This read closes both at the head:

  `tree:path sha256:<p>|<finding>`        one key per (tracked path, finding) -- a known word in a new
                                          file is a new key. The path is a digest too: a path can
                                          itself carry the word, and a key never spells one.
  `tree|email address sha256:<a>`         one key per ADDRESS: each email finding's own line is re-read
                                          and every address on it at the refused domain is keyed by
                                          its own digest -- a new mailbox at a known domain pages.

HOW. A detached `git worktree` of the mirror at the head, ci-kit's own tree gate over it
(`python -m ci_kit.consumer_words --root WT --deny DENY --path .`: the same matcher, grants and
binary rules the repos' own CI runs), its CONSUMER lines parsed. A read counts only when the LAST line
is the gate's verdict and the CONSUMER lines are exactly the N it names; a crash, exit 2 (did not
finish looking), a failed checkout, an email line that no longer holds its address: UNREAD, never
clean. The worktree is removed on every path out.

GENERATED LOCKFILES are not keyed here: a short word sits inside random integrity hashes, and every
lock refresh moves it -- per-path keys there would page on dependency bumps. The names they pin come
from the manifests (keyed), and the history read still keys every blob by kind.

STILL NOT CAUGHT (named): a word or address committed AND removed between two runs never sits at a
head -- the history read keys its kind, not its value.
"""
from __future__ import annotations

import pathlib
import re
import shutil
import sys
from typing import Callable

_VERDICT = re.compile(r"^consumer-words: (?:OK -- |(\d+) finding\(s\)\.)")
_FINDING = re.compile(r"^CONSUMER (.+):(\d+|name|link): (.+)$")
LOCKFILES = frozenset({"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock",
                       "poetry.lock", "Cargo.lock", "Gemfile.lock", "composer.lock", "packages.lock.json"})
_EMAIL_KEY = re.compile(r"^email address \(domain sha256:([0-9a-f]{12})\)$")

# (cmd, cwd, timeout_s) -> (rc, stdout, stderr); a timeout is rc None
Cmd = Callable[[list, "pathlib.Path | None", float], "tuple[int | None, str, str]"]


def findings(rc: int | None, out: str) -> list[tuple[str, str, str]] | None:
    """[(path, where, key)] when `out` is the gate's whole verdict; None otherwise."""
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    m = _VERDICT.match(lines[-1]) if lines else None
    if not m:
        return None
    got = [ln for ln in lines if ln.startswith("CONSUMER ")]
    if rc == 0 and m.group(1) is None and not got:
        return []
    if rc != 1 or m.group(1) is None or int(m.group(1)) != len(got):
        return None
    parsed = [_FINDING.match(ln) for ln in got]
    if not all(parsed):
        return None
    return [(p.group(1), p.group(2), p.group(3)) for p in parsed if p]


def keys(found: list[tuple[str, str, str]], wt: pathlib.Path) -> tuple[dict[str, int] | None, str]:
    """{key: hits} from the parsed findings; emails re-read per address from the checkout."""
    try:
        from ci_kit.consumer_words import _EMAIL, sha
    except ImportError as e:
        return None, f"ci_kit.consumer_words is not importable: {e}"
    out: dict[str, int] = {}
    for path, where, key in found:
        if path.rsplit("/", 1)[-1] in LOCKFILES:
            continue
        k = f"tree:path sha256:{sha(path)[:12]}|{key}"
        out[k] = out.get(k, 0) + 1
        em = _EMAIL_KEY.match(key)
        if not em:
            continue
        if where.isdigit():
            try:
                lines = (wt / path).read_text(encoding="utf-8", errors="replace").split("\n")
                text = lines[int(where) - 1]
            except (OSError, IndexError):
                return None, f"an email finding's line could not be re-read ({where})"
        else:
            text = path
        addrs = {a.group(0).lower() for a in _EMAIL.finditer(text) if sha(a.group(1).lower())[:12] == em.group(1)}
        if not addrs:
            return None, "an email finding's line holds no address at its domain (re-read disagrees with the gate)"
        for a in addrs:
            ka = f"tree|email address sha256:{sha(a)[:12]}"
            out[ka] = out.get(ka, 0) + 1
    return out, ""


def _drop(cmd: Cmd, mirror: pathlib.Path, wt: pathlib.Path) -> None:
    cmd(["git", "-C", str(mirror), "worktree", "remove", "--force", str(wt)], None, 60)
    shutil.rmtree(wt, ignore_errors=True)
    cmd(["git", "-C", str(mirror), "worktree", "prune"], None, 60)


def read(cmd: Cmd, mirror: pathlib.Path, head: str, deny: pathlib.Path,
         left: Callable[[float], float]) -> tuple[dict[str, int] | None, str]:
    """-> ({key: hits}, "") or (None, why unread). `left(want)` = a subprocess timeout under the deadline."""
    wt = mirror.with_name(mirror.name.removesuffix(".git") + ".tree")
    _drop(cmd, mirror, wt)  # a killed run's leftover
    if left(120) < 5:
        return None, "out of time for the tree read (read next run)"
    rc, _o, err = cmd(["git", "-C", str(mirror), "worktree", "add", "--detach", "--force", str(wt), head],
                      None, left(120))
    try:
        if rc != 0:
            return None, "tree checkout " + ("timed out" if rc is None else "failed: " + (err or "").strip()[:120])
        budget = left(300)
        if budget < 5:
            return None, "out of time for the tree read (read next run)"
        rc, out, err = cmd([sys.executable, "-m", "ci_kit.consumer_words", "--root", str(wt), "--deny", str(deny),
                            "--path", "."], None, budget)
        found = findings(rc, out)
        if found is None:
            return None, ("tree gate timed out" if rc is None
                          else f"tree gate exit {rc}, no whole verdict: {(err or out).strip()[-160:]}")
        return keys(found, wt)
    finally:
        _drop(cmd, mirror, wt)


def selftest() -> list[str]:
    import tempfile
    f: list[str] = []
    G = "consumer-words"
    two = ("CONSUMER a.md:3: word sha256:aaaaaaaaaaaa\nCONSUMER b/c.py:name: word sha256:aaaaaaaaaaaa\n"
           f"{G}: 2 finding(s). A package names no consumer: use a generic word ...\n")
    if findings(1, two) != [("a.md", "3", "word sha256:aaaaaaaaaaaa"), ("b/c.py", "name", "word sha256:aaaaaaaaaaaa")]:
        f.append(f"the gate's CONSUMER lines were misread: {findings(1, two)}")
    if findings(0, f"{G}: OK -- 4 tracked text file(s) clean (0 binary)\n") != []:
        f.append("a clean tree verdict was not a read")
    for rc, bad, why in [(1, two.replace("2 finding", "3 finding"), "a count that disagrees"),
                         (2, "CONSUMER a.md:1: x\n", "exit 2 (did not finish looking)"),
                         (1, "Traceback ...\n", "a crash"), (0, two, "rc 0 with findings"),
                         (1, two + "trailing noise\n", "a verdict that is not the last line"),
                         (1, f"CONSUMER garbage\n{G}: 1 finding(s). x\n", "an unparseable finding")]:
        if findings(rc, bad) is not None:
            f.append(f"{why} read as a tree read")
    try:
        from ci_kit.consumer_words import sha
    except ImportError:
        return f + ["ci_kit is not importable: the tree read cannot run"]
    dom = sha("mail.example.com")[:12]
    with tempfile.TemporaryDirectory() as d:
        wt = pathlib.Path(d)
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
        r = read(world(1, two), m, "h", wt / "deny.json", lambda w: w)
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
    return f
