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
    assert "pkg/a.md:1: email address" in res.stdout and "pkg/a.md:2: private IPv4 address (sha256:" in res.stdout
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


# ---- reviewer-934 classes: every shape the gate refuses goes RED; every flag that skips the scan is refused


@pytest.mark.parametrize("typed", ["Zebra", "ZEBRA", "zebra"])
def test_digest_of_any_case_round_trips_red(new_repo, typed: str) -> None:
    """The guard that could not fire: a digest --digest hands out must turn the gate RED on the word."""
    r0 = new_repo("d")
    dig = run_tool("consumer_words", r0, "--digest", typed)
    assert dig.returncode == 0, dig.stderr
    r = _repo(new_repo, {"pkg/a.py": f"{typed}Client(){NL}"}, {"denied": [dig.stdout.strip()]})
    assert _run(r).returncode == 1


def test_digest_underscore_word_catches_every_spelling(new_repo) -> None:
    dig = run_tool("consumer_words", new_repo("d"), "--digest", "zebra_crossing")
    assert dig.returncode == 0 and "hashed as its matched form" in dig.stderr
    body = NL.join(("zebra-crossing", "ZebraCrossing", "zebra_crossing")) + NL
    res = _run(_repo(new_repo, {"pkg/a.py": body}, {"denied": [dig.stdout.strip()]}))
    assert res.returncode == 1 and all(f"pkg/a.py:{n}: word" in res.stdout for n in (1, 2, 3)), res.stdout


@pytest.mark.parametrize("word", ["corp.io", "a b", "-x", "x__y", "café", "a/b"])
def test_digest_refuses_a_word_no_token_can_produce(new_repo, word: str) -> None:
    res = run_tool("consumer_words", new_repo("d"), f"--digest={word}", "--digest", WORD)
    assert res.returncode == 2 and "could never match" in res.stderr and not res.stdout.strip(), res.stdout


@pytest.mark.parametrize("tok", ["Q-Z", "Q.Z"])
def test_digest_exact_refuses_a_split_token(new_repo, tok: str) -> None:
    res = run_tool("consumer_words", new_repo("d"), "--digest-exact", tok)
    assert res.returncode == 2 and "could never match" in res.stderr


@pytest.mark.parametrize("mode", [["--selftest"], ["--digest", WORD], ["--digest-exact", "QZX"]])
def test_mode_flag_mixed_with_a_scan_is_refused(new_repo, mode: list[str]) -> None:
    """A reusable's args carrying a mode flag would exit 0 without ruling the tree."""
    r = _repo(new_repo, {"pkg/a.py": WORD + NL}, {"denied": [D]})
    res = run_tool("consumer_words", r, "--deny", "ci/deny.json", "--path", "pkg", *mode)
    assert res.returncode == 2 and "green unscanned" in res.stderr, res.stdout + res.stderr


def test_receipt_written_only_by_a_finished_scan(new_repo, monkeypatch, tmp_path: Path) -> None:
    receipt = tmp_path / "r.txt"
    monkeypatch.setenv(cw.RECEIPT_ENV, str(receipt))
    r = _repo(new_repo, {"pkg/a.py": "x" + NL}, {"denied": [D]})
    assert _run(r).returncode == 0 and receipt.read_text(encoding="utf-8") == "read=1 findings=0\n"
    receipt.unlink()
    assert run_tool("consumer_words", r, "-h").returncode == 0 and not receipt.exists()


def test_name_is_judged_below_its_path(new_repo) -> None:
    res = _run(_repo(new_repo, {"zebra/pkg/a.py": "x" + NL}, {"denied": [D]}), "zebra/pkg")
    assert res.returncode == 0, res.stdout + res.stderr


def test_nested_path_of_binaries_only_is_blind(new_repo) -> None:
    r = _repo(new_repo, {"pkg/a.py": "x" + NL, "pkg/sub/logo.png": b"\x89PNG\x00\xff"}, {"denied": [D]})
    for order in (("pkg", "pkg/sub"), ("pkg/sub", "pkg")):
        res = _run(r, *order)
        assert res.returncode == 2 and "--path pkg/sub holds no" in res.stderr, (order, res.stderr)


@pytest.mark.parametrize("prefix", [".", "/", "./"])
def test_whole_repo_grant_is_refused(new_repo, prefix: str) -> None:
    res = _run(_repo(new_repo, {"pkg/a.py": WORD + NL}, {"denied": [D], "own_subject": {D: prefix}}))
    assert res.returncode == 2 and "grants the whole repository" in res.stderr


def test_malformed_grant_key_is_not_printed(new_repo) -> None:
    bad = "NOT-A-DIGEST-" + "q" * 20
    res = _run(_repo(new_repo, {"pkg/a.py": "x" + NL}, {"denied": [D], "own_subject": {bad: "pkg"}}))
    assert res.returncode == 2 and "not a lower-case sha256" in res.stderr and bad[:12] not in res.stderr


def test_reserved_domains_netmasks_and_scp_remotes(new_repo) -> None:
    ok = "a@example.com b@mail.example.org mask 255.255.255.0" + NL
    assert _run(_repo(new_repo, {"pkg/a.md": ok}, {"denied": [D]})).returncode == 0
    remote = "git" + "@" + "corp.io:o/r.git" + NL
    res = _run(_repo(lambda: new_repo("r2"), {"pkg/a.md": remote}, {"denied": [D]}))
    assert res.returncode == 1 and "pkg/a.md:1: scp-style remote" in res.stdout and "corp.io" not in res.stdout


# ---- review round 2


