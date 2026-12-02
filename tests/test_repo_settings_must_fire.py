"""ci-repo-settings-audit (ci_kit/repo_settings.py): an account's repository security settings
held to live. Bad = 1, good = 0, could not look = 2, over the fake GitHub the selftest uses
(ci_kit/repo_settings_selftest.py)."""
from __future__ import annotations

import copy

import pytest

from ci_kit import repo_settings as rs
from ci_kit import repo_settings_selftest as st
from ci_kit.github_apps import HTTPStatus


def _m(**repos: dict) -> dict:
    m = copy.deepcopy(st.SELFTEST_MANIFEST)
    m["repos"].update(repos)
    return m


def test_the_selftest_passes() -> None:
    assert st.selftest() == []
    assert rs.main(["--selftest"]) == 0


def test_the_declared_repositories_are_clean() -> None:
    w = st.FakeGitHub()
    assert st.run(st.SELFTEST_MANIFEST, w) == 0
    # archived old-c is skipped, never read
    assert not [c for c in w.calls if "old-c" in c]


@pytest.mark.parametrize("plant", [
    lambda w: w.flags.__setitem__(("app-b", "vulnerability-alerts"), False),
    lambda w: w.flags.__setitem__(("lib-a", "immutable-releases"), {"enabled": False}),
    lambda w: w.flags.__setitem__(("lib-a", "private-vulnerability-reporting"), {"enabled": False}),
    lambda w: w.flags.__setitem__(("lib-a", "automated-security-fixes"), {"enabled": True, "paused": False}),
    lambda w: w.flags.__setitem__(("lib-a", "code-scanning/default-setup"), {"state": "not-configured"}),
    lambda w: w.flags.__setitem__(("lib-a", "code-scanning/default-setup"),
                                  {"state": "configured", "languages": ["python"]}),
    lambda w: w.repos["lib-a"]["security_and_analysis"].__setitem__(
        "secret_scanning_push_protection", {"status": "disabled"}),
    lambda w: w.repos["app-b"].__setitem__("visibility", "public"),
], ids=["alerts-off", "immutable-off", "pvr-off", "dependabot-prs-on", "codeql-off", "codeql-language-dropped",
        "push-protection-off", "flipped-public"])
def test_a_setting_changed_by_hand_is_drift_must_fire(plant) -> None:
    w = st.FakeGitHub()
    plant(w)
    assert st.run(st.SELFTEST_MANIFEST, w) == 1


def test_a_new_repository_nobody_declared_is_drift_must_fire() -> None:
    w = st.FakeGitHub()
    w.repos["new-d"] = {"name": "new-d", "owner": {"login": "example-user"}, "visibility": "private"}
    assert st.run(st.SELFTEST_MANIFEST, w) == 1


def test_a_declared_repository_gone_or_archived_is_drift_must_fire() -> None:
    assert st.run(_m(**{"old-c": {"visibility": "private"}}), st.FakeGitHub()) == 1
    assert st.run(_m(**{"gone-e": {"visibility": "private"}}), st.FakeGitHub()) == 1


def test_public_repos_block_follows_the_DECLARED_visibility() -> None:
    m = copy.deepcopy(st.SELFTEST_MANIFEST)
    m["public_repos"]["secret_scanning_validity_checks"] = True  # off on lib-a live
    assert st.run(m, st.FakeGitHub()) == 1  # applied to lib-a (public) ...
    m["repos"]["lib-a"]["secret_scanning_validity_checks"] = False
    assert st.run(m, st.FakeGitHub()) == 0  # ... a repository's own key wins; app-b (private) never read it


def test_a_read_that_fails_is_blind_and_does_not_hide_other_drift() -> None:
    w = st.FakeGitHub()
    w.fail = "/repos/example-user/lib-a/immutable-releases"
    w.flags[("app-b", "vulnerability-alerts")] = False
    assert st.run(st.SELFTEST_MANIFEST, w) == 2


def test_secret_scanning_declared_on_a_private_repo_without_ghas_is_blind() -> None:
    # GitHub answers security_and_analysis: null there: unreadable, never silently "off"
    assert st.run(_m(**{"app-b": {"visibility": "private", "secret_scanning": True}}), st.FakeGitHub()) == 2


def test_an_owner_token_falls_back_to_the_owner_list() -> None:
    w = st.FakeGitHub()
    inner = w.__call__

    def call(method: str, path: str, bearer: str, body: dict | None = None) -> object:
        if path.startswith("/installation/repositories"):
            raise HTTPStatus("GET: HTTP 403", 403)
        if path.startswith("/user/repos"):
            return [] if not path.endswith("&page=1") else \
                [{k: v for k, v in r.items() if k != "security_and_analysis"} for r in w.repos.values()]
        return inner(method, path, bearer, body)

    assert st.run(st.SELFTEST_MANIFEST, call) == 0


def test_a_list_holding_none_of_the_owners_repositories_is_blind() -> None:
    m = copy.deepcopy(st.SELFTEST_MANIFEST)
    m["owner"] = "someone-else"
    assert st.run(m, st.FakeGitHub()) == 2


def test_no_token_is_blind(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import json
    p = tmp_path / "m.json"
    p.write_text(json.dumps(st.SELFTEST_MANIFEST), encoding="utf-8")
    for v in ("GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(v, raising=False)
    assert rs.main(["--manifest", str(p)], call=st.FakeGitHub()) == 2


@pytest.mark.parametrize("bad", [
    {"repos": {"a": {"visibility": "public"}}},                                  # no owner
    {"owner": "o", "repos": {}},                                                  # empty repos
    {"owner": "o", "repos": {"a": {}}},                                           # no visibility
    {"owner": "o", "repos": {"a": {"visibility": "secret"}}},                     # bad visibility
    {"owner": "o", "repos": {"a": {"visibility": "public", "secret_scaning": True}}},  # typo
    {"owner": "o", "repos": {"a": {"visibility": "public", "vulnerability_alerts": "yes"}}},
    {"owner": "o", "repos": {"a": {"visibility": "public", "code_scanning": []}}},
    {"owner": "o", "every_repo": {"visibility": "public"}, "repos": {"a": {"visibility": "public"}}},
    {"owner": "o", "repos": {"a": {"visibility": "public"}, "A": {"visibility": "public"}}},
    {"owner": "o", "extra": 1, "repos": {"a": {"visibility": "public"}}},
], ids=["no-owner", "empty", "no-visibility", "bad-visibility", "typo", "not-bool", "empty-langs",
        "shared-visibility", "twice", "top-typo"])
def test_an_invalid_manifest_is_1_under_validate_and_2_under_audit_must_fire(bad: dict) -> None:
    assert st.run(bad, st.FakeGitHub(), ["--validate"]) == 1
    assert st.run(bad, st.FakeGitHub()) == 2


def test_validate_reads_no_network() -> None:
    w = st.FakeGitHub()
    assert st.run(st.SELFTEST_MANIFEST, w, ["--validate"]) == 0
    assert w.calls == []


def test_an_unreadable_manifest_is_2(tmp_path) -> None:
    assert rs.main(["--manifest", str(tmp_path / "missing.yml"), "--validate"]) == 2
