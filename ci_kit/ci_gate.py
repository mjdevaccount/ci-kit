#!/usr/bin/env python3
"""ci-gate-lint: a workflow whose jobs can SKIP must funnel into one always-running aggregate.

WHY. GitHub counts a SKIPPED job as passing, for a required status check and for auto-merge.
A consumer PR (2026-11-06) auto-merged with four required jobs skipped: its `detect` job
(dorny/paths-filter) died on runner DNS, every `needs: detect` job skipped, and the four checks
branch protection required went green without running. The guard existed; it could not fire.

The fix is one job that ALWAYS runs and is the only required check -- `if: always()`, `needs:`
every other job, and [re-actors/alls-green](https://github.com/re-actors/alls-green) over
`${{ toJSON(needs) }}`, which is red on any failed/cancelled need and on any skip outside
`allowed-skips`. This gate checks that shape so it cannot rot:

  no-aggregate   a job has `needs:` (it skips when its need fails) but no alls-green job exists
  many           more than one alls-green job (which one does branch protection require?)
  not-always     the aggregate's `if:` is not `always()` -- it skips with its needs
  no-python      it runs on a self-hosted/expression runner with no setup-python first --
                 alls-green runs `python -m ...`; a python3-only image exits 127 (a consumer, 2026-11-06)
  jobs-input     its `jobs:` input is not `${{ toJSON(needs) }}` -- it judges something else
  uncovered      a job missing from the aggregate's `needs:` -- the aggregate does not judge it, so
                 protection must require it by name or it must join `needs:`
  skip-upstream  an allowed skip names a job others `need` -- its skip hides theirs (detect)
  skip-no-if     an allowed skip names a job with no `if:` -- it can only skip by a need failing
  skip-unknown   an allowed skip names no job in the workflow

CALLERS (v1.63.0, `--callers`: every tracked workflow, these rules only; also applied to each
`--workflow` file). A called workflow can only NARROW its caller's GITHUB_TOKEN, so a ci-kit
reusable needs the caller to GRANT each permission it declares (`CALLER_READS`). A consumer's
pr-autoupdate granted contents/pull-requests/checks/statuses but not `actions: read` (the documented
block omitted it, every caller copied it), the heal's `actions/runs/{id}/jobs` read was refused,
and a pass ended exit 2 (2026-11-28):

  caller-perms   a job calling a CALLER_READS reusable whose effective `permissions:` (its own
                 block, else the workflow's) does not grant every permission it needs at its
                 level, or declares none. CALLER_READS is ci-kit's reusables' own blocks
                 (`required_by`), pinned equal by tests/test_ci_gate_callers_must_fire.py
  caller-event   (v1.99.0) a job calling a CALLER_BLOCKED_EVENTS reusable from a workflow that event
                 triggers: pr-autoupdate.yml under `pull_request_target`, which GitHub's default
                 Actions policy blocks on a public repository since 2026-12-02 -- three public
                 consumers' arms ended `startup_failure` for days, no job, no pr-token record, and
                 only an outside audit saw it. ci-kit's own caller moved in v1.92.1; the copies did not

Branch protection naming the aggregate is outside a checkout; an estate audit reads that.

Exit 0 clean, 1 findings, 2 could not look (a missing or unparseable workflow, no `jobs:`).
Needs PyYAML: install `ci-kit[workflow]` (the action does).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any

from ci_kit import discover, site_lint

GATE = "ci-gate-lint"
#: a ci-kit reusable -> the GITHUB_TOKEN reads its caller must grant (mirrors its own `permissions:`)
_R, _W = "read", "write"
_READS5 = {"contents": _R, "pull-requests": _R, "checks": _R, "statuses": _R, "actions": _R}
#: a ci-kit reusable -> what its caller must grant: `required_by` of its own file, pinned by a test
CALLER_READS: dict[str, dict[str, str]] = {
    "pr-autoupdate.yml": _READS5,
    "merge-train.yml": _READS5,
    "pr-heal.yml": {"contents": _R, "pull-requests": _R, "actions": _R},
    "review-gate.yml": {"contents": _R, "pull-requests": _W, "actions": _R},
    "version-tag.yml": {"contents": _W, "actions": _W},
    "major-tag.yml": {"contents": _W},
    "scorecard.yml": {"contents": _R, "actions": _R, "security-events": _W},
    **{f"{n}.yml": {"contents": _R} for n in ("relock", "doc-refs", "gitleaks", "dup-code", "secret-argv",
                                               "hidden-unicode", "declared-literal", "ci-green", "app-audit",
                                               "consumer-words", "consumer-words-pr", "changelog-shipped", "repo-settings", "mcp-contract",
                                               "dependency-review", "unlocked-installs")},
}
#: a ci-kit reusable -> {trigger: why} a caller must not wire it to (caller-event, v1.99.0)
CALLER_BLOCKED_EVENTS: dict[str, dict[str, str]] = {
    "pr-autoupdate.yml": {
        "pull_request_target": "GitHub's default Actions policy blocks that event on a public repository "
                               "(enforced 2026-12-02: every arm ends startup_failure with no job, so no pass and no "
                               "pr-token record). Arm with `pull_request: {types: [auto_merge_enabled]}` and the "
                               "`kick` job of the reusable's caller template -- one shape, public or private",
    },
}
# owner case-folded (GitHub resolves it either way); `./` is ci-kit calling its own reusable
_KIT_USES = re.compile(r"^(?:(?i:mjdevaccount)/ci-kit/|\./)\.github/workflows/([\w.-]+)(?:@|$)")
_LEVEL = {"read": 1, "write": 2}
SKIP_ADVICE = ["GitHub counts a skipped job as a passing required check. One `if: always()` job running",
               "re-actors/alls-green over ${{ toJSON(needs) }}, needing every job, is the only required check."]
CALLER_ADVICE = ["caller-perms: grant what it names in the block that reaches the job (a called workflow only narrows).",
                 "caller-event: rewire the trigger as the reusable's caller template does (the event cannot start)."]
ALLS_GREEN = "re-actors/alls-green@"
_EXPR = re.compile(r"^\$\{\{\s*(.*?)\s*\}\}$", re.S)


def _bare(expr: Any) -> str:
    """`${{ x }}` -> `x`, whitespace-normalised; a non-string `if:` (true) as its str."""
    s = str(expr).strip()
    m = _EXPR.match(s)
    return re.sub(r"\s+", " ", m.group(1) if m else s)


def _needs(job: dict) -> list[str]:
    n = job.get("needs") or []
    return [n] if isinstance(n, str) else [str(x) for x in n]


def _alls_green_step(job: dict) -> dict | None:
    for step in job.get("steps") or []:
        if isinstance(step, dict) and str(step.get("uses", "")).startswith(ALLS_GREEN):
            return step
    return None


_HOSTED = re.compile(r"^(ubuntu|windows|macos)-[\w.-]+$")


def _hosted(runs_on: Any) -> bool:
    """A plain GitHub-hosted label (it ships `python`), bare or as a one-item list.
    An expression, a self-hosted label or a multi-label list is not."""
    if isinstance(runs_on, list) and len(runs_on) == 1:
        runs_on = runs_on[0]
    return isinstance(runs_on, str) and bool(_HOSTED.match(runs_on.strip()))


def _skips(raw: Any) -> list[str]:
    """`allowed-skips` as alls-green reads it: a JSON list first, else comma/newline separated."""
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    text = str(raw or "").strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, list):
        return [str(x).strip() for x in parsed if str(x).strip()]
    return [s.strip() for s in text.replace("\n", ",").split(",") if s.strip()]


def _python_before(job: dict) -> bool:
    for step in job.get("steps") or []:
        uses = str(step.get("uses", "")) if isinstance(step, dict) else ""
        if uses.startswith(ALLS_GREEN):
            return False
        if uses.startswith("actions/setup-python@"):
            return True
    return False


def findings_in(jobs: dict[str, dict], origin: str) -> list[str]:
    """Every rule above, over one workflow's `jobs:` mapping. Pure."""
    aggs = [j for j, b in jobs.items() if _alls_green_step(b)]
    out: list[str] = []
    if len(aggs) > 1:
        return [f"{origin}: many -- {len(aggs)} alls-green jobs ({', '.join(aggs)}); keep one"]
    if not aggs:
        skippers = [j for j, b in jobs.items() if _needs(b)]
        if skippers:
            out.append(f"{origin}: no-aggregate -- {', '.join(skippers)} skip(s) when a need fails, and a "
                       f"skip reads green; add one `if: always()` alls-green job that needs every job")
        return out
    agg = aggs[0]
    body = jobs[agg]
    step = _alls_green_step(body) or {}
    with_ = step.get("with") or {}
    if _bare(body.get("if", "")) != "always()":
        out.append(f"{origin}: not-always -- `{agg}` has if: {body.get('if')!r}; it must be `always()`")
    if not _hosted(body.get("runs-on")) and not _python_before(body):
        out.append(f"{origin}: no-python -- `{agg}` runs on {body.get('runs-on')!r} with no actions/setup-python "
                   f"before alls-green, which runs `python -m ...` (a python3-only runner exits 127)")
    if _bare(with_.get("jobs", "")) != "toJSON(needs)":
        out.append(f"{origin}: jobs-input -- `{agg}` passes jobs: {with_.get('jobs')!r}, not ${{{{ toJSON(needs) }}}}")
    covered = set(_needs(body))
    for j in sorted(set(jobs) - {agg} - covered):
        out.append(f"{origin}: uncovered -- `{j}` is not in `{agg}`.needs: the aggregate does not judge it; "
                   f"protection must require it by name, or add it to `needs:`")
    upstream = {n for j, b in jobs.items() if j != agg for n in _needs(b)}
    skips = _skips(with_.get("allowed-skips", ""))
    for s in skips:
        if s not in jobs:
            out.append(f"{origin}: skip-unknown -- allowed skip `{s}` is no job in this workflow")
        elif s in upstream:
            out.append(f"{origin}: skip-upstream -- `{s}` is needed by other jobs; allowing its skip hides theirs")
        elif "if" not in jobs[s]:
            out.append(f"{origin}: skip-no-if -- `{s}` has no `if:`; it can only skip because a need failed")
    return out


