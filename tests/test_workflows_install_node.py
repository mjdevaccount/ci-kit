"""Every workflow step that runs node tooling sets up node first, in its own job -- must fire.

The class check behind the review gate's 1.22.2 fix: ANY shipped workflow, ANY job, since a
caller may move any job to a self-hosted pool whose image has no node.
"""
from __future__ import annotations

import pathlib

import pytest
import yaml
from _workflow_node import SETUP_NODE, node_faults, runs_node

WORKFLOWS = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows"


def _workflows() -> dict[str, dict]:
    files = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    assert files, "no workflows found: the check would pass blind"
    return {f.name: yaml.safe_load(f.read_text(encoding="utf-8")) for f in files}


def test_every_shipped_workflow_sets_up_node_before_node_tooling() -> None:
    faults = {name: node_faults(wf) for name, wf in _workflows().items()}
    assert {k: v for k, v in faults.items() if v} == {}


def test_the_check_sees_the_review_gate_install() -> None:
    # proves the shipped pass is not blind: drop setup-node from the real file and it fires
    wf = _workflows()["review-gate.yml"]
    for job in wf["jobs"].values():
        job["steps"] = [s for s in job.get("steps") or [] if not str(s.get("uses", "")).startswith(SETUP_NODE)]
    assert node_faults(wf)


def test_a_kit_script_that_runs_node_is_node_tooling() -> None:
    # 1.105.0: the CLI install moved into ci_kit/claude_code_install.sh (`npm ci` inside); the
    # step text alone no longer names npm, so the check follows the script it runs
    assert runs_node('bash "$KIT/ci_kit/claude_code_install.sh" "$V"')
    assert not runs_node("# bash ci_kit/claude_code_install.sh")


def test_a_named_kit_script_that_is_missing_is_not_clean() -> None:
    with pytest.raises(OSError):
        runs_node("bash ci_kit/no_such_script.sh")


def _early(run: str) -> dict:
    return {"jobs": {"j": {"steps": [{"name": "early", "run": run}, {"uses": SETUP_NODE + "v7"}]}}}


def test_fires_on_each_node_tool_spelling() -> None:
    for run in ("npm ci", "x && npx foo", "/usr/bin/node -v", "echo $(node -v)", "pnpm i", "yarn",
                "corepack enable", "set -e; npm test", "a|npm run x", "npm"):
        assert node_faults(_early(run)) == ["j: step 0 (early)"], run


def test_ignores_comments_and_lookalikes() -> None:
    for run in ("# npm is installed below", "  # node later", "echo node-version", "npmrc=1",
                "nodejs_dir=x", "echo yarnball", "echo npmrc; true"):
        assert node_faults(_early(run)) == [], run


def test_setup_node_covers_only_its_own_job() -> None:
    wf = {"jobs": {"a": {"steps": [{"uses": SETUP_NODE + "v7"}]},
                   "b": {"steps": [{"name": "install", "run": "npm install -g x"}]}}}
    assert node_faults(wf) == ["b: step 0 (install)"]


@pytest.mark.parametrize("uses", ["./.github/actions/setup-tools", "mjdevaccount/ci-kit/.github/actions/setup-tools@v1"])
def test_setup_tools_counts_only_when_it_is_asked_for_node(uses: str) -> None:
    def wf(**step: object) -> dict:
        return {"jobs": {"j": {"steps": [{"uses": uses, **step}, {"name": "install", "run": "npm ci"}]}}}
    assert node_faults(wf(**{"with": {"node-major": "26"}})) == []
    for uv_only in ({}, {"with": {"python-version": "3.14"}}, {"with": {"node-major": ""}}):
        assert node_faults(wf(**uv_only)) == ["j: step 1 (install)"], uv_only


def test_another_owners_setup_tools_is_not_ours() -> None:
    wf = {"jobs": {"j": {"steps": [{"uses": "x/y/.github/actions/setup-tools@v1", "with": {"node-major": "26"}},
                                   {"name": "install", "run": "npm ci"}]}}}
    assert node_faults(wf) == ["j: step 1 (install)"]
