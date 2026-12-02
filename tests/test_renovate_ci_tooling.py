"""CI-only tooling lands on green with no age wait, majors included; nothing that ships rides along.

ci-kit#139 (the Renovate validator pin in ci.yml, 44 -> 45) sat behind `renovate/stability-days`,
went conflicted behind main, and was superseded by a hand PR (#144). A tool only CI runs is proven
by the PR that bumps it, so the preset lifts the 3-day wait and the weekend window for it and lets
its majors auto-merge.

Resolved over the WHOLE packageRules list (the floating-digest test's resolver: later match wins),
both directions: the CI-tooling shapes get the fast lane, and every shape outside it -- a docker
`services:` image in a workflow (a postgres major above all), a first-party kit, the review gate's
engine, a fails-green action major, an annotation pin outside CI files -- keeps the policy it had.
"""
from __future__ import annotations

import pytest
from test_renovate_first_party_rules import KIT_WINDOW
from test_renovate_floating_digest import _preset, _resolve

WF = ".github/workflows/ci.yml"


def _action(name: str, update_type: str, dep_type: str = "action") -> dict:
    return {"manager": "github-actions", "datasource": "github-tags", "depType": dep_type,
            "updateType": update_type, "packageName": name, "packageFile": WF}


def _pin(name: str, update_type: str, package_file: str = WF, datasource: str = "npm") -> dict:
    return {"manager": "custom.regex", "datasource": datasource, "updateType": update_type,
            "packageName": name, "packageFile": package_file}


def _fast(cfg: dict) -> None:
    assert cfg.get("minimumReleaseAge") is None
    assert cfg.get("automerge") is True
    assert cfg.get("schedule") == KIT_WINDOW


@pytest.mark.parametrize("update_type", ["major", "minor", "patch", "digest"])
def test_the_case_that_set_it_renovate_validator_pin(update_type: str) -> None:
    """#139: `# renovate: datasource=npm depName=renovate` over RENOVATE_VERSION in ci.yml."""
    _fast(_resolve(_pin("renovate", update_type)))


@pytest.mark.parametrize("update_type", ["major", "minor", "patch", "digest", "pinDigest"])
@pytest.mark.parametrize("dep_type", ["action", "workflow"])
def test_third_party_uses_pin_is_fast(update_type: str, dep_type: str) -> None:
    _fast(_resolve(_action("actions/checkout", update_type, dep_type)))


@pytest.mark.parametrize("name,file", [("oasdiff/oasdiff", "ci_kit/api_diff.py"),
                                       ("kucherenko/jscpd", "ci_kit/dup_code.py"),
                                       ("gitleaks/gitleaks", "ci_kit/gitleaks.py")])
def test_kit_gate_binary_pin_is_fast(name: str, file: str) -> None:
    _fast(_resolve(_pin(name, "major", file, "github-releases")))


def test_annotation_pin_outside_ci_files_keeps_the_default() -> None:
    """A `# renovate:` pin in a script the preset cannot call CI-only (any .py/.sh in a consumer)."""
    cfg = _resolve(_pin("some/tool", "major", "scripts/deploy.sh", "github-releases"))
    assert cfg["minimumReleaseAge"] == "3 days"
    assert cfg["automerge"] is False


@pytest.mark.parametrize("dep_type", ["service", "container", "docker"])
@pytest.mark.parametrize("name", ["postgres", "timescale/timescaledb-ha"])
def test_a_workflow_database_image_major_is_still_held(dep_type: str, name: str) -> None:
    """The same manager reads `services:` / `container:` images; a postgres major there is a
    production-tracking pg_upgrade decision, never CI tooling."""
    cfg = {**_action(name, "major", dep_type), "datasource": "docker"}
    cfg = _resolve(cfg)
    assert cfg.get("dependencyDashboardApproval") is True
    assert cfg.get("automerge") is False
    assert "schedule" not in cfg or cfg["schedule"] != KIT_WINDOW


@pytest.mark.parametrize("dep_type", ["service", "container"])
def test_a_workflow_service_image_keeps_the_age_wait(dep_type: str) -> None:
    cfg = _resolve({**_action("redis", "minor", dep_type), "datasource": "docker"})
    assert cfg["minimumReleaseAge"] == "3 days"


@pytest.mark.parametrize("name", ["dorny/paths-filter", "gitleaks/gitleaks-action"])
def test_fails_green_action_major_still_waits_for_a_human(name: str) -> None:
    cfg = _resolve(_action(name, "major"))
    assert cfg["automerge"] is False
    assert "fails-green" in cfg["labels"]