def test_selftest_never_writes_the_callers_receipt(new_repo, monkeypatch, tmp_path: Path) -> None:
    """`args: --selftest` in the reusable must not pass its receipt step: the proof's inner scans are
    real scans, and each would otherwise write `read=1 findings=0`."""
    receipt = tmp_path / "r.txt"
    monkeypatch.setenv(cw.RECEIPT_ENV, str(receipt))
    res = run_tool("consumer_words", new_repo(), "--selftest")
    assert res.returncode == 0 and not receipt.exists(), res.stdout + res.stderr


def test_receipt_counts_findings_on_exit_1(new_repo, monkeypatch, tmp_path: Path) -> None:
    receipt = tmp_path / "r.txt"
    monkeypatch.setenv(cw.RECEIPT_ENV, str(receipt))
    r = _repo(new_repo, {"pkg/a.py": WORD + NL + WORD + "Client" + NL}, {"denied": [D]})
    assert _run(r).returncode == 1 and receipt.read_text(encoding="utf-8") == "read=1 findings=2\n"


@pytest.mark.parametrize("grant", ["pkg", "pkg/", "pkg/core"])
def test_grant_covering_a_whole_path_is_refused(new_repo, grant: str) -> None:
    deny = {"denied": [D], "own_subject": {D: grant}}
    res = _run(_repo(new_repo, {"pkg/b.py": WORD + NL, "pkg/core/a.py": WORD + NL}, deny), "pkg/core")
    assert res.returncode == 2 and "covers ALL of --path pkg/core" in res.stderr, res.stdout + res.stderr


def test_a_narrow_grant_under_a_whole_repo_scan_is_a_grant(new_repo) -> None:
    deny = {"denied": [D], "own_subject": {D: "pkg/adapters"}}
    r = _repo(new_repo, {"pkg/adapters/z.py": WORD + NL, "pkg/core.py": "x" + NL}, deny)
    res = _run(r, ".")
    assert res.returncode == 0, res.stdout + res.stderr
    write(r / "pkg" / "core.py", WORD + NL)  # the other direction: outside the grant it is still refused
    git(r, "add", "-A")
    res = _run(r, ".")
    assert res.returncode == 1 and "pkg/core.py:1: word" in res.stdout, res.stdout + res.stderr


@pytest.mark.parametrize("path", ["pkg/../docs", "..", "pkg/..", "pkg\\..\\docs"])
def test_a_path_with_a_dotdot_segment_is_refused(new_repo, path: str) -> None:
    r = _repo(new_repo, {"pkg/a.py": "x" + NL, "docs/zebra.md": "x" + NL}, {"denied": [D]})
    res = _run(r, path)
    assert res.returncode == 2 and "`..` segment" in res.stderr, res.stdout + res.stderr


def test_a_path_with_dots_in_a_name_is_not_dotdot(new_repo) -> None:
    r = _repo(new_repo, {"pkg..v2/a.py": "x" + NL}, {"denied": [D]})
    res = _run(r, "pkg..v2")
    assert res.returncode == 0, res.stdout + res.stderr


def test_nested_path_read_under_its_parent_is_not_blind(new_repo) -> None:
    r = _repo(new_repo, {"pkg/a.py": "x" + NL, "pkg/sub/b.py": "y" + NL}, {"denied": [D]})
    for order in (("pkg", "pkg/sub"), ("pkg/sub", "pkg")):
        res = _run(r, *order)
        assert res.returncode == 0 and "2 tracked text file(s) clean" in res.stdout, (order, res.stdout + res.stderr)


@pytest.mark.parametrize("target, want", [("../elsewhere.txt", 0), (f"../../{WORD}/conf", 1)])
def test_symlink_is_judged_by_name_and_target_string(new_repo, target: str, want: int) -> None:
    """The file it points at is not read (it is another tracked file, or outside the repo), but the
    target STRING is in the blob, so a consumer word there is published and refused."""
    r = new_repo()
    write(r / "pkg" / "a.py", "x" + NL)
    write(r / "elsewhere.txt", WORD + NL)
    try:
        (r / "pkg" / "link.txt").symlink_to(target)
    except OSError:
        pytest.skip("this filesystem cannot make a symlink")
    write(r / "ci" / "deny.json", json.dumps({"denied": [D]}))
    git(r, "add", "-A")
    res = _run(r)
    assert res.returncode == want, res.stdout + res.stderr
    if want:
        assert "pkg/link.txt:link: word" in res.stdout, res.stdout


@pytest.mark.parametrize("flag, word, note", [
    ("--digest-exact", "FooBar", "never inside a longer camelCase token"),
    ("--digest", "ab-cd-ef-gh-ij", "5 pieces > 4"),
])
def test_digest_says_when_an_entry_reaches_less(new_repo, flag: str, word: str, note: str) -> None:
    res = run_tool("consumer_words", new_repo(), flag, word, "--digest", WORD)
    assert res.returncode == 0 and note in res.stderr and len(res.stdout.split()) == 2, res.stdout + res.stderr


def test_each_private_address_is_its_own_key_and_a_version_bump_is_not() -> None:
    """A LAN address landing where another is already known must be a NEW key (a history scan
    judged by key presence pages on it); a four-part version string bumped must not be."""
    from ci_kit.consumer_words import address_hits

    a, b = ".".join(("192", "168", "1", "20")), ".".join(("192", "168", "1", "21"))
    ka, kb = address_hits(a), address_hits(b)
    assert len(ka) == len(kb) == 1 and ka != kb
    assert all(k.startswith("private IPv4 address (sha256:") for k in ka | kb)
    assert a not in " ".join(ka)
    v1, v2 = ".".join(("1", "7", "12", "25")), ".".join(("1", "7", "13", "0"))
    assert address_hits(v1) == address_hits(v2) == {
        "IPv4 address outside loopback and the documentation ranges"}
