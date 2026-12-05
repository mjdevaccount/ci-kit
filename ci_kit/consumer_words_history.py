#!/usr/bin/env python3
"""consumer_words_history -- the consumer-word rule over a repository's whole HISTORY, before it goes public.

WHY. `ci-consumer-words` rules the tracked TREE: what a reader sees today. Making a repository public
publishes every commit too, so a word deleted three years ago, a commit message naming a private host,
or an author address on every commit is published with it. That is a different question with a
different input (every reachable blob, every message, every identity), so it is its own entry point,
not a flag on the tree gate -- but it is the SAME rule: the deny file, the word matcher, the address
rule and the grants are imported from `consumer_words`, never copied.

WHAT IS READ, all on the ancestry of `--rev` (default HEAD; never `--all`, which would pull in other
branches' work that does not ship with the default branch):
- every distinct blob, judged line by line, under the FIRST path git lists it at; a blob holding a NUL
  byte in its first 8 KiB is binary and counted unread; other bytes are read as UTF-8 with
  replacement, because history cannot be re-saved and a word in ASCII still matches;
- every path any commit on that ancestry added or touched (a NAME can spell a word; a blob alone
  carries only one of its names);
- every commit message;
- every author and committer: the name by the word rule, the email by the address rule.

A no-reply address (local part `noreply`/`no-reply`, or a `users.noreply.github.com` identity) is not a
mailbox and is not refused, as an identity or in text (a `Co-Authored-By:` trailer).

Findings are grouped by (what, digest): one line with a count and up to three example locations,
so a history with a thousand hits stays readable. Nothing printed spells a denied word except a
path, which is the name a finding is about (as in the tree gate).

Exit 0 clean, 1 findings, 2 could not look: not a git repository, an unknown `--rev`, a SHALLOW clone
(its ancestry is cut, so a clean result would be a lie), a broken deny file, or git failing. With
`CI_KIT_CONSUMER_WORDS_HISTORY_RECEIPT` set a finished scan writes `commits=N blobs=N findings=N`.

  ci-consumer-words-history --deny FILE [--rev REV] [--since REV] [--root DIR]

`--since OLD` reads only the commits, blobs and paths OLD cannot reach: a scheduled re-scan of a public
repository pays for its new commits only. OLD must be an ancestor of `--rev`; a rewritten history
(OLD not an ancestor) is exit 2, so the caller scans it whole instead of trusting a gap.
  ci-consumer-words-history --selftest
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence

from ci_kit import consumer_words as cw

GATE = "consumer-words-history"
RECEIPT_ENV = "CI_KIT_CONSUMER_WORDS_HISTORY_RECEIPT"
_SEP = "\x1f"
_END = "\x1e"
_EXAMPLES = 3


class Blind(Exception):
    """The scan could not look; the message says why."""


def _git(root: pathlib.Path, *args: str, data: bytes | None = None) -> bytes:
    try:
        cp = subprocess.run(["git", "-C", str(root), *args], input=data, capture_output=True, check=False)
    except OSError as exc:
        raise Blind(f"git could not run: {exc}") from None
    if cp.returncode:
        raise Blind(f"git {args[0]} failed: {cp.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return cp.stdout


_NOREPLY = re.compile(r"(?i)[A-Za-z0-9._%+-]+@users\.noreply\.github\.com|\bno-?reply@[A-Za-z0-9.-]+")


def _noreply(addr: str) -> bool:
    return bool(_NOREPLY.fullmatch(addr.strip()))


class Tally:
    def __init__(self) -> None:
        self.hits: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
        self.commits = self.blobs = self.binary = 0

    def judge(self, what: str, where: str, text: str, deny: cw.Deny, path: str = "") -> None:
        for d in cw.word_hits(text, deny):
            if path and any(cw._granted(path, (p,)) for p in deny.grants.get(d, ())):
                continue
            self.hits[(what, f"word sha256:{d[:12]}")].append(where)
        for kind in cw.address_hits(_NOREPLY.sub(" ", text)):  # a no-reply address is not a mailbox
            self.hits[(what, kind)].append(where)

    def lines(self) -> list[str]:
        out = []
        for (what, kind), wh in sorted(self.hits.items()):
            ex = ", ".join(wh[:_EXAMPLES]) + (f", +{len(wh) - _EXAMPLES} more" if len(wh) > _EXAMPLES else "")
            out.append(f"HISTORY {what}: {kind} x{len(wh)} ({ex})")
        return out


def _commits(root: pathlib.Path, rng: list[str]) -> Iterator[tuple[str, str, str, str, str, str]]:
    fmt = _SEP.join(("%H", "%an", "%ae", "%cn", "%ce", "%B")) + _END
    raw = _git(root, "log", f"--format={fmt}", *rng).decode("utf-8", "replace")
    for rec in raw.split(_END):
        rec = rec.lstrip("\n")
        if rec:
            h, an, ae, cn, ce, body = rec.split(_SEP, 5)
            yield h, an, ae, cn, ce, body


def _blobs(root: pathlib.Path, rng: list[str]) -> dict[str, str]:
    """blob sha -> the first path git lists it at, over every tree in the range (a `^since` excludes
    every object already reachable from it)."""
    objs = _git(root, "rev-list", "--objects", *rng).decode("utf-8", "replace").splitlines()
    shas = [line.split(" ", 1) for line in objs if " " in line]
    if not shas:
        return {}
    kinds = _git(root, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                 data="\n".join(s for s, _ in shas).encode()).decode().split("\n")
    is_blob = {k.split(" ")[0] for k in kinds if k.endswith(" blob")}
    out: dict[str, str] = {}
    for s, p in shas:
        if s in is_blob and s not in out:
            out[s] = p
    return out


def _range(root: pathlib.Path, rev: str, since: str | None) -> list[str]:
    _git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    if since is None:
        return [rev]
    _git(root, "rev-parse", "--verify", "--quiet", f"{since}^{{commit}}")
    try:
        _git(root, "merge-base", "--is-ancestor", since, rev)
    except Blind:
        raise Blind(f"--since {since} is not an ancestor of {rev} (history rewritten?): scan it whole") from None
    return [rev, f"^{since}"]


def scan(root: pathlib.Path, deny: cw.Deny, rev: str, since: str | None = None) -> Tally:
    if _git(root, "rev-parse", "--is-shallow-repository").strip() == b"true":
        raise Blind("shallow clone: its ancestry is cut, so a clean result would be a lie (fetch-depth: 0)")
    rng = _range(root, rev, since)
    t = Tally()
    for h, an, ae, cn, ce, body in _commits(root, rng):
        t.commits += 1
        for role, name, mail in (("author", an, ae), ("committer", cn, ce)):
            t.judge(f"{role} name", h[:10], name, deny)
            if not _noreply(mail):
                t.judge(f"{role} email", h[:10], mail, deny)
        for ln, line in enumerate(body.split("\n"), start=1):
            t.judge("commit message", f"{h[:10]}:{ln}", line, deny)
    if not t.commits and since is None:
        raise Blind(f"{rev} has no commits to read")
    blobs = _blobs(root, rng)
    named = _git(root, "log", "--format=", "--name-only", "--no-renames", "--diff-merges=first-parent", *rng)
    for path in sorted({*blobs.values(), *named.decode("utf-8", "replace").splitlines()} - {""}):
        t.judge("path", path, path, deny, path)
    if blobs:
        shas = list(blobs)
        raw = _git(root, "cat-file", "--batch", data="\n".join(shas).encode())
        stream = io.BytesIO(raw)
        for s in shas:
            header = stream.readline().split()
            body = stream.read(int(header[2]))
            stream.read(1)
            if b"\x00" in body[:8192]:
                t.binary += 1
                continue
            t.blobs += 1
            for ln, line in enumerate(body.decode("utf-8", "replace").split("\n"), start=1):
                t.judge("blob", f"{blobs[s]}@{s[:8]}:{ln}", line, deny, blobs[s])
    return t


def run(root: pathlib.Path, deny_path: pathlib.Path, rev: str, since: str | None = None) -> int:
    try:
        t = scan(root, cw.load_deny(deny_path), rev, since)
    except Blind as exc:
        print(f"{GATE}: DID NOT FINISH LOOKING -- {exc}", file=sys.stderr)
        return 2
    found = t.lines()
    if found:
        print("\n".join(found))
    verdict = f"{len(found)} finding group(s)" if found else "OK"
    print(f"{GATE}: {verdict} -- {t.commits} commit(s), "
          f"{t.blobs} text blob(s) read ({t.binary} binary) on the ancestry of {rev}"
          + (f" not reachable from {since}" if since else ""))
    receipt = os.environ.get(RECEIPT_ENV)
    if receipt:
        pathlib.Path(receipt).write_text(f"commits={t.commits} blobs={t.blobs} findings={len(found)}\n",
                                         encoding="utf-8")
    return 1 if found else 0


# ---------------------------------------------------------------- selftest (both directions)

def _sh(repo: pathlib.Path, *args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, **(env or {})})


def _quiet(root: pathlib.Path, deny: pathlib.Path) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = run(root, deny, "HEAD")
    return rc, buf.getvalue()


def selftest() -> list[str]:
    word = "zebra"
    clean_id = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "noreply@github.com"}
    domain = ".".join(("corp", "io"))
    leak = "@".join(("ops", domain))
    cases = {  # name: (commits [(files, message, identity)], want rc, needle)
        "deleted-word": ([({"a.txt": f"uses {word}\n"}, "add", clean_id), ({"a.txt": "clean\n"}, "fix", clean_id)],
                         1, "HISTORY blob: word sha256:"),
        "message": ([({"a.txt": "x\n"}, f"talk about {word.title()}Host", clean_id)], 1, "HISTORY commit message"),
        "identity": ([({"a.txt": "x\n"}, "add", {**clean_id, "GIT_AUTHOR_EMAIL": leak})], 1, "HISTORY author email"),
        "old-path": ([({f"{word}_rows.md": "x\n"}, "add", clean_id), ({"rows.md": "x\n"}, "mv", clean_id)],
                     1, "HISTORY path"),
        "clean": ([({"a.txt": "x\n", "b.bin": "\x00" + word}, "add", clean_id)], 0, "OK -- 1 commit"),
        "granted": ([({"adapters/z.txt": f"{word}\n"}, "add", clean_id)], 0, "OK"),
    }
    zw = cw.sha(word)
    fails: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, (commits, want, needle) in cases.items():
            repo = pathlib.Path(tmp) / name
            repo.mkdir()
            deny = pathlib.Path(tmp) / f"{name}.json"
            body: dict[str, object] = {"denied": [zw]}
            if name == "granted":
                body["own_subject"] = {zw: "adapters"}
            deny.write_text(json.dumps(body), encoding="utf-8")
            _sh(repo, "init", "-q")
            for files, msg, ident in commits:
                for p in repo.iterdir():
                    if p.name != ".git":
                        shutil.rmtree(p) if p.is_dir() else p.unlink()
                for rel, text in files.items():
                    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                    (repo / rel).write_bytes(text.encode("utf-8"))
                _sh(repo, "add", "-A")
                _sh(repo, "commit", "-q", "--allow-empty", "-m", msg, env=ident)
            rc, out = _quiet(repo, deny)
            if rc != want or needle not in out:
                fails.append(f"{name}: exit {rc} (want {want}), output lacks {needle!r}: {out.strip()[:300]}")
            if name != "old-path" and word in out.lower() or out.find(domain) >= 0:
                fails.append(f"{name}: the output spelled what it refuses: {out.strip()[:300]}")
        shallow = pathlib.Path(tmp) / "shallow"
        src = pathlib.Path(tmp) / "deleted-word"
        subprocess.run(["git", "clone", "-q", "--depth", "1", src.as_uri(), str(shallow)], check=True,
                       capture_output=True)
        rc, out = _quiet(shallow, pathlib.Path(tmp) / "clean.json")
        if rc != 2 or "shallow" not in out:
            fails.append(f"shallow: exit {rc} (want 2): {out.strip()[:200]}")
    return fails


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser("ci-consumer-words-history", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--deny", type=pathlib.Path, metavar="FILE", help="the deny file ci-consumer-words reads")
    ap.add_argument("--rev", default="HEAD", help="read the ancestry of this revision (default HEAD)")
    ap.add_argument("--since", metavar="REV", help="read only what REV cannot reach (an ancestor of --rev): "
                    "an incremental re-scan; blobs never change, so the union with the earlier scan is whole")
    ap.add_argument("--root", type=pathlib.Path, default=pathlib.Path("."), help="the repository (default .)")
    ap.add_argument("--selftest", action="store_true", help="prove the scan fires and stays quiet")
    args = ap.parse_args(argv)
    if args.selftest:
        if args.deny is not None:
            print(f"{GATE}: --selftest with --deny would exit 0 without ruling the history", file=sys.stderr)
            return 2
        fails = selftest()
        print("\n".join(fails) or f"{GATE}: selftest OK")
        return 1 if fails else 0
    if args.deny is None:
        print(f"{GATE}: need --deny FILE -- a scan told to refuse nothing cannot look", file=sys.stderr)
        return 2
    return run(args.root, args.deny, args.rev, args.since)


if __name__ == "__main__":
    sys.exit(main())
