"""The PR body's machine-read sections come before the release notes, so a truncation cannot cut them.

The Mergify Renovate rule and ci_kit/pr_renovate.py both read `**Automerge**: Enabled` from the body
({{{configDescription}}}), and the rebase checkbox lives in {{{controls}}}. Renovate's default order
renders {{{changelogs}}} first; a long changelog got the body cut at the end and both sections were
lost (a consumer's PR sat green and unqueued for five hours, 2026-12-05).
"""
from __future__ import annotations

import pathlib

import json5

PRESET = pathlib.Path(__file__).resolve().parent.parent / "renovate" / "default.json5"
# every section of Renovate's default prBodyTemplate (lib/config/options/index.ts)
SECTIONS = ("header", "table", "warnings", "notes", "changelogs", "configDescription", "controls", "footer")


def _template() -> str:
    return json5.loads(PRESET.read_text(encoding="utf-8"))["prBodyTemplate"]


def _at(template: str, section: str) -> int:
    return template.index("{{{" + section + "}}}")


def test_machine_read_sections_precede_the_changelog_must_fire() -> None:
    t = _template()
    assert _at(t, "configDescription") < _at(t, "changelogs"), "the Automerge line must survive a cut"
    assert _at(t, "controls") < _at(t, "changelogs"), "the rebase checkbox must survive a cut"


def test_no_default_section_is_dropped() -> None:
    t = _template()
    for s in SECTIONS:
        assert t.count("{{{" + s + "}}}") == 1, s


def test_the_check_fires_on_renovates_default_order() -> None:
    default = "".join("{{{" + s + "}}}" for s in SECTIONS)
    assert _at(default, "configDescription") > _at(default, "changelogs")