def test_review_gate_engine_is_not_fast() -> None:
    assert _resolve(_action("anthropics/claude-code-action", "minor"))["automerge"] is False
    cli = _resolve(_pin("@anthropic-ai/claude-code", "major", ".github/workflows/review-gate.yml"))
    assert cli["automerge"] is False
    assert cli["minimumReleaseAge"] == "3 days"


def test_first_party_kit_major_keeps_its_own_rules() -> None:
    """A kit's `uses:` line: the CI-tooling rule excludes it, so its schedule is the kit rule's."""
    cfg = _resolve(_action("mjdevaccount/ci-kit", "major"))
    assert cfg["minimumReleaseAge"] is None  # first-party rule, not this one
    assert cfg["groupName"] is None


@pytest.mark.parametrize("update_type", ["minor", "patch", "digest"])
def test_a_workflow_tool_pin_shares_the_actions_pr(update_type: str) -> None:
    """setup-uv and the uv it installs moved on one day as two PRs in every consumer (2026-12-02):
    one toolchain move, twice the queue. Both now resolve to the one `github actions` branch."""
    uv = _resolve(_pin("astral-sh/uv", update_type, WF, "github-releases"))
    setup = _resolve(_action("astral-sh/setup-uv", update_type))
    assert uv["groupName"] == setup["groupName"] == "github actions"
    _fast(uv)


def test_grouping_keeps_its_exclusions() -> None:
    """A tool major, a kit gate binary, the review gate's CLI and a first-party kit stay apart."""
    assert _resolve(_pin("astral-sh/uv", "major", WF, "github-releases")).get("groupName") != "github actions"
    assert _resolve(_pin("gitleaks/gitleaks", "minor", "ci_kit/gitleaks.py",
                         "github-releases")).get("groupName") != "github actions"
    assert _resolve(_pin("@anthropic-ai/claude-code", "minor",
                         ".github/workflows/review-gate.yml")).get("groupName") != "github actions"
    assert _resolve(_pin("mjdevaccount/work-timeline", "minor", WF,
                         "github-tags")).get("groupName") != "github actions"


ACTION_FILES = ["action.yml", "action.yaml", ".github/actions/setup/action.yml"]


@pytest.mark.parametrize("package_file", ACTION_FILES)
@pytest.mark.parametrize("update_type", ["minor", "patch"])
def test_a_composite_action_tool_pin_moves_with_the_workflows(package_file: str, update_type: str) -> None:
    """ci-kit#233 (2026-12-02): the github actions branch moved the workflows' uv 0.13.10 -> 0.13.12
    and left action.yml's -- that pin was neither grouped nor in the no-age-wait lane -- so
    ci-setup-uv saw two uv versions (`split`) and the PR went red. A composite action's pin now
    resolves exactly like the workflow pin it must equal."""
    wf = _resolve(_pin("astral-sh/uv", update_type, WF, "github-releases"))
    act = _resolve(_pin("astral-sh/uv", update_type, package_file, "github-releases"))
    assert act["groupName"] == wf["groupName"] == "github actions"
    for k in ("minimumReleaseAge", "automerge", "schedule"):
        assert act.get(k) == wf.get(k), k


@pytest.mark.parametrize("package_file", ["tools/myaction.yml", "action.yml.bak", "docs/action.yml.md"])
def test_a_file_only_named_like_an_action_keeps_the_default(package_file: str) -> None:
    """Near misses of the action.yml regex: not CI tooling, so no fast lane and no group."""
    cfg = _resolve(_pin("some/tool", "minor", package_file, "github-releases"))
    assert cfg["minimumReleaseAge"] == "3 days"
    assert cfg.get("groupName") != "github actions"


def test_the_action_file_rule_is_the_annotation_managers_own_pattern() -> None:
    """The grouping and fast-lane rules name action.yml exactly as the manager that READS the pin
    does; two spellings would let one widen while the other stays behind."""
    preset = _preset()
    manager = next(m for m in preset["customManagers"]
                   if m.get("description", "").startswith("third-party version pinned under a"))
    action_pat = next(p for p in manager["managerFilePatterns"] if "action" in p)
    rules = [r for r in preset["packageRules"]
             if r.get("matchManagers") == ["custom.regex"] and ".github/workflows/**" in r.get("matchFileNames", [])]
    assert len(rules) == 2, [r.get("description") for r in rules]
    for r in rules:
        assert action_pat in r["matchFileNames"], r["description"]