def _grants(perms: Any, key: str, level: str = "read") -> bool:
    """Does a `permissions:` value grant `key` at `level` or wider? A string is read-all / write-all."""
    if isinstance(perms, str):
        return perms == "write-all" or (perms == "read-all" and level == "read")
    return isinstance(perms, dict) and _LEVEL.get(str(perms.get(key, "none")), 0) >= _LEVEL[level]


def required_by(doc: dict) -> dict[str, str]:
    """What a REUSABLE's caller must grant: the widest level per key over each job's effective block
    (its own `permissions:`, else the workflow's). A job with neither inherits and asks nothing. Pure."""
    out: dict[str, str] = {}
    jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
    for body in jobs.values():
        body = body if isinstance(body, dict) else {}
        perms = body["permissions"] if "permissions" in body else doc.get("permissions")
        for k, v in (perms.items() if isinstance(perms, dict) else ()):
            if _LEVEL.get(str(v), 0) > _LEVEL.get(out.get(k, "none"), 0):
                out[str(k)] = str(v)
    return dict(sorted(out.items()))


def caller_findings(doc: dict, origin: str) -> list[str]:
    """The caller-perms rule over one parsed workflow. Pure."""
    out: list[str] = []
    jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
    for j, body in jobs.items():
        body = body if isinstance(body, dict) else {}
        m = _KIT_USES.match(str(body.get("uses", "")).strip())
        need = CALLER_READS.get(m.group(1), {}) if m else {}
        if not need:
            continue
        where = f"`{j}`.permissions" if "permissions" in body else "the workflow's `permissions:`"
        perms = body["permissions"] if "permissions" in body else doc.get("permissions")
        if perms is None and "permissions" not in body:
            out.append(f"{origin}: caller-perms -- `{j}` calls ci-kit's {m.group(1)} with no `permissions:` "
                       f"block, so the repository default decides; grant {', '.join(f'{k}: {v}' for k, v in need.items())}")
            continue
        missing = [f"{k}: {v}" for k, v in need.items() if not _grants(perms, k, v)]
        if missing:
            out.append(f"{origin}: caller-perms -- `{j}` calls ci-kit's {m.group(1)} but {where} lacks "
                       f"{', '.join(missing)}: a called workflow cannot widen the caller's GITHUB_TOKEN, and one "
                       f"asking for more than its caller grants does not start")
    return out + _event_findings(doc, origin, jobs)


