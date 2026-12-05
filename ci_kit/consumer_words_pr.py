#!/usr/bin/env python3
"""consumer_words_pr -- the text a squash merge would PUBLISH, ruled while it is still a pull request.

WHY (2026-12-05). `ci-consumer-words` rules the files a merge publishes; `ci-consumer-words-history`
rules a history that is already public. Neither read the TEXT a pull request carries into the default
branch: a squash merge writes the PR title and every commit message of the branch into one public
commit, and a public history is never rewritten. A deny-listed word in one sub-commit line (a test
double being renamed, the word in its ordinary sense) became permanent public history with every gate
green, and only the after-the-fact history scan saw it. This entry point rules that text BEFORE the
merge, with the same deny file, word matcher, address rule and no-reply exemption -- imported from the
history gate, never copied -- so it can only ever disagree with that scan about what it reads, not
about what a word is.

WHAT IS READ:
- every commit message on `--head` that `--base` cannot reach (`git log HEAD ^BASE`: the branch's own
  commits, whether or not the branch is behind its base);
- each `--text FILE`, line by line: the caller writes the PR title and body there from the event.
NOT read: blobs and paths (the tree gate rules what the merge publishes as files) and author or
committer identities (the repository's git configuration, which the history gate rules).
A text has no path, so an `own_subject` grant (a path prefix) never excuses a word in it.

Findings are grouped by (what, digest) as the history gate groups them, prefixed `PR`; nothing printed
spells a denied word.

Exit 0 clean, 1 findings, 2 could not look: not a git repository, a SHALLOW clone (the base may be cut
off, so the range would be wrong), an unknown `--base` / `--head`, NO commit in the range (a base/head
mix-up reads nothing and would pass), a `--text` file that cannot be read, a broken deny file. With
`CI_KIT_CONSUMER_WORDS_PR_RECEIPT` set a finished scan writes `commits=N texts=N findings=N`.

  ci-consumer-words-pr --deny FILE --base REV --head REV [--text FILE ...] [--root DIR]
  ci-consumer-words-pr --selftest
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
from collections.abc import Sequence

from ci_kit import consumer_words as cw
from ci_kit import consumer_words_history as cwh

GATE = "consumer-words-pr"
RECEIPT_ENV = "CI_KIT_CONSUMER_WORDS_PR_RECEIPT"


def scan(root: pathlib.Path, deny: cw.Deny, base: str, head: str,
         texts: Sequence[pathlib.Path] = ()) -> tuple[cwh.Tally, int]:
    """-> (the tally, texts read). Raises cwh.Blind when it could not look."""
    if cwh._git(root, "rev-parse", "--is-shallow-repository").strip() == b"true":
        raise cwh.Blind("shallow clone: the base may be cut off, so the range would be wrong (fetch-depth: 0)")
    for rev in (base, head):
        cwh._git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    t = cwh.Tally()
    for h, *_ident, body in cwh._commits(root, [head, f"^{base}"]):
        t.commits += 1
        for ln, line in enumerate(body.split("\n"), start=1):
            t.judge("commit message", f"{h[:10]}:{ln}", line, deny)
    if not t.commits:
        raise cwh.Blind(f"no commit on {head} that {base} cannot reach: nothing a merge would publish "
                        "(--base and --head swapped, or the branch is already in its base?)")
    for p in texts:
        try:
            text = p.read_bytes().decode("utf-8", "replace")
        except OSError as exc:
            raise cwh.Blind(f"--text {p}: {exc}") from None
        for ln, line in enumerate(text.split("\n"), start=1):
            t.judge(f"text {p.stem}", f"{p.stem}:{ln}", line, deny)
    return t, len(texts)


def run(root: pathlib.Path, deny_path: pathlib.Path, base: str, head: str,
        texts: Sequence[pathlib.Path] = ()) -> int:
    try:
        t, n_texts = scan(root, cw.load_deny(deny_path), base, head, texts)
    except cwh.Blind as exc:
        print(f"{GATE}: DID NOT FINISH LOOKING -- {exc}", file=sys.stderr)
        return 2
    found = [line.replace("HISTORY ", "PR ", 1) for line in t.lines()]
    if found:
        print("\n".join(found))
    verdict = f"{len(found)} finding group(s)" if found else "OK"
    print(f"{GATE}: {verdict} -- {t.commits} commit message(s) on {head} not reachable from {base}, "
          f"{n_texts} text file(s)")
    receipt = os.environ.get(RECEIPT_ENV)
    if receipt:
        pathlib.Path(receipt).write_text(f"commits={t.commits} texts={n_texts} findings={len(found)}\n",
                                         encoding="utf-8")
    return 1 if found else 0


# ---------------------------------------------------------------- selftest (both directions)

def _quiet(root: pathlib.Path, deny: pathlib.Path, base: str, texts: Sequence[pathlib.Path]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = run(root, deny, base, "HEAD", texts)
    return rc, buf.getvalue()


def selftest() -> list[str]:
    word = "zebra"
    ident = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    domain = ".".join(("corp", "io"))
    mail = "@".join(("ops", domain))
    fails: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        deny = root / "deny.json"
        deny.write_text(json.dumps({"denied": [cw.sha(word)]}), encoding="utf-8")
        clean, dirty, mailed = root / "clean.txt", root / "title.txt", root / "body.txt"
        clean.write_text("a clean title\n", encoding="utf-8")
        dirty.write_text(f"rename the {word.title()}Double\n", encoding="utf-8")
        mailed.write_text(f"ask {mail}\n\nCo-Authored-By: Bot <noreply@vendor.io>\n", encoding="utf-8")
        cases = {  # name: (base message, branch [(file text, message)], texts, want rc, needle)
            "message": ("base", [("x\n", "add"), ("y\n", f"talk about {word.title()}Host")], [clean],
                        1, "PR commit message: word sha256:"),
            "text": ("base", [("x\n", "add")], [dirty], 1, "PR text title: word sha256:"),
            "address": ("base", [("x\n", "add")], [mailed], 1, "PR text body: email address"),
            "clean": ("base", [("x\n", "add\n\nCo-Authored-By: Bot <noreply@vendor.io>")], [clean], 0, "OK -- 1 "),
            "blob-not-read": ("base", [(f"{word}\n", "add")], [clean], 0, "OK"),
            "base-not-read": (f"old {word}", [("x\n", "add")], [clean], 0, "OK"),
            "no-commits": ("base", [], [clean], 2, "no commit on HEAD"),
            "missing-text": ("base", [("x\n", "add")], [root / "absent.txt"], 2, "--text"),
        }
        for name, (base_msg, branch, texts, want, needle) in cases.items():
            repo = root / name
            repo.mkdir()
            cwh._sh(repo, "init", "-q")
            cwh._sh(repo, "commit", "-q", "--allow-empty", "-m", base_msg, env=ident)
            base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                                  text=True, check=True).stdout.strip()
            for i, (text, msg) in enumerate(branch):
                (repo / f"f{i}.txt").write_text(text, encoding="utf-8")
                cwh._sh(repo, "add", "-A")
                cwh._sh(repo, "commit", "-q", "-m", msg, env=ident)
            rc, out = _quiet(repo, deny, base, texts)
            if rc != want or needle not in out:
                fails.append(f"{name}: exit {rc} (want {want}), output lacks {needle!r}: {out.strip()[:300]}")
            if word in out.lower() or domain in out:
                fails.append(f"{name}: the output spelled what it refuses: {out.strip()[:300]}")
        shallow = root / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", (root / "message").as_uri(), str(shallow)],
                       check=True, capture_output=True)
        rc, out = _quiet(shallow, deny, "HEAD~1", [clean])
        if rc != 2 or "shallow" not in out:
            fails.append(f"shallow: exit {rc} (want 2): {out.strip()[:200]}")
    return fails


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser("ci-consumer-words-pr", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--deny", type=pathlib.Path, metavar="FILE", help="the deny file ci-consumer-words reads")
    ap.add_argument("--base", metavar="REV", help="the pull request's base commit")
    ap.add_argument("--head", metavar="REV", help="the pull request's head commit")
    ap.add_argument("--text", type=pathlib.Path, action="append", default=[], metavar="FILE",
                    help="a text the merge publishes or shows (the PR title, the PR body); repeatable")
    ap.add_argument("--root", type=pathlib.Path, default=pathlib.Path("."), help="the repository (default .)")
    ap.add_argument("--selftest", action="store_true", help="prove the scan fires and stays quiet")
    args = ap.parse_args(argv)
    if args.selftest:
        if args.deny is not None or args.base or args.head or args.text:
            print(f"{GATE}: --selftest with scan flags would exit 0 without ruling the pull request",
                  file=sys.stderr)
            return 2
        fails = selftest()
        print("\n".join(fails) or f"{GATE}: selftest OK")
        return 1 if fails else 0
    if args.deny is None or not args.base or not args.head:
        print(f"{GATE}: need --deny FILE --base REV --head REV -- a scan of no range cannot look", file=sys.stderr)
        return 2
    return run(args.root, args.deny, args.base, args.head, args.text)


if __name__ == "__main__":
    sys.exit(main())
