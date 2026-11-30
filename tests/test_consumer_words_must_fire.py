"""ci-consumer-words must fire: a deny-listed word (by digest) exits 1 naming the file and the digest
prefix -- never the word; clean text exits 0; a broken deny file, a path with nothing to read or an
unreadable file exits 2. The words are synthetic, on throwaway REAL git repos run the way a caller
runs the tool."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import NL, git, run_tool, write

from ci_kit import consumer_words as cw

WORD = "zebra"
D = cw.sha(WORD)


def _repo(new_repo, files: dict[str, str | bytes], deny: object) -> Path:
    r = new_repo()
    for rel, body in {**files, "ci/deny.json": json.dumps(deny)}.items():
        p = r / rel
        if isinstance(body, bytes):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(body)
        else:
            write(p, body)
    git(r, "add", "-A")
    return r


def _run(r: Path, *paths: str):
    args = ["--deny", "ci/deny.json"]
    for p in paths or ("pkg",):
        args += ["--path", p]
    return run_tool("consumer_words", r, *args)


def test_selftest_passes() -> None:
    assert cw.selftest() == []


@pytest.mark.parametrize("shape", ["ZEBRA", "ZebraClient", "zebra0x", "a_zebra_b", "get-zebra-rows"])
def test_every_tokenizer_shape_hits(shape: str) -> None:
    assert cw.word_hits(shape, cw.Deny(frozenset({D}))) == {D}


@pytest.mark.parametrize("text", ["zebrax", "zebraueue", "a zebr a"])
def test_a_longer_or_split_word_does_not(text: str) -> None:
    assert cw.word_hits(text, cw.Deny(frozenset({D}))) == set()


def test_word_exits_1_with_digest_never_the_word(new_repo) -> None:
    r = _repo(new_repo, {"pkg/a.py": "x = 1" + NL + "ZebraClient()" + NL}, {"denied": [D]})
    res = _run(r)
    assert res.returncode == 1, res.stdout + res.stderr
    assert f"CONSUMER pkg/a.py:2: word sha256:{D[:12]}" in res.stdout
    assert WORD not in (res.stdout + res.stderr).lower()


def test_clean_tree_exits_0_and_counts_binary(new_repo) -> None:
    r = _repo(new_repo, {"pkg/a.py": "x = 1" + NL, "pkg/logo.png": b"\x89PNG\x00\xff",
                         "app/b.py": WORD + NL}, {"denied": [D]})
    res = _run(r)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "1 tracked text file(s) clean (1 binary)" in res.stdout


def test_file_name_is_checked(new_repo) -> None:
    r = _repo(new_repo, {"pkg/zebra_rows.md": "rows" + NL}, {"denied": [D]})
    res = _run(r)
    assert res.returncode == 1 and "pkg/zebra_rows.md:name: word" in res.stdout, res.stdout


def test_email_and_private_ip_are_refused_by_kind(new_repo) -> None:
    mail, ip = "@".join(("ops", "corp.io")), ".".join(("10", "9", "8", "7"))
    r = _repo(new_repo, {"pkg/a.md": f"{mail}{NL}{ip}{NL}ops@x.example 192.0.2.1{NL}"}, {"denied": [D]})
    res = _run(r)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "pkg/a.md:1: email address" in res.stdout and "pkg/a.md:2: IPv4 address" in res.stdout
    assert "corp.io" not in res.stdout and ip not in res.stdout
    assert ":3:" not in res.stdout


def test_exact_token_is_case_sensitive(new_repo) -> None:
    tok = "QZX"
    r = _repo(new_repo, {"pkg/a.py": f"qzx = 1{NL}{tok}_FLAG = 2{NL}"}, {"denied_exact": [cw.sha(tok)]})
    res = _run(r)
    assert res.returncode == 1 and "pkg/a.py:2: word" in res.stdout and ":1:" not in res.stdout, res.stdout


def test_grant_allows_its_prefix_only_and_must_stay_used(new_repo) -> None:
    deny = {"denied": [D], "own_subject": {D: ["pkg/adapters"]}}
    ok = _repo(new_repo, {"pkg/adapters/z.py": WORD + NL, "pkg/core.py": "x" + NL}, deny)
    assert _run(ok).returncode == 0
    r2 = new_repo("r2")
    for rel, body in {"pkg/adapters/z.py": WORD, "pkg/core.py": WORD, "ci/deny.json": json.dumps(deny)}.items():
        write(r2 / rel, body + NL)
    git(r2, "add", "-A")
    res = _run(r2)
    assert res.returncode == 1 and "pkg/core.py:1: word" in res.stdout and "adapters/z.py" not in res.stdout


def test_unused_grant_is_a_finding(new_repo) -> None:
    r = _repo(new_repo, {"pkg/adapters/z.py": "x" + NL}, {"denied": [D], "own_subject": {D: "pkg/adapters"}})
    res = _run(r)
    assert res.returncode == 1 and "-> pkg/adapters: no scanned file under it carries the word" in res.stdout


@pytest.mark.parametrize("deny, needle", [
    ({"denied": []}, "refuses nothing"),
    ({"denied": ["ZEBRA"]}, "lower-case sha256 hex"),
    ({"denied": [D], "own_subject": {cw.sha("x"): "pkg"}}, "stale grant"),
    ({"denied": [D], "own_subject": {D: []}}, "one or more non-empty path prefixes"),
    ({"denied": [D], "allow": []}, "unknown key"),
])
def test_broken_deny_file_exits_2(new_repo, deny: object, needle: str) -> None:
    res = _run(_repo(new_repo, {"pkg/a.py": "x" + NL}, deny))
    assert res.returncode == 2 and needle in res.stderr, res.stdout + res.stderr


def test_blind_directions_exit_2(new_repo) -> None:
    latin = _run(_repo(new_repo, {"pkg/a.md": b"caf\xe9\n"}, {"denied": [D]}))
    assert latin.returncode == 2 and "re-save it as UTF-8" in latin.stderr, latin.stderr
    r = new_repo("bin")
    (r / "pkg").mkdir()
    (r / "pkg" / "logo.png").write_bytes(b"\x89PNG\x00\xff")
    write(r / "ci" / "deny.json", json.dumps({"denied": [D]}))
    git(r, "add", "-A")
    only_binary = _run(r)
    assert only_binary.returncode == 2 and "--path pkg holds no tracked text file" in only_binary.stderr
    missing = _run(r, "nope")
    assert missing.returncode == 2, missing.stdout + missing.stderr
    no_args = run_tool("consumer_words", r)
    assert no_args.returncode == 2 and "need --deny FILE" in no_args.stderr


def test_digest_mode_prints_the_digest(new_repo) -> None:
    res = run_tool("consumer_words", new_repo(), "--digest", WORD)
    assert res.returncode == 0 and res.stdout.strip() == D
