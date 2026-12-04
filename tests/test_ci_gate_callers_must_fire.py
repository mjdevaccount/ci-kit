"""ci-gate-lint caller-perms must fire: a pr-autoupdate caller without `actions: read` -> 1, with it -> 0.

The case that motivated it is the caller block every consumer copied from the reusable's header
until v1.63.0 (contents, pull-requests, checks, statuses -- no actions). A called workflow can only
narrow the caller's GITHUB_TOKEN, so the heal's `actions/runs/{id}/jobs` read was refused
("Resource not accessible by integration") and a consumer's pass ended exit 2 (2026-11-28).
"""
from __future__ import annotations

import pathlib
import subprocess

import pytest

from ci_kit import ci_gate

COPIED = """
on: {push: {branches: [main]}, workflow_dispatch: {}}
permissions:
  contents: read
  pull-requests: read
  checks: read
  statuses: read
jobs:
  update:
    uses: mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1
    secrets: {token: x}
  heal:
    needs: update
    permissions: {contents: read, pull-requests: read, actions: read}
    uses: mjdevaccount/ci-kit/.github/workflows/pr-heal.yml@v1
"""
FIXED = COPIED.replace("  statuses: read\njobs:", "  statuses: read\n  actions: read\njobs:")


def _repo(tmp_path: pathlib.Path, text: str, *, git: bool = False) -> pathlib.Path:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "pr-autoupdate.yml").write_text(text, encoding="utf-8")
    if git:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    return tmp_path


def _one(root: pathlib.Path, *extra: str) -> int:
    return ci_gate.main(["--root", str(root), "--callers", "--workflow", ".github/workflows/pr-autoupdate.yml", *extra])


def test_the_copied_block_fails_naming_actions_read(tmp_path, capsys) -> None:
    assert FIXED != COPIED
    assert _one(_repo(tmp_path, COPIED)) == 1
    out = capsys.readouterr().out
    assert "caller-perms" in out and "`update`" in out and "actions: read" in out
    assert "`heal`" not in out  # another reusable's job is not this rule's subject


def test_the_fixed_block_passes(tmp_path, capsys) -> None:
    assert _one(_repo(tmp_path, FIXED)) == 0
    assert "ci-gate-lint: OK" in capsys.readouterr().out


@pytest.mark.parametrize(("old", "new"), [
    ("    secrets: {token: x}", "    permissions: {contents: read, checks: read}\n    secrets: {token: x}"),  # job block wins
    ("permissions:\n  contents: read\n  pull-requests: read\n  checks: read\n  statuses: read\n  actions: read\n", ""),
    ("  actions: read\njobs:", "  actions: none\njobs:"),
])
def test_each_way_to_lose_the_grant_fails(tmp_path, capsys, old, new) -> None:
    assert old in FIXED
    assert _one(_repo(tmp_path, FIXED.replace(old, new))) == 1
    assert "caller-perms" in capsys.readouterr().out


@pytest.mark.parametrize(("old", "new"), [
    ("  actions: read\njobs:", "  actions: write\njobs:"),
    ("permissions:\n  contents: read\n  pull-requests: read\n  checks: read\n  statuses: read\n  actions: read\n",
     "permissions: read-all\n"),
])
def test_a_wider_grant_passes(tmp_path, old, new) -> None:
    assert old in FIXED
    assert _one(_repo(tmp_path, FIXED.replace(old, new))) == 0


def test_callers_mode_reads_every_tracked_workflow(tmp_path, capsys) -> None:
    root = _repo(tmp_path, COPIED, git=True)
    assert ci_gate.main(["--root", str(root), "--callers"]) == 1
    out = capsys.readouterr().out
    assert "pr-autoupdate.yml: caller-perms" in out
    assert "no-aggregate" not in out  # --callers runs the caller rule only (heal needs update)


def test_callers_mode_with_nothing_tracked_could_not_look(tmp_path) -> None:
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with pytest.raises(SystemExit) as e:
        ci_gate.main(["--root", str(tmp_path), "--callers"])
    assert e.value.code == 2


def test_the_default_mode_applies_it_too(tmp_path, capsys) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(COPIED.replace("  heal:\n    needs: update\n", "  heal:\n"), encoding="utf-8")
    assert ci_gate.main(["--root", str(tmp_path)]) == 1
    assert "caller-perms" in capsys.readouterr().out


def test_the_selftest_passes() -> None:
    assert ci_gate.selftest() == []


WF = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows"


def _reusables() -> dict[str, dict]:
    import yaml
    out = {}
    for p in sorted(WF.glob("*.yml")):
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        on = doc.get("on", doc.get(True))  # PyYAML reads a bare `on` key as True
        if isinstance(on, dict) and "workflow_call" in on:
            out[p.name] = doc
    return out


def test_caller_reads_is_every_reusables_own_block() -> None:
    # the table is a COPY of each reusable's permissions; a read added to one and not here is this bug again
    got = {name: ci_gate.required_by(doc) for name, doc in _reusables().items()}
    assert got, "no reusable found: the pin read nothing"
    assert {k: dict(sorted(v.items())) for k, v in ci_gate.CALLER_READS.items()} == got


def test_the_owner_is_case_folded_and_a_write_need_is_not_met_by_read(tmp_path, capsys) -> None:
    text = FIXED.replace("mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1",
                         "MjDevAccount/ci-kit/.github/workflows/version-tag.yml@v1")
    assert _one(_repo(tmp_path, text)) == 1
    out = capsys.readouterr().out
    assert "version-tag.yml" in out and "contents: write" in out and "actions: write" in out


def test_a_null_job_block_grants_nothing(tmp_path, capsys) -> None:
    text = FIXED.replace("    secrets: {token: x}", "    permissions:\n    secrets: {token: x}")
    assert _one(_repo(tmp_path, text)) == 1
    assert "`update`.permissions lacks" in capsys.readouterr().out


# caller-event (v1.99.0): the public consumers' callers kept `pull_request_target` after ci-kit's own
# moved (v1.92.1); GitHub blocks it on a public repo, so every arm ended startup_failure, no job.
PRT = FIXED.replace("on: {push: {branches: [main]}, workflow_dispatch: {}}",
                    "on:\n  push: {branches: [main]}\n  pull_request_target:\n    types: [auto_merge_enabled]\n"
                    "  workflow_dispatch:")
KICK = PRT.replace("  pull_request_target:\n", "  pull_request:\n")


def test_a_pull_request_target_caller_fails_naming_the_event(tmp_path, capsys) -> None:
    assert PRT != FIXED and "pull_request_target" in PRT
    assert _one(_repo(tmp_path, PRT)) == 1
    out = capsys.readouterr().out
    assert "caller-event" in out and "`update`" in out and "pull_request_target" in out
    assert "`heal`" not in out  # pr-heal is not wired to the arm


def test_the_kick_shape_passes(tmp_path, capsys) -> None:
    assert _one(_repo(tmp_path, KICK)) == 0
    assert "ci-gate-lint: OK" in capsys.readouterr().out


def test_ci_kits_own_caller_is_the_kick_shape() -> None:
    """The template the rule points at must itself pass it (and still arm on auto_merge_enabled)."""
    import yaml
    root = pathlib.Path(__file__).resolve().parents[1]
    doc = yaml.safe_load((root / ".github/workflows/pr-autoupdate-self.yml").read_text(encoding="utf-8"))
    assert ci_gate.caller_findings(doc, "self") == []
    assert ci_gate._on(doc)["pull_request"] == {"types": ["auto_merge_enabled"]}
