"""ci-attest-verify (ci_kit/attest_verify.py): a uv.lock's git pins are releases their producer
attested, built from the locked commit. Verified = 0, a failed pin = 1, could not look = 2, over
the fake gh the selftest uses (ci_kit/attest_verify_selftest.py)."""
from __future__ import annotations

import io

import pytest

from ci_kit import attest_verify as av
from ci_kit import attest_verify_selftest as st


@pytest.fixture(autouse=True)
def _local_output(monkeypatch) -> None:
    # the assertions read the local spelling (verified / predates / FAILED), not Actions' annotations
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


def test_the_selftest_passes() -> None:
    assert st.selftest() == []
    assert av.main(["--selftest"]) == 0


def test_every_distinct_tag_and_commit_is_verified_once_with_the_locked_commit() -> None:
    w = st.FakeGh()
    out = io.StringIO()
    assert st.run(w, out=out) == 0
    verifies = [c for c in w.calls if c[:3] == ["gh", "attestation", "verify"]]
    assert len(verifies) == 3  # alpha's wheel + sdist (alpha and beta share the tag), third's wheel
    for c in verifies:
        assert c[c.index("--source-digest") + 1] in ("aaaa1111", "cccc3333")
        assert c[c.index("--signer-workflow") + 1] == st.WORKFLOW
    assert "someone/else" not in str(w.calls)  # another repository's pin is not this run's
    assert "pins=2 verified=2" in out.getvalue()


def test_pins_from_lock_groups_packages_by_tag_and_commit() -> None:
    pins = av.pins_from_lock(st.LOCK, st.REPO)
    assert [(p.tag, p.commit, p.packages) for p in pins] == [
        ("alpha-v0.2.0", "aaaa1111", ("alpha", "beta")), ("third-v1.0.0", "cccc3333", ("third",))]
    assert av.pins_from_lock(st.LOCK, "EXAMPLE-USER/Kit") == pins  # GitHub names fold case


@pytest.mark.parametrize("plant", [
    lambda w: w.releases["third-v1.0.0"]["assets"].__setitem__("third-1.0.0-py3-none-any.whl", b"tampered"),
    lambda w: w.releases["alpha-v0.2.0"]["assets"].__setitem__("alpha-0.2.0.tar.gz", b"tampered"),
    lambda w: w.attested.discard((b"wheel-c", "third-v1.0.0", "cccc3333")),  # released, never attested
    lambda w: w.releases.pop("third-v1.0.0"),  # the tag has no release at all
    lambda w: w.releases["third-v1.0.0"].__setitem__("assets", {}),  # a release with no artifact
], ids=["wheel-swapped", "sdist-swapped", "never-attested", "no-release", "no-artifacts"])
def test_an_unverifiable_pin_fails_must_fire(plant) -> None:
    w = st.FakeGh()
    plant(w)
    out = io.StringIO()
    assert st.run(w, out=out) == 1
    assert "FAILED    " in out.getvalue() and "failed=1" in out.getvalue()


def test_a_tag_moved_to_another_commit_fails_must_fire() -> None:
    # the lock installs commit dddd: the release was attested from cccc -- --source-digest refuses it
    assert st.run(st.FakeGh(), lock=st.LOCK.replace("third-v1.0.0#cccc3333", "third-v1.0.0#dddd4444")) == 1


def test_a_release_built_by_another_workflow_fails_must_fire() -> None:
    assert st.run(st.FakeGh(), extra=["--signer-workflow", "example-user/kit/.github/workflows/other.yml"]) == 1


def test_since_reports_an_older_unattested_release_and_still_fails_a_newer_one() -> None:
    w = st.FakeGh()
    w.attested.clear()
    out = io.StringIO()
    # alpha published 12-03 (before), third 12-04 (after): alpha predates, third fails
    assert st.run(w, extra=["--since", "2026-12-03T12:00:00Z"], out=out) == 1
    text = out.getvalue()
    assert "predates  alpha-v0.2.0" in text and "FAILED    third-v1.0.0" in text
    assert st.run(w, extra=["--since", "2026-12-05T00:00:00Z"]) == 0  # both predate
    # a VERIFIED old release still reads verified: --since only excuses a missing attestation
    out = io.StringIO()
    assert st.run(st.FakeGh(), extra=["--since", "2026-12-05T00:00:00Z"], out=out) == 0
    assert "verified=2 predate=0" in out.getvalue()


@pytest.mark.parametrize("case", [
    {"fail": "gh release view"}, {"fail": "gh release download"},
    {"lock": "not = [toml"}, {"lock": st.LOCK.replace("example-user/kit", "nobody/nothing")},
    {"lock": st.LOCK.replace("&tag=third-v1.0.0#cccc3333", "&rev=cccc3333")},
    {"extra": ["--since", "2026-12-03"]},  # no timezone
    {"extra": ["--since", "not-a-date"]},
], ids=["view-failed", "download-failed", "not-toml", "nothing-pinned", "rev-pin", "naive-since", "bad-since"])
def test_could_not_look_is_2(case: dict) -> None:
    w = st.FakeGh()
    w.fail = case.get("fail", "")
    assert st.run(w, lock=case.get("lock", st.LOCK), extra=case.get("extra")) == 2


def test_a_missing_lock_and_a_missing_repo_are_2(tmp_path) -> None:
    assert av.main(["--lock", str(tmp_path / "nope.lock"), "--repo", st.REPO], run=st.FakeGh()) == 2
    assert av.main(["--lock", str(tmp_path / "nope.lock")], run=st.FakeGh()) == 2


def test_no_gh_on_path_is_2(monkeypatch, tmp_path) -> None:
    (tmp_path / "uv.lock").write_text(st.LOCK, encoding="utf-8")
    monkeypatch.setattr(av.shutil, "which", lambda _: None)
    assert av.main(["--lock", str(tmp_path / "uv.lock"), "--repo", st.REPO]) == 2