def _on(doc: dict) -> dict:
    """The workflow's `on:` as a mapping (PyYAML 1.1 reads the bare key `on` as True)."""
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return {str(e): None for e in on}
    return on if isinstance(on, dict) else {}


def _event_findings(doc: dict, origin: str, jobs: dict) -> list[str]:
    """caller-event: a CALLER_BLOCKED_EVENTS reusable called from a workflow that event triggers."""
    events = _on(doc)
    out: list[str] = []
    for j, body in jobs.items():
        m = _KIT_USES.match(str((body if isinstance(body, dict) else {}).get("uses", "")).strip())
        for ev, why in CALLER_BLOCKED_EVENTS.get(m.group(1), {}).items() if m else ():
            if ev in events:
                out.append(f"{origin}: caller-event -- `{j}` calls ci-kit's {m.group(1)} from a workflow `on: {ev}`: {why}")
    return out


def load_doc(path: pathlib.Path, rel: str) -> dict:
    """The parsed workflow (with a `jobs:` mapping), or exit 2 naming the file."""
    try:
        import yaml
    except ImportError:
        print(f"{GATE}: DID NOT FINISH LOOKING -- PyYAML missing; install ci-kit[workflow]", file=sys.stderr)
        raise SystemExit(2) from None
    text = site_lint.read_source(path, rel, gate=GATE)
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        print(f"{GATE}: DID NOT FINISH LOOKING -- {rel}: {e}", file=sys.stderr)
        raise SystemExit(2) from None
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict) or not jobs:
        print(f"{GATE}: DID NOT FINISH LOOKING -- {rel}: no `jobs:` mapping", file=sys.stderr)
        raise SystemExit(2)
    return doc


