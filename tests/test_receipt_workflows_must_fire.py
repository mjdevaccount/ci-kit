"""Each reusable workflow whose gate leaves a scan RECEIPT asserts the gate SCANNED.
An exit 0 is not proof the tree was read: the gate step must leave a receipt, a stale one is
removed first, and the step after the gate refuses a missing receipt or one that read nothing --
before, and independent of, the selftest step. Both directions, per workflow: the real file passes,
and each way of removing or weakening the check is named.

One test for every receipt gate (declared-literal, consumer-words): the check is the same shape, so
a second copy of it would drift from the first.
"""
from __future__ import annotations

import copy
import dataclasses
import os
import pathlib
import shutil
import subprocess
import tempfile

import pytest
import yaml

from ci_kit import consumer_words as cw
from ci_kit import declared_literal as dl

ROOT = pathlib.Path(__file__).resolve().parent.parent


@dataclasses.dataclass(frozen=True)
class Gate:
    workflow: str
    tool: str
    env: str
    receipt: str
    assertion: str

    def steps(self) -> list[dict]:
        wf = ROOT / ".github" / "workflows" / self.workflow
        return yaml.safe_load(wf.read_text(encoding="utf-8"))["jobs"]["lint"]["steps"]


GATES = [
    Gate("declared-literal.yml", "ci-declared-literal", dl.RECEIPT_ENV,
         "${{ runner.temp }}/declared-literal.receipt", "grep -Eq '^read=[1-9][0-9]* rules=[1-9]' \"$RECEIPT\""),
    Gate("consumer-words.yml", "ci-consumer-words", cw.RECEIPT_ENV,
         "${{ runner.temp }}/consumer-words.receipt", "grep -Eq '^read=[1-9][0-9]* findings=0$' \"$RECEIPT\""),
]


BASH = shutil.which("bash")


def _runs_wrong(run: str, g: Gate) -> list[str]:
    """Run the assertion step's own `run:` text: the text being present is not the step refusing.

    A missing receipt and one that read nothing must exit non-zero; a good receipt must exit 0 --
    the second direction, so a step that always fails does not pass as armed.
    """
    good = "read=3 rules=2" if g.tool == "ci-declared-literal" else "read=3 findings=0"
    bad_zero = good.replace("read=3", "read=0")
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for label, body, want_ok in (("missing", None, False), ("read=0", bad_zero, False), ("good", good, True)):
            rec = pathlib.Path(tmp, label.replace("=", ""))
            if body is not None:
                rec.write_text(body + "\n", encoding="utf-8")
            rc = subprocess.run([BASH, "-c", run], env={**os.environ, "RECEIPT": str(rec)},
                                capture_output=True, timeout=30).returncode
            if (rc == 0) != want_ok:
                out.append(f"the assertion step exits {rc} on a {label} receipt")
    return out


def _tool(step: dict) -> tuple[str, str]:
    w = step.get("with") or {}
    return (str(w.get("tool", "")), str(w.get("args", ""))) if "ci-kit" in str(step.get("uses", "")) else ("", "")


def faults(g: Gate, steps: list[dict]) -> list[str]:
    gates = [i for i, s in enumerate(steps) if _tool(s) == (g.tool, "${{ inputs.args }}")]
    if len(gates) != 1:
        return [f"want exactly one gate step on inputs.args, found {len(gates)}"]
    i = gates[0]
    out = []
    if (steps[i].get("env") or {}).get(g.env) != g.receipt:
        out.append(f"gate step does not set {g.env} to {g.receipt}")
    before = steps[i - 1] if i else {}
    if (before.get("env") or {}).get("RECEIPT") != g.receipt or 'rm -f "$RECEIPT"' not in str(before.get("run", "")):
        out.append("the step before the gate does not remove a stale receipt")
    after = steps[i + 1] if i + 1 < len(steps) else {}
    if (after.get("env") or {}).get("RECEIPT") != g.receipt or g.assertion not in str(after.get("run", "")):
        out.append("the step after the gate does not assert the receipt read >= 1 file")
    else:
        out.extend(_runs_wrong(str(after["run"]), g))
    for s in (before, after):
        if "if" in s or s.get("continue-on-error"):
            out.append(f"step {s.get('name')!r} can be skipped or ignored")
    selftests = [j for j, s in enumerate(steps) if _tool(s) == (g.tool, "--selftest")]
    if any(j < i + 1 for j in selftests):
        out.append("a selftest step runs before the receipt is asserted")
    return out


@pytest.mark.parametrize("g", GATES, ids=[g.tool for g in GATES])
def test_the_real_workflow_asserts_the_receipt(g: Gate) -> None:
    assert faults(g, g.steps()) == []


def _drop(name_part: str):
    def f(g: Gate, steps: list[dict]) -> list[dict]:
        return [s for s in steps if name_part not in str(s.get("name", ""))]
    return f


def _weaken(g: Gate, steps: list[dict]) -> list[dict]:
    for s in steps:
        if g.assertion in str(s.get("run", "")):
            s["run"] = s["run"].replace("[1-9][0-9]*", "[0-9]+")
    return steps


def _skippable(g: Gate, steps: list[dict]) -> list[dict]:
    for s in steps:
        if g.assertion in str(s.get("run", "")):
            s["continue-on-error"] = True
    return steps


def _selftest_first(g: Gate, steps: list[dict]) -> list[dict]:
    st = [s for s in steps if _tool(s)[1] == "--selftest"]
    rest = [s for s in steps if s not in st]
    return rest[:1] + st + rest[1:]


def _no_env(g: Gate, steps: list[dict]) -> list[dict]:
    for s in steps:
        if _tool(s)[0] == g.tool and _tool(s)[1] != "--selftest":
            s.pop("env", None)
    return steps


def _disarmed(g: Gate, steps: list[dict]) -> list[dict]:
    for s in steps:
        if g.assertion in str(s.get("run", "")):
            s["run"] = s["run"].replace("exit 2", "true")
    return steps


MUTATIONS = {"no-assert": _drop("scanned the tree"), "no-rm": _drop("stale receipt"), "weak-regex": _weaken,
             "continue-on-error": _skippable, "selftest-first": _selftest_first, "no-env": _no_env,
             "disarmed": _disarmed}


@pytest.mark.parametrize("g", GATES, ids=[g.tool for g in GATES])
@pytest.mark.parametrize("name", list(MUTATIONS))
def test_each_way_of_losing_the_check_is_named(g: Gate, name: str) -> None:
    assert faults(g, MUTATIONS[name](g, copy.deepcopy(g.steps())))
