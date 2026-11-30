"""ci-dep-closure: each image stage's dependency closure EQUALS its recorded baseline. A ratchet.

MOVED FROM a consumer (v1.67.0, `scripts/lint_dep_closure.py`). A dependency diet there took one
stage from 220 dists / 487 MB of wheels to 190 / 268 MB. Nothing had stopped that weight arriving:
a 151 MB library with one consumer and a 63 MB one with no importer each landed as a one-line
pyproject edit that every gate passed. This gate makes the next one a reviewed decision.

WHAT IS MEASURED (`ci_kit.lock_closure`): per `--stage`, the SET of dists its final `uv sync`
installs (uv.lock + the Dockerfile's group flags, markers evaluated for `--python` on manylinux
`--arch`) and the summed size of the wheel uv.lock records for each. A git source has no size in
the lock: it is listed as UNMEASURED by name, never summed as zero bytes -- its growth is visible
only as a change to that list (said, not hidden).

WHAT FAILS, BOTH WAYS (the baseline always equals reality, so a freed slot cannot be reused):
  - a dist ENTERS a stage (direct or transitive) or LEAVES it. A swap at equal size is a finding.
  - the wheel bytes leave a +/-`--band` around the frozen size (default 0.03): above = over budget,
    below = tighten. The band absorbs routine version bumps; a new 50 MB library does not fit it.
  - the UNMEASURED list differs, or a stage is in only one of baseline and build.
Either direction is fixed with `--write-baseline` in the same PR; the baseline diff is the record
a reviewer reads. Every run prints the per-stage table (and appends it to $GITHUB_STEP_SUMMARY).

  ci-dep-closure --stage NAME [--stage NAME ...] --python 3.14 --baseline FILE
                 [--arch x86_64] [--glibc 2.41] [--band 0.03] [--dockerfile Dockerfile]
                 [--lock uv.lock] [--pyproject pyproject.toml] [--root DIR] [--write-baseline]
                 [--selftest]

Exit 0 equal, 1 differs, 2 could not look (an unreadable input, a stage no `uv sync` reaches, a
`uv sync` flag it does not understand, no baseline file).
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from ci_kit import site_lint
from ci_kit.lock_closure import BuildInputs, CouldNotLook, Target, closure, stage_groups, stages

GATE = "ci-dep-closure"


def measure(inputs: BuildInputs, names: list[str], target: Target) -> dict[str, dict]:
    return {s.name: {"dists": sorted(s.dists), "wheel_bytes": s.wheel_bytes, "groups": s.groups,
                     "unmeasured": sorted(s.unsized)} for s in stages(inputs, names, target).values()}


def findings(now: dict[str, dict], base: dict[str, dict], band: float = 0.03) -> list[str]:
    out = []
    for stage in sorted(set(now) | set(base)):
        m, b = now.get(stage), base.get(stage)
        if m is None or b is None:
            out.append(f"[{stage}] is in {'the baseline' if m is None else 'the build'} only -- re-freeze")
            continue
        new, gone = sorted(set(m["dists"]) - set(b["dists"])), sorted(set(b["dists"]) - set(m["dists"]))
        if new:
            out.append(f"[{stage}] {len(new)} dist(s) ENTERED the stage: {new} -- a new dependency is "
                       "a decision; re-freeze in this PR and say why")
        if gone:
            out.append(f"[{stage}] {len(gone)} dist(s) LEFT the stage: {gone} -- tighten the baseline "
                       "(--write-baseline) so the freed room cannot be reused unseen")
        lo, hi = b["wheel_bytes"] * (1 - band), b["wheel_bytes"] * (1 + band)
        if not lo <= m["wheel_bytes"] <= hi:
            verb = "over budget" if m["wheel_bytes"] > hi else "shrank -- tighten the baseline"
            out.append(f"[{stage}] {m['wheel_bytes'] / 1e6:.1f} MB of wheels vs frozen "
                       f"{b['wheel_bytes'] / 1e6:.1f} MB (+/-{band:.0%}): {verb}")
        if m["unmeasured"] != b.get("unmeasured", []):
            out.append(f"[{stage}] UNMEASURED (no size in uv.lock) changed: "
                       f"{b.get('unmeasured', [])} -> {m['unmeasured']}")
    return out


def summary(now: dict[str, dict], base: dict[str, dict]) -> str:
    rows = ["| stage | groups | dists (baseline) | wheel MB (frozen) | unmeasured: no size in uv.lock |",
            "|---|---|---|---|---|"]
    for stage, m in sorted(now.items()):
        b = base.get(stage, {})
        rows.append(f"| {stage} | {', '.join(m['groups']) or '-'} | {len(m['dists'])} "
                    f"({len(b.get('dists', [])) or '?'}) | {m['wheel_bytes'] / 1e6:.1f} "
                    f"({b.get('wheel_bytes', 0) / 1e6:.1f}) | {len(m['unmeasured'])}: "
                    f"{', '.join(m['unmeasured']) or '-'} |")
    return "\n".join(rows)


def freeze(now: dict[str, dict]) -> dict[str, dict]:
    return {s: {"dists": m["dists"], "wheel_bytes": m["wheel_bytes"], "unmeasured": m["unmeasured"]}
            for s, m in now.items()}


def selftest() -> list[str]:
    fails: list[str] = []
    m = {"runtime": {"dists": ["a", "b", "g"], "wheel_bytes": 100_000_000, "groups": [], "unmeasured": ["g"]}}
    base = freeze(m)
    if findings(m, base):
        fails.append("ACCEPTS TOO LITTLE: the frozen measurement failed against itself")
    if findings({"runtime": {**m["runtime"], "wheel_bytes": 102_000_000}}, base):
        fails.append("a 2% version-bump growth failed (the band is 3%)")
    cases = {
        "canary dep (+1 dist, +50 MB)": ({"dists": ["a", "b", "c", "g"], "wheel_bytes": 150_000_000}, ("ENTERED", "over budget")),
        "a removal never re-frozen": ({"dists": ["a", "g"], "wheel_bytes": 60_000_000}, ("LEFT", "tighten")),
        "a swap at equal size": ({"dists": ["a", "c", "g"]}, ("ENTERED", "LEFT")),
        "an unmeasured source added": ({"dists": ["a", "b", "g", "h"], "unmeasured": ["g", "h"]}, ("UNMEASURED",)),
    }
    for label, (delta, want) in cases.items():
        got = " | ".join(findings({"runtime": {**m["runtime"], **delta}}, base))
        if not all(w in got for w in want):
            fails.append(f"ACCEPTS TOO MUCH: {label} did not report {want}: {got!r}")
    if not findings({"full": m["runtime"]}, base):
        fails.append("a stage missing from the baseline passed")
    lock = {"package": [
        {"name": "proj", "version": "0", "dependencies": [{"name": "a"}, {"name": "w", "marker": "sys_platform == 'win32'"}],
         "dev-dependencies": {"g": [{"name": "b", "extra": ["x"]}]}},
        {"name": "a", "version": "1", "wheels": [
            {"url": "https://h/a-1-cp314-cp314-manylinux_2_17_x86_64.whl", "size": 7},
            {"url": "https://h/a-1-cp314-cp314-win_amd64.whl", "size": 999}]},
        {"name": "b", "version": "1", "wheels": [{"url": "https://h/b-1-py3-none-any.whl", "size": 5}],
         "optional-dependencies": {"x": [{"name": "c"}]}},
        {"name": "c", "version": "1", "source": {"git": "https://h/c"}},
        {"name": "w", "version": "1", "wheels": [{"url": "https://h/w-1-py3-none-any.whl", "size": 50}]}]}
    st = closure(lock, "proj", ["g"], Target("3.14"))
    if st.dists != {"a": 7, "b": 5, "c": 0} or st.unsized != ["c"]:
        fails.append(f"closure over a fixture lock: got {st.dists} unsized={st.unsized} -- expected the "
                     "linux wheel for a, b via the group, c via b's extra (unmeasured), no win32-only w")
    df = ("FROM python AS base\nFROM base AS deps\nRUN uv sync --no-dev --group g --frozen && true\n"
          "FROM deps AS runtime\nRUN --mount=type=cache uv sync --no-dev --frozen\nFROM deps AS other\n")
    sg = stage_groups(df, ["dev", "g"], ["dev"])
    if sg.get("runtime") != [] or sg.get("other") != ["g"]:
        fails.append(f"Dockerfile group flags read wrong: {sg} (runtime's own sync is exact; other inherits deps)")
    return fails


def _glibc(v: str) -> tuple[int, int]:
    if not re.fullmatch(r"\d+\.\d+", v):
        raise CouldNotLook(f"--glibc {v!r}: expected MAJOR.MINOR, e.g. 2.41")
    a, b = v.split(".")
    return int(a), int(b)


def main(argv: Sequence[str] | None = None) -> int:
    ap = site_lint.args_parser(GATE, __doc__)
    ap.add_argument("--stage", action="append", default=[])
    ap.add_argument("--python", default="")
    ap.add_argument("--arch", default="x86_64")
    ap.add_argument("--glibc", default="2.41")
    ap.add_argument("--band", type=float, default=0.03)
    ap.add_argument("--baseline", type=Path, default=None)
    ap.add_argument("--dockerfile", default="Dockerfile")
    ap.add_argument("--lock", default="uv.lock")
    ap.add_argument("--pyproject", default="pyproject.toml")
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        return site_lint.selftest_exit(GATE, selftest)
    root = site_lint.gate_root(a.root)
    if not a.python or a.baseline is None or not a.stage:
        print(f"{GATE}: could not look -- name --python, --baseline and at least one --stage", file=sys.stderr)
        return 2
    baseline = site_lint.under(root, a.baseline)
    try:
        target = Target(a.python, a.arch, _glibc(a.glibc))
        now = measure(BuildInputs.read(root, lock=a.lock, pyproject=a.pyproject, dockerfile=a.dockerfile),
                      a.stage, target)
    except CouldNotLook as exc:
        print(f"{GATE}: could not look -- {exc}", file=sys.stderr)
        return 2
    if a.write_baseline:
        baseline.write_text(json.dumps(freeze(now), indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"{GATE}: wrote {a.baseline} -- commit it with the reason for the change")
        return 0

    def scan() -> list[str]:
        try:
            base = json.loads(baseline.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"{GATE}: could not look -- baseline {a.baseline}: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc
        text = summary(now, base)
        print(text)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
                fh.write(f"### Dependency closure per image stage (uv.lock)\n\n{text}\n\n")
        return findings(now, base, a.band)

    return site_lint.check(
        [], gate=GATE, scan=scan, selftest=selftest,
        advice=[f"  re-freeze ON PURPOSE: `{GATE} ... --write-baseline`, and say in the PR why the stage changed"],
        ok=lambda: (f"{GATE}: OK (every stage equals its baseline: dist set, wheel bytes within "
                    f"+/-{a.band:.0%}, unmeasured list)"))


if __name__ == "__main__":
    sys.exit(main())