def load_jobs(path: pathlib.Path, rel: str) -> dict[str, dict]:
    """The workflow's `jobs:` mapping, or exit 2 naming the file."""
    jobs = load_doc(path, rel)["jobs"]
    return {str(k): (v if isinstance(v, dict) else {}) for k, v in jobs.items()}


_GOOD = """
jobs:
  detect: {runs-on: x, steps: [{run: 'true'}]}
  test: {needs: detect, if: "needs.detect.outputs.code == 'true'", runs-on: x, steps: [{run: 'true'}]}
  lint: {uses: o/r/.github/workflows/lint.yml@v1}
  gate:
    if: ${{ always() }}
    needs: [detect, test, lint]
    runs-on: ubuntu-latest
    steps:
      - uses: re-actors/alls-green@b5b5b37504aa4183270bd3d855c52a67f212be35
        with: {allowed-skips: test, jobs: '${{ toJSON(needs) }}'}
"""

#: (label, old, new) -- each mutation of _GOOD must produce exactly the named finding
_MUTATIONS = [
    ("no-aggregate", "  gate:\n    if: ${{ always() }}\n    needs: [detect, test, lint]\n    runs-on: ubuntu-latest\n    steps:\n"
                     "      - uses: re-actors/alls-green@b5b5b37504aa4183270bd3d855c52a67f212be35\n"
                     "        with: {allowed-skips: test, jobs: '${{ toJSON(needs) }}'}\n", ""),
    ("not-always", "if: ${{ always() }}", "if: success()"),
    ("jobs-input", "jobs: '${{ toJSON(needs) }}'", "jobs: '{}'"),
    ("no-python", "    needs: [detect, test, lint]\n    runs-on: ubuntu-latest",
                  "    needs: [detect, test, lint]\n    runs-on: [self-hosted, home]"),
    ("uncovered", "needs: [detect, test, lint]", "needs: [detect, test]"),
    ("skip-upstream", "allowed-skips: test,", "allowed-skips: 'test, detect',"),
    ("skip-no-if", "allowed-skips: test,", "allowed-skips: 'test, lint',"),
    ("skip-unknown", "allowed-skips: test,", "allowed-skips: 'test, tset',"),
    ("skip-upstream", "allowed-skips: test,", "allowed-skips: '[\"test\", \"detect\"]',"),
]


_CALLER = """
permissions: {contents: read, pull-requests: read, checks: read, statuses: read, actions: read}
jobs:
  update:
    uses: mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1
    secrets: {token: x}
  other: {uses: o/r/.github/workflows/gitleaks.yml@v1}
"""

#: (label, old, new) over _CALLER: '' = must stay clean, else exactly a caller-perms finding
_CALLER_MUTATIONS = [
    ("caller-perms", ", actions: read}", "}"),
    ("caller-perms", "permissions: {contents: read, pull-requests: read, checks: read, statuses: read, actions: read}\n", ""),
    ("caller-perms", "    secrets: {token: x}", "    permissions: {contents: read}\n    secrets: {token: x}"),
    ("caller-perms", "actions: read}", "actions: none}"),
    ("caller-perms", "mjdevaccount/ci-kit/.github/workflows/pr-autoupdate.yml@v1", "./.github/workflows/pr-autoupdate.yml"
     "\n    permissions: {contents: read}"),
    ("", "actions: read}", "actions: write}"),
    ("", "permissions: {contents: read, pull-requests: read, checks: read, statuses: read, actions: read}", "permissions: read-all"),
    ("", "pr-autoupdate.yml@v1", "pr-heal.yml@v1"),
    ("caller-event", "permissions: {contents", "on: {pull_request_target: {types: [auto_merge_enabled]}}\npermissions: {contents"),
    ("caller-event", "permissions: {contents", "on: [push, pull_request_target]\npermissions: {contents"),
    ("caller-event", "permissions: {contents", "on: pull_request_target\npermissions: {contents"),
    ("", "permissions: {contents", "on: {pull_request: {types: [auto_merge_enabled]}, push: {}}\npermissions: {contents"),
]


