"""THE CONSUMER WORDS ONCE FOUND IN THIS PUBLIC TREE DO NOT COME BACK -- must fire, both ways.

`ci/consumer-words-found.json` holds the sha256 digests (never the words) of every consumer word a
scan of this repository's own tree found (2026-12-05), plus a private data source's names, listed
so they cannot return (the name sat in one test path, renamed the same day). The found words were already
in the public history, so those digests publish nothing new; the wider list stays private with its
owner. The words were renamed to neutral ones. What remains is FUNCTIONAL and is listed, per file and per word, in the shrink-only
`ci/consumer-words-baseline.json`:
  - the deprecated app-token variable and secret names the v1.40.0 aliases still read, until every
    caller passes the generic `app-client-id` / `app-private-key`;
  - the renovate preset's per-repository rules (and the tests that exercise them), until each rule
    moves into the repository it is about;
  - tests/test_runners_scripts.py's own name pattern and the alias fixtures (they ARE guards).
A count is LINES carrying the word in that file (the matcher answers per line). A new (file, word)
pair, or more lines than the baseline, fails. FEWER fails too: the PR that removes a use lowers the
baseline, so the remainder can only shrink. GENERATED LOCKFILES are not counted: a short word sits
inside random integrity hashes there, and every lock refresh would move it (the names they pin come
from the manifests, which are counted). A word outside the deny file is not this gate's to catch --
the wider private list is scanned over every public repo by its owner.
"""
from __future__ import annotations

import json
import pathlib
import subprocess

import pytest

from ci_kit import consumer_words as cw

ROOT = pathlib.Path(__file__).resolve().parents[1]
DENY = ROOT / "ci" / "consumer-words-found.json"
BASELINE = ROOT / "ci" / "consumer-words-baseline.json"
SEP = ": word sha256:"
LOCKFILES = frozenset({"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock",
                       "poetry.lock", "Cargo.lock", "Gemfile.lock", "composer.lock", "packages.lock.json"})


def counts(root: pathlib.Path, deny: cw.Deny) -> dict[str, dict[str, int]]:
    """{path: {word key: hits}} over every tracked file. A scan that did not finish raises."""
    got = cw.scan(root, deny, ["."], frozenset())
    if got.blind:
        raise AssertionError(f"the scan did not finish looking: {got.blind}")
    out: dict[str, dict[str, int]] = {}
    for f in got.findings:
        if f.startswith("grant "):
            raise AssertionError(f"the deny file's grant is stale: {f}")
        if SEP not in f:
            continue  # addresses are the history scan's (per address), not this gate's
        left, key = f.split(SEP, 1)
        rel = left.rsplit(":", 1)[0]
        if rel.rsplit("/", 1)[-1] in LOCKFILES:
            continue
        out.setdefault(rel, {})
        out[rel][key] = out[rel].get(key, 0) + 1
    return out


def judge(got: dict[str, dict[str, int]], base: dict[str, dict[str, int]]) -> list[str]:
    """Every way `got` differs from the baseline, as a sentence. [] = clean."""
    bad = []
    for rel in sorted(set(got) | set(base)):
        g, b = got.get(rel, {}), base.get(rel, {})
        for k in sorted(set(g) | set(b)):
            n, m = g.get(k, 0), b.get(k, 0)
            if n > m:
                bad.append(f"{rel}: word sha256:{k} x{n} (baseline {m}) -- use a neutral word")
            elif n < m:
                bad.append(f"{rel}: word sha256:{k} x{n} < baseline {m} -- lower ci/consumer-words-baseline.json")
    return bad


def test_the_deny_file_loads_and_is_not_empty():
    deny = cw.load_deny(DENY)
    assert len(deny.denied) + len(deny.exact) >= 20


def test_the_tree_names_no_consumer_word_beyond_the_baseline():
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert judge(counts(ROOT, cw.load_deny(DENY)), base) == []


# ---- MUST FIRE ---------------------------------------------------------------------------------
WORD = "plantedword"  # assembled into the deny file at run time: this module names no real word
DENY_T = cw.Deny(denied=frozenset({cw.sha(WORD)}))
K = cw.sha(WORD)[:12]


def _repo(tmp: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    for rel, text in files.items():
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp)], check=True)
    subprocess.run(["git", "-C", str(tmp), "add", "-A"], check=True)
    return tmp


def test_a_planted_word_in_a_new_file_fires(tmp_path):
    r = _repo(tmp_path, {"a.md": "clean\n", "b.py": f"x = '{WORD}'\n"})
    assert judge(counts(r, DENY_T), {}) == [f"b.py: word sha256:{K} x1 (baseline 0) -- use a neutral word"]


def test_a_baselined_file_may_not_grow(tmp_path):
    r = _repo(tmp_path, {"a.md": f"{WORD}\n{WORD}-thing\n"})
    assert judge(counts(r, DENY_T), {"a.md": {K: 1}}) == [f"a.md: word sha256:{K} x2 (baseline 1) -- use a neutral word"]


def test_a_removed_use_must_lower_the_baseline(tmp_path):
    r = _repo(tmp_path, {"a.md": "clean now\n"})
    assert judge(counts(r, DENY_T), {"a.md": {K: 1}}) == [
        f"a.md: word sha256:{K} x0 < baseline 1 -- lower ci/consumer-words-baseline.json"]


def test_a_matching_tree_is_clean_and_a_name_counts(tmp_path):
    r = _repo(tmp_path, {f"{WORD}/a.md": f"{WORD}\n"})
    got = counts(r, DENY_T)
    assert got == {f"{WORD}/a.md": {K: 2}}  # the path itself is judged too
    assert judge(got, got) == []


def test_a_lockfile_hash_is_not_counted_but_its_manifest_is(tmp_path):
    r = _repo(tmp_path, {"npm/package-lock.json": f'"integrity": "sha512-x{WORD}y"\n',
                         "npm/package.json": f'{{"name": "{WORD}"}}\n'})
    assert counts(r, DENY_T) == {"npm/package.json": {K: 1}}


def test_a_stale_grant_fails_instead_of_being_skipped(tmp_path):
    r = _repo(tmp_path, {"a.md": "clean\n", "sub/b.md": "clean\n"})
    stale = cw.Deny(denied=frozenset({cw.sha(WORD)}), grants={cw.sha(WORD): ("sub",)})
    with pytest.raises(AssertionError, match="grant is stale"):
        counts(r, stale)


def test_a_tree_with_nothing_tracked_is_blind_not_clean(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with pytest.raises(AssertionError, match="did not finish looking"):
        counts(tmp_path, DENY_T)
