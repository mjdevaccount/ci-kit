"""ci-setup-uv must fire (v1.77.0; the v1.70.0 mirror rule and the v1.73.3 pin rule, which tested
only this repo's own files, are now one consumer gate). Driven as a caller runs it: a throwaway
real git repo, the CLI from inside it, the exit code the verdict. Each rule fires on its own
seeded input; a clean tree passes; no step at all, or a file that is not YAML, is 2. Then the gate
runs on THIS repo, and the preset's annotation manager must read every file a pin lives in.
"""
from __future__ import annotations

import json
import pathlib
import re

import pytest
import yaml
from _pylint_repo import run
from conftest import run_tool

from ci_kit.setup_uv import ANNOTATION, uv_steps

ROOT = pathlib.Path(__file__).resolve().parent.parent
PRESET = ROOT / "renovate" / "default.json5"


def _wf(*withs: str) -> str:
    steps = "".join(f"      - uses: astral-sh/setup-uv@v10.4.0\n        with:\n{w}" for w in withs)
    return f"on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n{steps}"


GOOD_W = (f"          download-from-astral-mirror: false\n          {ANNOTATION}\n"
          f"          version: \"0.13.10\"\n")


def _gate(new_repo, files: dict[str, str]):
    _, r = run(new_repo, "setup_uv", {"README.md": "x\n", **files})
    return r


def test_a_pinned_annotated_mirror_off_tree_passes(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": _wf(GOOD_W, GOOD_W),
                         ".github/actions/x/action.yml": "runs:\n  using: composite\n  steps:\n"
                         "    - uses: astral-sh/setup-uv@v10.4.0\n      with:\n" + GOOD_W})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 setup-uv step(s) in 2 file(s)" in r.stdout, r.stdout


def test_an_unpinned_step_fires_all_three_rules(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": _wf("          python-version: \"3.14\"\n")})
    assert r.returncode == 1, r.stdout + r.stderr
    for rule in ("unpinned", "mirror", "unannotated"):
        assert f".github/workflows/ci.yml: {rule} --" in r.stdout, (rule, r.stdout)


@pytest.mark.parametrize("bad", ["latest", ">=0.13", "${{ env.UV }}"])
def test_latest_a_range_or_an_expression_is_not_a_pin(new_repo, bad: str) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": _wf(GOOD_W.replace("0.13.10", bad))})
    assert r.returncode == 1 and "unpinned" in r.stdout, (bad, r.stdout)


def test_the_mirror_alone_fires(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": _wf(GOOD_W.replace("false", "true"))})
    assert r.returncode == 1 and "mirror --" in r.stdout and "unpinned" not in r.stdout, r.stdout


def test_a_pin_without_its_annotation_fires(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": _wf(GOOD_W, GOOD_W.replace(ANNOTATION, "# pinned"))})
    assert r.returncode == 1 and "2 setup-uv step(s) written, 1 `version:` line(s)" in r.stdout, r.stdout


def test_an_anchored_step_reused_by_alias_is_one_pin(new_repo) -> None:
    wf = _wf(GOOD_W).replace("      - uses:", "      - &uv\n        uses:", 1) + "      - *uv\n      - *uv\n"
    r = _gate(new_repo, {".github/workflows/ci.yml": wf})
    assert r.returncode == 0 and "3 setup-uv step(s)" in r.stdout, r.stdout + r.stderr


def test_an_alias_of_an_unpinned_anchor_still_fires(new_repo) -> None:
    wf = _wf("          python-version: \"3.14\"\n").replace("      - uses:", "      - &uv\n        uses:", 1) + "      - *uv\n"
    r = _gate(new_repo, {".github/workflows/ci.yml": wf})
    assert r.returncode == 1 and r.stdout.count("unpinned --") == 2, r.stdout


DIGEST = "astral-sh/setup-uv@2a39bcff78b189a5800d31cfcf0205c7a3e8381e # v10.4.1"


def test_a_digest_pin_with_its_version_comment_passes(new_repo) -> None:
    """Scorecard's PinnedDependencies wants a SHA, and helpers:pinGitHubActionDigests writes
    `@<sha> # vX.Y.Z` (ci-kit#233). The gate reads the `with:` block, never the ref, so the
    digest form is clean -- and still counted as a written step."""
    wf = _wf(GOOD_W, GOOD_W).replace("astral-sh/setup-uv@v10.4.0", DIGEST)
    r = _gate(new_repo, {".github/workflows/ci.yml": wf})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 setup-uv step(s) in 1 file(s)" in r.stdout, r.stdout


def test_a_digest_pinned_step_without_its_annotation_still_fires(new_repo) -> None:
    bare = GOOD_W.replace(f"          {ANNOTATION}" + chr(10), "")
    wf = _wf(GOOD_W, bare).replace("astral-sh/setup-uv@v10.4.0", DIGEST)
    r = _gate(new_repo, {".github/workflows/ci.yml": wf})
    assert r.returncode == 1 and "unannotated -- 2 setup-uv step(s) written, 1" in r.stdout, r.stdout


def test_two_versions_are_a_split(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/a.yml": _wf(GOOD_W),
                         ".github/workflows/b.yml": _wf(GOOD_W.replace("0.13.10", "0.13.9"))})
    assert r.returncode == 1 and "split --" in r.stdout, r.stdout


def test_no_step_cannot_look(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": "on: push\njobs: {}\n"})
    assert r.returncode == 2 and "no astral-sh/setup-uv@ or setup-tools step" in r.stdout, r.stdout


def test_a_file_that_is_not_yaml_cannot_look(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": _wf(GOOD_W), ".github/workflows/b.yml": "a: [\n"})
    assert r.returncode == 2 and "not YAML" in r.stdout, r.stdout


def test_an_untracked_or_outside_file_is_not_read(new_repo) -> None:
    r = _gate(new_repo, {".github/workflows/ci.yml": _wf(GOOD_W),
                         "deploy/other.yml": _wf("          python-version: \"3.14\"\n")})
    assert r.returncode == 0, r.stdout


def test_selftest_passes() -> None:
    r = run_tool("setup_uv", ROOT, "--selftest")
    assert r.returncode == 0, r.stdout + r.stderr


def test_this_repo_passes_its_own_gate() -> None:
    r = run_tool("setup_uv", ROOT, "--root", str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(re.search(r"OK \((\d+) setup-uv", r.stdout).group(1)) >= 7, r.stdout


def _annotation_manager_patterns() -> list[re.Pattern[str]]:
    text = PRESET.read_text(encoding="utf-8")
    block = text[text.index('description: "third-party version pinned under a'):]
    block = block[block.index("managerFilePatterns: ["):block.index("],")]
    return [re.compile(json.loads(lit).strip("/")) for lit in re.findall(r'"(?:[^"\\]|\\.)*"', block)]


def test_the_annotation_manager_reads_every_file_a_pin_can_live_in() -> None:
    pats = _annotation_manager_patterns()
    rels = ["action.yml", ".github/workflows/ci.yml", ".github/actions/x/action.yml"]
    rels += [f.relative_to(ROOT).as_posix() for f in [ROOT / "action.yml", *(ROOT / ".github" / "workflows").glob("*.yml")]
             if uv_steps(yaml.safe_load(f.read_text(encoding="utf-8")))]
    for rel in rels:
        assert any(p.search(rel) for p in pats), f"{rel}: no annotation managerFilePattern reads it"


def test_a_preset_without_the_action_pattern_cannot_read_action_yml() -> None:
    pats = [p for p in _annotation_manager_patterns() if "action" not in p.pattern]
    assert not any(p.search("action.yml") for p in pats)