def selftest() -> list[str]:
    try:
        import yaml
    except ImportError:
        print(f"{GATE}: DID NOT FINISH LOOKING -- PyYAML missing; install ci-kit[workflow]", file=sys.stderr)
        raise SystemExit(2) from None

    fails: list[str] = []
    good = findings_in(yaml.safe_load(_GOOD)["jobs"], "good.yml")
    fails += [f"FALSE POSITIVE on the good workflow: {f}" for f in good]
    listed = _GOOD.replace("    runs-on: ubuntu-latest\n    steps:\n      - uses: re-actors",
                           "    runs-on: [ubuntu-latest]\n    steps:\n      - uses: re-actors")
    fails += [f"FALSE POSITIVE on runs-on: [ubuntu-latest]: {f}"
              for f in findings_in(yaml.safe_load(listed)["jobs"], "good.yml")]
    for label, old, new in _MUTATIONS:
        if old not in _GOOD:
            fails.append(f"mutation {label}: anchor missing from the fixture")
            continue
        got = findings_in(yaml.safe_load(_GOOD.replace(old, new))["jobs"], "bad.yml")
        if not got or not all(f.split(": ", 1)[1].startswith(f"{label} --") for f in got):
            fails.append(f"mutation {label}: want exactly that finding, got {got}")
    fails += [f"FALSE POSITIVE on the good caller: {f}" for f in caller_findings(yaml.safe_load(_CALLER), "good.yml")]
    for label, old, new in _CALLER_MUTATIONS:
        if old not in _CALLER:
            fails.append(f"caller mutation {label or 'clean'} ({new!r}): anchor missing from the fixture")
            continue
        got = caller_findings(yaml.safe_load(_CALLER.replace(old, new)), "bad.yml")
        if label and (len(got) != 1 or f": {label} --" not in got[0]):
            fails.append(f"caller mutation {new!r}: want one {label} finding, got {got}")
        elif not label and got:
            fails.append(f"caller mutation {new!r}: FALSE POSITIVE {got}")
    return fails


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog=GATE, description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=".", help="checkout root (default .)")
    ap.add_argument("--workflow", action="append", default=[],
                    help="workflow file, relative to --root; repeatable (default .github/workflows/ci.yml)")
    ap.add_argument("--callers", action="store_true",
                    help="the caller-perms rule only, over every TRACKED workflow (or each --workflow)")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)
    root = pathlib.Path(args.root)
    files = args.workflow or [".github/workflows/ci.yml"]

    def scan() -> list[str]:
        nonlocal files
        if args.callers and not args.workflow:
            files = sorted(discover.tracked([".github/workflows"], suffix=".yml", root=root)
                           + discover.tracked([".github/workflows"], suffix=".yaml", root=root))
            if not files:
                print(f"{GATE}: DID NOT FINISH LOOKING -- no tracked workflow under .github/workflows", file=sys.stderr)
                raise SystemExit(2)
        out: list[str] = []
        for rel in files:
            p = root / rel
            if not p.is_file():
                print(f"{GATE}: DID NOT FINISH LOOKING -- {rel} does not exist", file=sys.stderr)
                raise SystemExit(2)
            doc = load_doc(p, rel)
            if not args.callers:
                out += findings_in({str(k): (v if isinstance(v, dict) else {}) for k, v in doc["jobs"].items()}, rel)
            out += caller_findings(doc, rel)
        return out

    return site_lint.check(
        ["--selftest"] if args.selftest else [], gate=GATE, scan=scan, selftest=selftest,
        header=lambda n: (f"{GATE}: {n} finding(s) -- a caller cannot start, or is refused a read:" if args.callers
                          else f"{GATE}: {n} finding(s) -- a job here can skip GREEN, or is refused a permission:"),
        advice=(CALLER_ADVICE if args.callers else SKIP_ADVICE + CALLER_ADVICE),
        ok=lambda: f"{GATE}: OK -- {', '.join(files)}")


if __name__ == "__main__":
    raise SystemExit(main())
