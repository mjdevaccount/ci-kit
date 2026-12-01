"""action.yml runs a tool only if its `case "$TOOL"` names it; anything else exits 2 ("unknown ci_kit
tool"). A console script added to [project.scripts] and not to the case is a gate every reusable
calls and none can run: its selftests pass locally because they call the entry point, never the
action. The ci-review-* scripts are the review gate's own steps, not run through the action
(docs/architecture.md)."""
from __future__ import annotations

import pathlib
import re
import tomllib

ROOT = pathlib.Path(__file__).resolve().parent.parent
NOT_THROUGH_THE_ACTION = re.compile(r"^ci-review-")


def _cased(action: str) -> set[str]:
    body = action.split('case "$TOOL" in', 1)[1].split("esac", 1)[0]
    out: set[str] = set()
    for m in re.finditer(r"^\s*([a-z0-9|-]+)\)", body, re.M):
        out |= set(m.group(1).split("|"))
    return out


def test_every_console_script_is_runnable_through_the_action() -> None:
    scripts = set(tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"])
    cased = _cased((ROOT / "action.yml").read_text(encoding="utf-8"))
    assert cased, "the case read nothing: the pin is blind"
    missing = sorted(s for s in scripts - cased if not NOT_THROUGH_THE_ACTION.match(s))
    assert missing == [], f"console scripts action.yml refuses as unknown: {missing}"


def test_the_pin_fires_on_a_script_missing_from_the_case() -> None:
    action = (ROOT / "action.yml").read_text(encoding="utf-8").replace("|ci-changelog-shipped)", ")")
    assert "ci-changelog-shipped" not in _cased(action)
