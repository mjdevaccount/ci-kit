"""ci-consumer-words-pr must fire: a deny-listed word in a pull request's own commit message, title or
body -- the text a squash merge publishes -- exits 1 naming where, never the word; the same word only
in a file, in the base's history, or in a no-reply trailer exits 0; a shallow clone, an empty range, an
unknown revision, an unreadable text or a missing deny file exits 2. Synthetic words, real git
repositories, run the way a caller runs the tool."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import git, run_tool, write

from ci_kit import consumer_words as cw
from ci_kit import consumer_words_pr as cwp

WORD = "zebra"
HIT = "word sha256:" + cw.sha(WORD)[:12]


def _deny(tmp_path: Path) -> Path:
    p = tmp_path / "deny.json"
    p.write_text(json.dumps({"denied": [cw.sha(WORD)]}), encoding="utf-8")
    return p


def _commit(r: Path, files: dict[str, str], msg: str) -> str:
    for rel, text in files.items():
        write(r / rel, text)
    git(r, "add", "-A")
    git(r, "commit", "-q", "--allow-empty", "-m", msg)
    return git(r, "rev-parse", "HEAD").stdout.strip()


def _text(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / f"{name}.txt"
    p.write_text(body, encoding="utf-8")
    return p


def _run(r: Path, deny: Path, base: str, *extra: str, head: str = "HEAD"):
    return run_tool("consumer_words_pr", r, "--deny", str(deny), "--base", base, "--head", head, *extra)


@pytest.fixture
def branch(new_repo):
    """A repo with a base commit; returns (repo, base sha)."""
    r = new_repo()
    return r, _commit(r, {"a.md": "x\n"}, "base")


def test_selftest_passes() -> None:
    assert cwp.selftest() == []


def test_a_sub_commit_line_fires_never_spelling_the_word(branch, tmp_path: Path) -> None:
    r, base = branch
    _commit(r, {"b.md": "y\n"}, "add b")
    _commit(r, {"c.md": "z\n"}, f"rename the {WORD} double\n\nthe sub-commit line a squash publishes")
    cp = _run(r, _deny(tmp_path), base, "--text", str(_text(tmp_path, "pr-title", "clean\n")))
    assert cp.returncode == 1, cp.stdout + cp.stderr
    assert f"PR commit message: {HIT} x1" in cp.stdout
    assert WORD not in cp.stdout.lower() and WORD not in cp.stderr.lower()


@pytest.mark.parametrize("name", ["pr-title", "pr-body"])
def test_title_and_body_fire(branch, tmp_path: Path, name: str) -> None:
    r, base = branch
    _commit(r, {"b.md": "y\n"}, "clean")
    cp = _run(r, _deny(tmp_path), base, "--text", str(_text(tmp_path, name, f"line one\nthe {WORD.title()}Client\n")))
    assert cp.returncode == 1, cp.stdout + cp.stderr
    assert f"PR text {name}: {HIT} x1 ({name}:2)" in cp.stdout


def test_a_real_address_fires_a_noreply_trailer_does_not(branch, tmp_path: Path) -> None:
    r, base = branch
    _commit(r, {"b.md": "y\n"}, "m\n\nCo-Authored-By: Bot <noreply@vendor.io>")
    assert _run(r, _deny(tmp_path), base).returncode == 0
    domain = ".".join(("corp", "io"))
    body = _text(tmp_path, "pr-body", "ping " + "@".join(("ops", domain)) + "\n")
    cp = _run(r, _deny(tmp_path), base, "--text", str(body))
    assert cp.returncode == 1 and "PR text pr-body: email address" in cp.stdout
    assert domain not in cp.stdout


def test_only_the_branch_text_is_read(new_repo, tmp_path: Path) -> None:
    """The word in a FILE (the tree gate's), or in a BASE commit message (already published), or in
    a base commit the branch is behind, is not this gate's finding."""
    r = new_repo()
    base = _commit(r, {"a.md": "x\n"}, f"old {WORD} history")
    git(r, "checkout", "-q", "-b", "feat")
    _commit(r, {"w.md": f"{WORD}\n"}, "clean message")
    git(r, "checkout", "-q", "main")
    newer_base = _commit(r, {"m.md": "z\n"}, f"newer {WORD} on base")
    cp = _run(r, _deny(tmp_path), newer_base, head="feat")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert "1 commit message(s)" in cp.stdout
    assert _run(r, _deny(tmp_path), base, head="feat").returncode == 0


def test_blind_inputs_exit_2(branch, tmp_path: Path) -> None:
    r, base = branch
    _commit(r, {"b.md": "y\n"}, "clean")
    deny = _deny(tmp_path)
    cp = _run(r, deny, "HEAD")                                  # base == head: nothing in range
    assert cp.returncode == 2 and "no commit on" in cp.stderr
    cp = _run(r, deny, "HEAD", head=base)                       # swapped: base is behind head
    assert cp.returncode == 2
    assert _run(r, deny, "no-such-rev").returncode == 2
    assert _run(r, tmp_path / "missing.json", base).returncode == 2
    cp = _run(r, deny, base, "--text", str(tmp_path / "absent.txt"))
    assert cp.returncode == 2 and "--text" in cp.stderr
    assert run_tool("consumer_words_pr", r, "--deny", str(deny)).returncode == 2       # no range
    assert run_tool("consumer_words_pr", r, "--selftest", "--deny", str(deny)).returncode == 2
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", r.as_uri(), str(shallow))
    cp = _run(shallow, deny, "HEAD~1")
    assert cp.returncode == 2


def test_receipt_counts_what_was_read(branch, tmp_path: Path, monkeypatch) -> None:
    r, base = branch
    _commit(r, {"b.md": "y\n"}, "one")
    _commit(r, {"c.md": "z\n"}, "two")
    rec = tmp_path / "receipt"
    monkeypatch.setenv(cwp.RECEIPT_ENV, str(rec))
    t, b = _text(tmp_path, "pr-title", "t\n"), _text(tmp_path, "pr-body", "")
    assert cwp.run(r, _deny(tmp_path), base, "HEAD", [t, b]) == 0
    assert rec.read_text(encoding="utf-8") == "commits=2 texts=2 findings=0\n"
