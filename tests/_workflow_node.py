"""Node tooling in workflow steps: the one detector the node tests share.

A self-hosted pool's image carries what its builder put there, not what ubuntu-latest has: the
sealed VM has no node, so the review gate's `npm install -g @anthropic-ai/claude-code` failed with
`npm: command not found` (exit 127) and every review went BLIND once the job moved there (1.22.1).
"""
from __future__ import annotations

import pathlib
import re

SETUP_NODE = "actions/setup-node@"
# the kit's own setup action (v1.119.0), by path or by ref: it runs setup-node only when the caller
# names a `node-major`; without one it installs uv alone
SETUP_TOOLS = re.compile(r"^(\./|mjdevaccount/ci-kit/)\.github/actions/setup-tools(@|$)")

# a node tool as a command word: start of line or after a shell separator / quote / path slash,
# ending at a separator -- so `npm`, `&& npx`, `/usr/bin/node`, `$(node -v)`, never `node-version`
NODE_TOOL = re.compile(r"(^|[\s|;&(`'\"/])(npm|npx|node|pnpm|yarn|corepack)(?=$|[\s|;&)`'\"])")


# a step that runs one of the kit's own shell scripts (`bash "$KIT/ci_kit/x.sh"`) runs whatever that
# script runs: 1.105.0 moved the Claude Code install into ci_kit/claude_code_install.sh, and a check
# reading only the step text went blind to the `npm ci` inside it
KIT_SCRIPT = re.compile(r"ci_kit/([\w.-]+\.sh)\b")
KIT_DIR = pathlib.Path(__file__).resolve().parent.parent / "ci_kit"


def runs_node(script: str, _seen: frozenset[str] = frozenset()) -> bool:
    """True when a non-comment line of a `run:` script invokes a node tool, directly or through a
    ci_kit/*.sh script it runs. A named kit script that is not on disk raises: unreadable is not clean."""
    for line in script.splitlines():
        if line.lstrip().startswith("#"):
            continue
        if NODE_TOOL.search(line):
            return True
        for name in KIT_SCRIPT.findall(line):
            if name not in _seen and runs_node((KIT_DIR / name).read_text(encoding="utf-8"), _seen | {name}):
                return True
    return False


def is_setup_node(step: dict) -> bool:
    uses = str(step.get("uses", ""))
    if SETUP_TOOLS.match(uses):
        return bool(str((step.get("with") or {}).get("node-major") or "").strip())
    return uses.startswith(SETUP_NODE)


def node_faults(workflow: dict) -> list[str]:
    """`job: step i (name)` for each step running node tooling with no setup-node before it in its job."""
    out = []
    for name, job in (workflow.get("jobs") or {}).items():
        have_node = False
        for i, step in enumerate(job.get("steps") or []):
            if is_setup_node(step):
                have_node = True
            elif not have_node and runs_node(str(step.get("run", ""))):
                out.append(f"{name}: step {i} ({step.get('name', 'unnamed')})")
    return out
