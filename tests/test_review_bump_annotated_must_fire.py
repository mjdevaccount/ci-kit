"""The ANNOTATED bump (ci_kit.review.bump, v1.99.0), in BOTH directions, through tier's own `-U1` read.

A consumer's Renovate PR moved setup-uv's `version: "0.13.12"` -> `"0.13.13"` in four workflow steps,
each under `# renovate: datasource=github-releases depName=astral-sh/uv` -- the regex manager in
renovate/default.json5. The skip read `non-bump diff` and a model review was spent on a version
string (2026-12-04; the estate's review-gate-bumps audit paged it as bump-skip-refused). The
annotation is the line ABOVE the version, so `-U0` could never see it.

Must fire: that shape (and the other annotated pins this kit carries) is a bump.
Must refuse: no annotation, an annotation the PR itself wrote or edited, a downgrade, a suffix, a
second token on the line, a source file, and a line MOVED inside one `-U1` hunk.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from ci_kit.review import bump
from tests.test_review_bump import _diff

NL = chr(10)
ANN = "          # renovate: datasource=github-releases depName=astral-sh/uv" + NL
UV = '          version: "0.13.12"   # exact = no manifest fetch; a tool-cache hit = no network' + NL
STEP = "      - uses: astral-sh/setup-uv@v7" + NL + "        with:" + NL + ANN + UV + '          python-version: "3.14"' + NL
WF = "jobs:" + NL + "  a:" + NL + "    steps:" + NL + STEP + "  b:" + NL + "    steps:" + NL + STEP
NPM = ('      - env:' + NL + '          # renovate: datasource=npm depName=renovate' + NL
       + '          RENOVATE_VERSION: 45.15.1' + NL)
INPUT = ('      cli:' + NL + '        type: string' + NL + '        # renovate: datasource=npm depName=@anthropic-ai/claude-code'
         + NL + '        default: 2.1.332' + NL)
W = ".github/workflows/ci.yml"


@pytest.mark.parametrize(("before", "after"), [
    # the consumer's shape: two annotated steps in one workflow (two hunks)
    ({W: WF}, {W: WF.replace("0.13.12", "0.13.13")}),
    # a composite action's own setup-uv pin
    ({"action.yml": STEP}, {"action.yml": STEP.replace("0.13.12", "0.14.0")}),
    # an unquoted env pin, and a workflow_call input default
    ({W: NPM}, {W: NPM.replace("45.15.1", "45.16.0")}),
    ({W: INPUT}, {W: INPUT.replace("2.1.332", "2.1.340")}),
    # an annotated pin at the very top of a file (no context line above: the annotation IS the context)
    ({W: ANN + UV}, {W: ANN + UV.replace("0.13.12", "0.13.13")}),
    # an annotated pin beside an ordinary ref bump, two lines apart -- ONE -U1 hunk, two runs
    ({W: "      - uses: o/a@v1.2.3" + NL + "        with:" + NL + ANN + UV},
     {W: "      - uses: o/a@v1.2.4" + NL + "        with:" + NL + ANN + UV.replace("0.13.12", "0.13.13")}),
])
def test_annotated_pins_are_bumps(tmp_path: Path, before: dict[str, str], after: dict[str, str]) -> None:
    got = _diff(tmp_path, before, after)
    assert got and all("->" in b for b in got), got


@pytest.mark.parametrize(("before", "after"), [
    # no annotation above: a bare `version:` key is still a value, not a pin
    ({W: UV}, {W: UV.replace("0.13.12", "0.13.13")}),
    ({W: "        with:" + NL + UV}, {W: "        with:" + NL + UV.replace("0.13.12", "0.13.13")}),
    # an annotation the PR ADDED is not one the base declared
    ({W: "        with:" + NL + UV}, {W: ANN + UV.replace("0.13.12", "0.13.13")}),
    # the annotation itself edited (another dependency) in the same PR
    ({W: ANN + UV}, {W: ANN.replace("astral-sh/uv", "evil/uv") + UV.replace("0.13.12", "0.13.13")}),
    # a downgrade, a suffix, a non-version edit beside the pin
    ({W: ANN + UV}, {W: ANN + UV.replace("0.13.12", "0.13.11")}),
    ({W: ANN + UV}, {W: ANN + UV.replace('0.13.12"', '0.13.13-evil"')}),
    ({W: ANN + UV}, {W: ANN + UV.replace("0.13.12", "0.13.13").replace("exact", "loose")}),
    # only the FIRST X.Y.Z under an annotation is the pin: a second one moving is reviewed
    ({W: ANN + '          run: x 1.0.0 && curl u@10.0.0.5' + NL},
     {W: ANN + '          run: x 1.0.1 && curl u@10.0.0.6' + NL}),
    ({W: ANN + '          run: install 1.0.0 then 2.0.0' + NL},
     {W: ANN + '          run: install 1.0.0 then 2.0.1' + NL}),
    # a source file is never a manifest, annotated or not
    ({"tools/x.py": "# renovate: datasource=npm depName=x" + NL + 'V = "1.0.0"' + NL},
     {"tools/x.py": "# renovate: datasource=npm depName=x" + NL + 'V = "1.0.1"' + NL}),
    # reviewer 2026-12-04 #1: outside the files the annotation manager reads, the comment is inert --
    # a cap lifted, an exclusion moved, a bare `=` value, an ARG all stay reviewed
    ({"requirements.txt": "# renovate: datasource=pypi depName=x" + NL + "x<2.0.0" + NL},
     {"requirements.txt": "# renovate: datasource=pypi depName=x" + NL + "x<3.0.0" + NL}),
    ({"requirements.txt": "# renovate: datasource=pypi depName=x" + NL + "x!=1.2.3" + NL},
     {"requirements.txt": "# renovate: datasource=pypi depName=x" + NL + "x!=1.2.4" + NL}),
    ({"pyproject.toml": "# renovate: datasource=pypi depName=x" + NL + '  "x<2.0.0",' + NL},
     {"pyproject.toml": "# renovate: datasource=pypi depName=x" + NL + '  "x<3.0.0",' + NL}),
    ({"pyproject.toml": "# renovate: datasource=pypi depName=x" + NL + "fail_under = 85.0.0" + NL},
     {"pyproject.toml": "# renovate: datasource=pypi depName=x" + NL + "fail_under = 86.0.0" + NL}),
    ({"Dockerfile": "# renovate: datasource=npm depName=x" + NL + "ARG MAX=1.0.0" + NL},
     {"Dockerfile": "# renovate: datasource=npm depName=x" + NL + "ARG MAX=9.0.0" + NL}),
    # ...and inside one, a cap or an exclusion before the annotated token still refuses
    ({W: ANN + "          spec: x<2.0.0" + NL}, {W: ANN + "          spec: x<3.0.0" + NL}),
    ({W: ANN + "          spec: x <= 2.0.0" + NL}, {W: ANN + "          spec: x <= 3.0.0" + NL}),
    ({W: ANN + "          spec: x!=1.2.3" + NL}, {W: ANN + "          spec: x!=1.2.4" + NL}),
    # one -U1 hunk: a line DELETED and an identical-but-bumped line ADDED two lines lower -- a move
    ({W: ANN + UV + "a" + NL + "b" + NL + "c" + NL}, {W: ANN + "a" + NL + "b" + NL + UV.replace("0.13.12", "0.13.13") + "c" + NL}),
])
def test_annotated_lookalikes_are_not_bumps(tmp_path: Path, before: dict[str, str], after: dict[str, str]) -> None:
    assert _diff(tmp_path, before, after) == []


def test_the_annotation_regex_matches_the_renovate_preset() -> None:
    """The annotation shape is the preset's matchString's own: drift there must show up here."""
    preset = (Path(__file__).resolve().parents[1] / "renovate" / "default.json5").read_text(encoding="utf-8")
    assert "#\\\\s*renovate:\\\\s*datasource=(?<datasource>[a-z-]+)\\\\s+depName=" in preset
    assert bump._ANNOTATION.match(ANN) and bump._ANNOTATION.match("# renovate: datasource=npm depName=@a/b versioning=x")
    assert not bump._ANNOTATION.match("# renovate datasource=npm depName=x")


def test_minus_after_plus_in_one_run_is_refused() -> None:
    """git writes every `-` of a run before its `+`; anything else is refused, never re-paired."""
    assert bump._runs(["+a", "-b"]) is None
    assert bump._runs([" ctx", "-a", "+b", " ctx"]) == [(["a"], ["b"], ["ctx"])]
    assert bump._runs(["-a", "+b", "+c"]) is None
