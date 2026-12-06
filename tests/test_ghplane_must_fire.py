"""Every ghplane detector's selftest runs under pytest: a selftest only a consumer's CI calls is a
guard this repo never fires. Each selftest builds its own fixtures (stubbed `gh` reads), so a
failure here is a rule that stopped firing or started firing on a clean shape."""
from __future__ import annotations

import importlib
import sys

import pytest

MODULES = [
    "ci_kit.ghplane.secret_wiring",
    "ci_kit.ghplane.security_alerts",
    "ci_kit.ghplane.hosted_spend",
    "ci_kit.ghplane.hosted_minutes",
    "ci_kit.ghplane.ci_minutes",
    "ci_kit.ghplane.queue_orphans",
    "ci_kit.ghplane.archived_refs",
    "ci_kit.ghplane.branch_acks",
    "ci_kit.ghplane.branch_landed",
    "ci_kit.ghplane.mergify_shape",
    "ci_kit.ghplane.merge_queue",
    "ci_kit.ghplane.public_leak_tree",
    "ci_kit.ghplane.gh_net",
    "ci_kit.ghplane.registry",
    "ci_kit.ghplane.renovate_liveness",
    "ci_kit.ghplane.pr_token_records",
    "ci_kit.ghplane.pr_token_gate",
    "ci_kit.ghplane.review_gate_auth",
    "ci_kit.ghplane.required_checks",
    "ci_kit.merge_train.watch",
]


@pytest.mark.parametrize("name", MODULES)
def test_selftest_is_clean(name: str, capsys: pytest.CaptureFixture[str]) -> None:
    got = importlib.import_module(name).selftest()
    out = capsys.readouterr().out
    # two shapes in the plane: a list of failure strings, or an exit code with FAIL lines printed
    if isinstance(got, int):
        assert got == 0, out
    else:
        assert got == [], got


def test_ci_minutes_refuses_a_bare_repo_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from ci_kit.ghplane import ci_minutes

    monkeypatch.setattr(sys, "argv", ["ci-gh-minutes", "--repo", "app", "--days", "1"])
    with pytest.raises(SystemExit) as e:
        ci_minutes.main()
    assert e.value.code == 2


def test_hosted_minutes_config_refuses_an_unknown_key() -> None:
    from ci_kit.ghplane.hosted_minutes import Config

    with pytest.raises((ValueError, KeyError, TypeError)):
        Config.from_dict({"owner": "o", "no_such_key": 1})
