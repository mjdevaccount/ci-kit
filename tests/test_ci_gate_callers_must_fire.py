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
