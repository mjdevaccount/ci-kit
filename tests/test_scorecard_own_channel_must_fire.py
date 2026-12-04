"""scorecard.yml's `own-channel` step: the jq filter that drops Pinned-Dependencies results for the
kit's own release channel (`<owner>/ci-kit@v1`, `<owner>/ci-kit/.github/workflows/x.yml@v1`) before the
SARIF upload, so code scanning stops opening an alert for every caller step that follows `v1` on
purpose (the header of .github/workflows/scorecard.yml says why dismissing them did not hold).

The test runs the workflow's OWN `run:` script under bash with the step's env, on SARIF in the shape
Scorecard writes (three runs, one location per result, the flagged ref in `region.snippet.text`).
A filter only ever seen dropping might be dropping everything: each direction is proven, and the
look-alikes (another repo with the same prefix, a non-major tag, another rule) must stay."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml
from _supervisor_sh import bash_path

ROOT = pathlib.Path(__file__).resolve().parent.parent
OWN = "example-owner/ci-kit"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None and not os.environ.get("CI"),
    reason="jq not on PATH (workstation; in CI a missing jq FAILS, it does not skip)",
)


def _step() -> dict:
    wf = yaml.safe_load((ROOT / ".github/workflows/scorecard.yml").read_text(encoding="utf-8"))
    steps = [s for s in wf["jobs"]["analysis"]["steps"] if s.get("id") == "own-channel"]
    assert len(steps) == 1, "scorecard.yml has no single `own-channel` step: the filter is gone"
    return steps[0]


def _result(rule: str, snippet: str | None, uri: str = ".github/workflows/ci.yml", line: int = 7) -> dict:
    region: dict = {"startLine": line, "endLine": line}
    if snippet is not None:
        region["snippet"] = {"text": snippet}
    return {
        "ruleId": rule,
        "message": {"text": "score is 5: third-party GitHubAction not pinned by hash"},
        "locations": [{"physicalLocation": {"region": region, "artifactLocation": {"uri": uri}}}],
    }


def _sarif(local: list[dict]) -> dict:
    run = lambda cat, results: {"automationDetails": {"id": f"supply-chain/{cat}/x"}, "tool": {}, "results": results}  # noqa: E731
    return {
        "version": "2.1.0",
        "runs": [
            run("branch-protection", [_result("BranchProtectionID", None)]),
            run("local", local),
            run("online-scm", [_result("CodeReviewID", None)]),
        ],
    }


DROP = [
    f"{OWN}@v1",
    f"{OWN}/.github/workflows/scorecard.yml@v1",
    f"{OWN}/.github/workflows/dup-code.yml@v12",
]
KEEP_PINNED = [
    "actions/checkout@v4",  # third-party, unpinned: the alert the check exists for
    f"{OWN}@main",  # own repo, a moving BRANCH: not the release channel
    f"{OWN}@v1.2.3",  # own repo, a full tag: not the major channel
    f"{OWN}-evil@v1",  # a look-alike repository sharing the prefix
    f"{OWN}x/thing.yml@v1",
    f"other/{OWN}@v1",
    f"{OWN}@v1 trailing",
    "",
]


def _run(tmp: pathlib.Path, sarif: dict | str, own: str = OWN) -> tuple[subprocess.CompletedProcess, pathlib.Path]:
    step = _step()
    src = tmp / "scorecard.sarif"
    src.write_text(sarif if isinstance(sarif, str) else json.dumps(sarif), encoding="utf-8")
    out, summary = tmp / "out.txt", tmp / "summary.md"
    out.touch()
    summary.touch()
    env = {**os.environ, "RESULTS": "scorecard.sarif", "OWN": own, "GITHUB_OUTPUT": out.name, "GITHUB_STEP_SUMMARY": summary.name}
    proc = subprocess.run([bash_path(), "-c", step["run"]], cwd=tmp, env=env, capture_output=True, text=True)
    return proc, tmp


def _uploaded(tmp: pathlib.Path) -> list[tuple[str, str]]:
    line = (tmp / "out.txt").read_text(encoding="utf-8").strip()
    assert line.startswith("sarif="), f"no sarif output: {line!r}"
    doc = json.loads((tmp / line.removeprefix("sarif=")).read_text(encoding="utf-8"))
    assert len(doc["runs"]) == 3, "a run vanished: code scanning would read a missing category as no analysis"
    return [
        (r["ruleId"], r["locations"][0]["physicalLocation"]["region"].get("snippet", {}).get("text", ""))
        for run in doc["runs"]
        for r in run["results"]
    ]


def test_drops_exactly_the_own_major_channel(tmp_path: pathlib.Path) -> None:
    local = [_result("PinnedDependenciesID", s, line=i) for i, s in enumerate(DROP + KEEP_PINNED)]
    local.append(_result("PinnedDependenciesID", None, line=99))  # no snippet: cannot be judged own, stays
    local.append(_result("SASTID", f"{OWN}@v1"))  # another rule is never touched
    proc, tmp = _run(tmp_path, _sarif(local))
    assert proc.returncode == 0, proc.stderr
    kept = _uploaded(tmp)
    assert not [s for rule, s in kept if rule == "PinnedDependenciesID" and s in DROP], kept
    pinned = [s for rule, s in kept if rule == "PinnedDependenciesID"]
    assert pinned == KEEP_PINNED + [""], pinned
    assert ("SASTID", f"{OWN}@v1") in kept
    assert {r for r, _ in kept} >= {"BranchProtectionID", "CodeReviewID"}
    summary = (tmp / "summary.md").read_text(encoding="utf-8")
    assert f"{len(DROP)} dropped" in summary
    for s in DROP:
        assert s in summary, f"a dropped ref is not named in the job summary: {s}"


def test_empty_channel_keeps_everything(tmp_path: pathlib.Path) -> None:
    local = [_result("PinnedDependenciesID", s) for s in DROP]
    proc, tmp = _run(tmp_path, _sarif(local), own="")
    assert proc.returncode == 0, proc.stderr
    assert [s for r, s in _uploaded(tmp) if r == "PinnedDependenciesID"] == DROP


def test_a_result_with_any_foreign_location_stays(tmp_path: pathlib.Path) -> None:
    mixed = _result("PinnedDependenciesID", f"{OWN}@v1")
    mixed["locations"] += _result("PinnedDependenciesID", "actions/checkout@v4")["locations"]
    proc, tmp = _run(tmp_path, _sarif([mixed]))
    assert proc.returncode == 0, proc.stderr
    assert [r for r, _ in _uploaded(tmp)].count("PinnedDependenciesID") == 1


@pytest.mark.parametrize("bad", ["not json", json.dumps({"version": "2.1.0"})])
def test_unreadable_sarif_fails_the_step(tmp_path: pathlib.Path, bad: str) -> None:
    proc, tmp = _run(tmp_path, bad)
    assert proc.returncode != 0, "an unreadable SARIF passed: the upload would get nothing, silently"
    assert (tmp / "out.txt").read_text(encoding="utf-8") == "", "a failed filter still named a file to upload"


def test_the_workflow_wires_the_filter_into_the_upload() -> None:
    """The script can pass while the workflow bypasses it: the upload must read the step's output,
    the step its env from the inputs, and the default channel must be the kit's own repository."""
    wf = yaml.safe_load((ROOT / ".github/workflows/scorecard.yml").read_text(encoding="utf-8"))
    # PyYAML reads the bare `on:` key as True
    inputs = (wf.get("on") or wf[True])["workflow_call"]["inputs"]
    assert inputs["own-channel"]["default"] == "mjdevaccount/ci-kit"
    assert _step()["env"] == {"RESULTS": "${{ inputs.results-file }}", "OWN": "${{ inputs.own-channel }}"}
    steps = wf["jobs"]["analysis"]["steps"]
    names = [str(s.get("uses", s.get("id", ""))) for s in steps]
    upload = [s for s in steps if str(s.get("uses", "")).startswith("github/codeql-action/upload-sarif@")]
    assert len(upload) == 1, names
    assert upload[0]["with"]["sarif_file"] == "${{ steps.own-channel.outputs.sarif }}", "the unfiltered SARIF is uploaded"
    assert steps.index(_step()) < steps.index(upload[0]), "the filter runs after the upload"
