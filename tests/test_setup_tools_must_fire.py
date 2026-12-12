"""`.github/actions/setup-tools`: uv and Node with a deadline, both directions (v1.119.0).

The scripts' own behaviour against a trickling server is tests/test_{uv,node}_prefetch_must_fire.py;
here: the action runs them from the kit root, in order, before the actions that read the cache; its
pins are the kit's; a stall in it is MACHINERY; and ci-setup-uv accepts a repo that uses only it.
"""
from __future__ import annotations

import os
import pathlib
import subprocess

import pytest
import yaml
from _supervisor_sh import bash_path

from ci_kit import redclass, setup_uv

ROOT = pathlib.Path(__file__).resolve().parent.parent
ACTION = ROOT / ".github" / "actions" / "setup-tools" / "action.yml"
DOC = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
PRE, UV, NODE = DOC["runs"]["steps"]


def _review_node() -> dict:
    wf = yaml.safe_load((ROOT / ".github/workflows/review-gate.yml").read_text(encoding="utf-8"))
    return next(s for s in wf["jobs"]["review"]["steps"] if str(s.get("uses", "")).startswith("actions/setup-node@"))


def test_the_prefetch_runs_before_both_actions_with_the_kits_pins() -> None:
    root = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    kit_uv = setup_uv.uv_steps(root)[0]
    assert UV["uses"] == kit_uv["uses"] and UV["with"]["version"] == kit_uv["with"]["version"]
    assert NODE["uses"] == _review_node()["uses"]
    assert NODE["if"] == "inputs.node-major != ''"
    # the major the prefetch caches is the one setup-node looks up
    assert PRE["env"]["CI_KIT_NODE_MAJOR"] == NODE["with"]["node-version"] == "${{ inputs.node-major }}"
    # the healthy path looks the same strict or not, so the link from input to script is pinned here
    assert DOC["inputs"]["strict"]["default"] == "true"
    assert PRE["env"]["CI_KIT_PREFETCH_STRICT"] == "${{ inputs.strict == 'true' && '1' || '' }}"


def _run(tmp: pathlib.Path, **env: str) -> subprocess.CompletedProcess:
    """The action's SHIPPED run text, in a kit whose two scripts only record how they were called."""
    here = tmp / "kit" / ".github" / "actions" / "setup-tools"
    here.mkdir(parents=True)
    (tmp / "kit" / "ci_kit").mkdir()
    for name in ("uv", "node"):
        rc = env.pop(f"{name}_rc", "0")
        (tmp / "kit" / "ci_kit" / f"{name}_prefetch.sh").write_text(
            f'echo "{name} strict=$CI_KIT_PREFETCH_STRICT major=$CI_KIT_NODE_MAJOR"\nexit {rc}\n',
            encoding="utf-8", newline="\n")
    e = {**os.environ, "GITHUB_ACTION_PATH": here.as_posix(), "CI_KIT_PREFETCH_STRICT": "1",
         "CI_KIT_NODE_MAJOR": "", **env}
    return subprocess.run([bash_path(), "-c", PRE["run"]], env=e, capture_output=True, text=True, timeout=60)


def test_uv_then_node_from_the_kit_root(tmp_path) -> None:
    r = _run(tmp_path, CI_KIT_NODE_MAJOR="26")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["uv strict=1 major=26", "node strict=1 major=26"]


def test_no_node_major_fetches_no_node(tmp_path) -> None:
    r = _run(tmp_path)
    assert r.returncode == 0 and r.stdout.splitlines() == ["uv strict=1 major="], r.stdout + r.stderr


@pytest.mark.parametrize(("bad", "ran"), [("uv_rc", 1), ("node_rc", 2)])
def test_a_prefetch_that_gives_up_ends_the_step(tmp_path, bad, ran) -> None:
    r = _run(tmp_path, CI_KIT_NODE_MAJOR="26", **{bad: "1"})
    assert r.returncode == 1 and len(r.stdout.splitlines()) == ran, r.stdout


def test_the_scripts_it_names_exist() -> None:
    for n in ("uv", "node"):
        assert (ROOT / "ci_kit" / f"{n}_prefetch.sh").is_file() and f"ci_kit/{n}_prefetch.sh" in PRE["run"]


@pytest.mark.parametrize("step", ["setup: uv + node, stall-bounded", "Post setup: uv + node, stall-bounded",
                                  "Run mjdevaccount/ci-kit/.github/actions/setup-tools@v1"])
def test_a_stall_in_it_is_machinery_and_a_bad_checksum_is_not(step) -> None:
    job = {"name": "build", "conclusion": "failure",
           "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": step, "conclusion": "failure"}]}
    stall = "gave up after 3 attempt(s) -- setup stalled on the network -- infrastructure, not this PR"
    assert redclass.job_class(job, log_tail=stall)[0] == redclass.MACHINERY
    assert redclass.job_class(job, log_tail="uv.tar.gz sha256 x is not the release's 'y'")[0] == redclass.JUDGMENT


def _doc(uses: str) -> dict:
    return {"jobs": {"a": {"steps": [{"uses": uses}]}}}


def test_ci_setup_uv_sees_the_action_and_asks_it_for_no_pin() -> None:
    assert setup_uv.faults({"ci.yml": ("", _doc("mjdevaccount/ci-kit/.github/actions/setup-tools@v1"))}) == ([], 1)


@pytest.mark.parametrize("other", ["mjdevaccount/ci-kit/.github/actions/pr-token@v1",
                                   "x/y/.github/actions/setup-tools@v1", "./.github/actions/setup-tools"])
def test_another_action_is_not_a_uv_step_seen(other) -> None:
    assert setup_uv.faults({"ci.yml": ("", _doc(other))}) == ([], 0)
