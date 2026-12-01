"""ci-changelog-shipped: a line a PR adds under an already-tagged version -> 1, under [Unreleased] or
an untagged release -> 0, a checkout that cannot see the merge base or any tag -> 2. Driven as a
caller runs it, in a real git repo with a PR branch off main."""
from __future__ import annotations

from conftest import git, run_tool, write

from ci_kit import changelog_shipped as cs

LOG = "CHANGELOG.md"


def _pr(new_repo, base: str, head: str, *, tag: str | None = "v1.1.0"):
    r = new_repo()
    write(r / LOG, base)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    if tag:
        git(r, "tag", tag)
    git(r, "checkout", "-qb", "pr")
    write(r / LOG, head)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "pr")
    return r


def _run(repo):
    return run_tool("changelog_shipped", repo, "--base-ref", "main")


def test_a_line_filed_under_a_tagged_release_fires(new_repo) -> None:
    r = _run(_pr(new_repo, cs.SELFTEST_OLD, cs.SELFTEST_MISFILED))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "CHANGELOG.md:9 [1.1.0] - new thing" in r.stdout


def test_a_line_under_unreleased_passes(new_repo) -> None:
    r = _run(_pr(new_repo, cs.SELFTEST_OLD, cs.SELFTEST_GOOD))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "none under a tagged version" in r.stdout


def test_the_release_pr_itself_passes(new_repo) -> None:
    r = _run(_pr(new_repo, cs.SELFTEST_GOOD, cs.SELFTEST_RELEASE))
    assert r.returncode == 0, r.stdout + r.stderr


def test_no_tags_at_all_is_blind_not_green(new_repo) -> None:
    r = _run(_pr(new_repo, cs.SELFTEST_OLD, cs.SELFTEST_MISFILED, tag=None))
    assert r.returncode == 2, r.stdout + r.stderr
    assert "DID NOT FINISH LOOKING" in r.stderr


def test_no_changelog_is_clean(new_repo) -> None:
    r = new_repo()
    write(r / "README.md", "x\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    assert _run(r).returncode == 0


def test_the_selftest_passes() -> None:
    assert cs.selftest() == []


def test_a_release_pr_updating_link_references_passes(new_repo) -> None:
    r = _run(_pr(new_repo, cs.SELFTEST_LINKS_OLD, cs.SELFTEST_LINKS_RELEASE))
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_v_prefixed_heading_is_its_own_tag(new_repo) -> None:
    old = cs.SELFTEST_OLD.replace("[1.1.0]", "[v1.1.0]")
    new = cs.SELFTEST_MISFILED.replace("[1.1.0]", "[v1.1.0]")
    r = _run(_pr(new_repo, old, new))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "[v1.1.0] - new thing" in r.stdout


def test_an_unbracketed_version_heading_fires(new_repo) -> None:
    r = _run(_pr(new_repo, cs.SELFTEST_BARE_OLD, cs.SELFTEST_BARE_MISFILED))
    assert r.returncode == 1, r.stdout + r.stderr


def test_an_explicit_path_that_does_not_exist_is_blind(new_repo) -> None:
    r = _pr(new_repo, cs.SELFTEST_OLD, cs.SELFTEST_GOOD)
    res = run_tool("changelog_shipped", r, "--base-ref", "main", "--path", "docs/CHANGELOG.md")
    assert res.returncode == 2, res.stdout + res.stderr
    assert "DID NOT FINISH LOOKING" in res.stderr
