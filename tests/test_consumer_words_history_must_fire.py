"""ci-consumer-words-history must fire: a deny-listed word that lives only in HISTORY (a deleted line, an
old file name, a commit message) or a real author address exits 1 naming where, never the word; a clean
history exits 0; a shallow clone, an unknown revision or a missing deny file exits 2. Synthetic words,
real git repositories, run the way a caller runs the tool."""
from __future__ import annotations

import json
from pathlib import Path

from conftest import git, run_tool, write

from ci_kit import consumer_words as cw
from ci_kit import consumer_words_history as cwh

WORD = "zebra"


def _deny(tmp_path: Path, **extra: object) -> Path:
    p = tmp_path / "deny.json"
    p.write_text(json.dumps({"denied": [cw.sha(WORD)], **extra}), encoding="utf-8")
    return p


def _commit(r: Path, files: dict[str, str], msg: str = "c") -> None:
    for rel, text in files.items():
        write(r / rel, text)
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", msg)


def _run(r: Path, deny: Path, *extra: str):
    return run_tool("consumer_words_history", r, "--deny", str(deny), *extra)


def test_selftest_passes() -> None:
    assert cwh.selftest() == []


def test_word_deleted_from_the_tree_still_fires(new_repo, tmp_path: Path) -> None:
    r = new_repo()
    _commit(r, {"a.md": f"the {WORD.title()}Client\n"})
    _commit(r, {"a.md": "clean\n"})
    cp = _run(r, _deny(tmp_path))
    assert cp.returncode == 1, cp.stdout + cp.stderr
    assert "HISTORY blob: word sha256:" + cw.sha(WORD)[:12] in cp.stdout
    assert WORD not in cp.stdout.lower()


def test_commit_message_and_old_name_fire(new_repo, tmp_path: Path) -> None:
    r = new_repo()
    _commit(r, {f"{WORD}_notes.md": "x\n"}, msg="first")
    git(r, "mv", f"{WORD}_notes.md", "notes.md")
    git(r, "commit", "-q", "-m", f"rename the {WORD} notes")
    cp = _run(r, _deny(tmp_path))
    assert cp.returncode == 1
    assert "HISTORY commit message" in cp.stdout and "HISTORY path" in cp.stdout


def test_real_author_address_fires_noreply_does_not(new_repo, tmp_path: Path) -> None:
    r = new_repo()
    git(r, "config", "user.email", "123+someone@users.noreply.github.com")
    _commit(r, {"a.md": "x\n"}, msg="m\n\nCo-Authored-By: Bot <noreply@vendor.io>")
    assert _run(r, _deny(tmp_path)).returncode == 0
    domain = ".".join(("corp", "io"))
    git(r, "config", "user.email", "@".join(("someone", domain)))
    _commit(r, {"b.md": "y\n"})
    cp = _run(r, _deny(tmp_path))
    assert cp.returncode == 1 and "HISTORY author email" in cp.stdout
    assert cp.stdout.find(domain) < 0


def test_granted_prefix_is_quiet(new_repo, tmp_path: Path) -> None:
    r = new_repo()
    _commit(r, {"adapters/z.md": f"{WORD}\n", "core.md": "x\n"})
    deny = _deny(tmp_path, own_subject={cw.sha(WORD): "adapters"})
    cp = _run(r, deny)
    assert cp.returncode == 0, cp.stdout + cp.stderr


def test_blind_inputs_exit_2(new_repo, tmp_path: Path) -> None:
    r = new_repo()
    _commit(r, {"a.md": "x\n"})
    _commit(r, {"a.md": "y\n"})
    assert _run(r, _deny(tmp_path), "--rev", "no-such-rev").returncode == 2
    assert _run(r, tmp_path / "missing.json").returncode == 2
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", r.as_uri(), str(shallow))
    cp = _run(shallow, _deny(tmp_path))
    assert cp.returncode == 2 and "shallow" in cp.stderr
    assert run_tool("consumer_words_history", r).returncode == 2   # no --deny


def test_since_reads_only_what_the_old_head_cannot_reach(new_repo, tmp_path: Path) -> None:
    r = new_repo()
    _commit(r, {"a.md": f"{WORD}\n"}, msg="old")
    old = git(r, "rev-parse", "HEAD").stdout.strip()
    _commit(r, {"b.md": "clean\n"}, msg="new")
    deny = _deny(tmp_path)
    assert _run(r, deny).returncode == 1                       # the whole history holds the word
    cp = _run(r, deny, "--since", old)
    assert cp.returncode == 0, cp.stdout + cp.stderr          # the old blob is not re-read
    assert "not reachable from" in cp.stdout
    assert _run(r, deny, "--since", "HEAD").returncode == 0     # nothing new is clean, not blind
    _commit(r, {"c.md": f"x {WORD}\n"}, msg="newer")
    assert _run(r, deny, "--since", old).returncode == 1       # a new blob with the word fires


def test_since_off_the_ancestry_is_blind(new_repo, tmp_path: Path) -> None:
    r = new_repo()
    _commit(r, {"a.md": "x\n"})
    git(r, "checkout", "-q", "-b", "side")
    _commit(r, {"s.md": "y\n"})
    side = git(r, "rev-parse", "HEAD").stdout.strip()
    git(r, "checkout", "-q", "-")
    _commit(r, {"m.md": "z\n"})
    cp = _run(r, _deny(tmp_path), "--since", side)
    assert cp.returncode == 2 and "not an ancestor" in cp.stderr
