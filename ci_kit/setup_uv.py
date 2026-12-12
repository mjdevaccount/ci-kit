"""ci-setup-uv: every astral-sh/setup-uv step installs ONE exact, Renovate-annotated uv from GitHub.

WHY. With no `version:` input setup-uv resolves `latest`: it fetches a versions manifest on EVERY
job, before it looks in the runner's tool cache. A runner with a persistent tool cache still went
to the network each job, and a slow hop failed the job outright (`Manifest fetch failed` x2, then
`##[error]fetch failed`, 2026-11-30) -- a red that had nothing to do with the change under test.
An exact version is looked up in the tool cache first (src/setup-uv.ts tryGetFromToolCache): a hit
makes no request at all. A MISS still fetches the manifest, to find the download, so a runner whose
tool cache starts empty every job (an ephemeral or sealed runner) gains nothing from the pin there;
it needs uv seeded into its image or its tool cache.
The default download host is a mirror that once hung a job six minutes to its request timeout
where the retry from GitHub Releases took 26 s, so `download-from-astral-mirror: false` too.

A pin nobody bumps rots, so each pin carries the annotation the shared Renovate preset's
annotation manager reads (renovate/default.json5, "third-party version pinned under a ..."):

    - uses: astral-sh/setup-uv@vX.Y.Z
      with:
        download-from-astral-mirror: false
        # renovate: datasource=github-releases depName=astral-sh/uv
        version: "0.13.15"

RULES, per setup-uv step in every tracked workflow / composite action (`.github/**.yml|yaml` and a
root `action.yml|yaml`):

  unpinned     `version:` absent or not an exact X.Y.Z (`latest`, a range, an expression)
  unannotated  the file has fewer annotated `version:` lines than setup-uv steps as WRITTEN (an
               anchored step re-used by alias is one pin, checked once)
  mirror       `download-from-astral-mirror` is not `false`
  split        the repo's steps pin more than one uv version (Renovate moves one depName in one
               PR; two values mean a step it cannot see)

A step using the kit's own `.github/actions/setup-tools` needs no pin here: the kit pins that uv. It
counts as a setup-uv step SEEN, so a repo whose every step moved there passes.

  ci-setup-uv [--root DIR] [--selftest]

Exit 0 clean, 1 findings, 2 could not look (git cannot list the tree, a file is not YAML, or NO
setup-uv or setup-tools step was found: a repo that runs this gate has one, so zero means it looked elsewhere).
"""
from __future__ import annotations

import re
import sys
from collections.abc import Mapping, Sequence

from ci_kit import discover, site_lint

GATE = "ci-setup-uv"
ANNOTATION = "# renovate: datasource=github-releases depName=astral-sh/uv"
EXACT = re.compile(r"^\d+\.\d+\.\d+$")
USES = "astral-sh/setup-uv@"
KIT_ACTION = re.compile(r"^[\w.-]+/ci-kit/\.github/actions/setup-tools@\S+$")


def _steps(doc: object) -> list[dict]:
    """Every step of a workflow's jobs or a composite action's `runs:`."""
    if not isinstance(doc, dict):
        return []
    out = list(((doc.get("runs") or {}).get("steps")) or [])
    for job in (doc.get("jobs") or {}).values():
        if isinstance(job, dict):
            out += job.get("steps") or []
    return [s for s in out if isinstance(s, dict)]


def uv_steps(doc: object) -> list[dict]:
    return [s for s in _steps(doc) if str(s.get("uses", "")).startswith(USES)]


def kit_steps(doc: object) -> list[dict]:
    """Steps that take uv from the kit's setup-tools action: pinned there, nothing to check here."""
    return [s for s in _steps(doc) if KIT_ACTION.match(str(s.get("uses", "")))]


_USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*[\"']?" + re.escape(USES))


def _written(text: str) -> int:
    """setup-uv steps as WRITTEN: a YAML alias (`- *setup_uv`) re-uses an anchored step, so the
    parsed count overstates the pins a reader (and Renovate) sees in the text."""
    return sum(1 for ln in text.splitlines() if _USES_LINE.match(ln))


def _annotated(text: str) -> int:
    lines = text.splitlines()
    return sum(1 for i, ln in enumerate(lines[:-1])
               if ln.strip() == ANNOTATION and lines[i + 1].strip().startswith("version:"))


def faults(docs: Mapping[str, tuple[str, object]]) -> tuple[list[str], int]:
    """(findings, setup-uv + setup-tools steps seen) over {rel: (text, parsed)}."""
    out: list[str] = []
    versions: dict[str, list[str]] = {}
    n = 0
    for rel, (text, doc) in sorted(docs.items()):
        steps = uv_steps(doc)
        n += len(steps) + len(kit_steps(doc))
        for s in steps:
            w = s.get("with") or {}
            v = str(w.get("version", ""))
            if not EXACT.match(v):
                out.append(f"{rel}: unpinned -- setup-uv has no exact uv version ({v!r}); "
                           f"`latest` fetches a manifest every job")
            else:
                versions.setdefault(v, []).append(rel)
            if str(w.get("download-from-astral-mirror")).lower() != "false":
                out.append(f"{rel}: mirror -- setup-uv downloads from the Astral mirror; "
                           f"set `download-from-astral-mirror: false`")
        written = _written(text) if steps else 0
        got = _annotated(text) if steps else 0
        if got < written:
            out.append(f"{rel}: unannotated -- {written} setup-uv step(s) written, {got} `version:` line(s) "
                       f"under `{ANNOTATION}`")
    if len(versions) > 1:
        out.append("split -- setup-uv steps pin different uv versions: "
                   + "; ".join(f"{v} in {sorted(set(f))}" for v, f in sorted(versions.items())))
    return out, n


def _is_subject(rel: str) -> bool:
    return rel.startswith(".github/") or rel in ("action.yml", "action.yaml")


def load(root) -> dict[str, tuple[str, object]]:
    try:
        import yaml
    except ImportError:
        print(f"{GATE}: could not look: PyYAML missing; install ci-kit[workflow]")
        raise SystemExit(2) from None
    rels = [r for sfx in (".yml", ".yaml") for r in discover.tracked(["."], suffix=sfx, root=root)]
    docs = {}
    for rel in sorted(r for r in rels if _is_subject(r)):
        text = site_lint.read_source(root / rel, rel, gate=GATE)
        try:
            docs[rel] = (text, yaml.safe_load(text))
        except yaml.YAMLError as e:
            print(f"{GATE}: could not look: {rel} is not YAML: {e}")
            raise SystemExit(2) from None
    return docs


_GOOD = f"""jobs:
  a:
    steps:
      - uses: {USES}v10.4.0
        with:
          download-from-astral-mirror: false
          {ANNOTATION}
          version: "0.13.10"
"""


def selftest() -> list[str]:
    """Both directions on inputs built here (no yaml needed: the parsed shape is spelled out)."""
    def doc(w: dict) -> dict:
        return {"jobs": {"a": {"steps": [{"uses": f"{USES}v10.4.0", "with": w}]}}}

    good_w = {"download-from-astral-mirror": False, "version": "0.13.10"}
    f = []
    got, n = faults({"ok.yml": (_GOOD, doc(good_w))})
    if got or n != 1:
        f.append(f"a pinned, annotated, mirror-off step should be clean (1 step), got {got} ({n})")
    bare = f"jobs:\n  a:\n    steps:\n      - uses: {USES}v10.4.0\n"
    got, _ = faults({"bad.yml": (bare, doc({"python-version": "3.14"}))})
    if [g.split(" -- ")[0] for g in got] != ["bad.yml: unpinned", "bad.yml: mirror", "bad.yml: unannotated"]:
        f.append(f"a bare step should be unpinned + mirror + unannotated, got {got}")
    got, _ = faults({"ok.yml": (_GOOD, doc(good_w)),
                     "b.yml": (_GOOD.replace("0.13.10", "0.1.0"), doc({**good_w, "version": "0.1.0"}))})
    if not any(g.startswith("split") for g in got):
        f.append(f"two pinned versions should be a split, got {got}")
    got, _ = faults({"r.yml": (_GOOD, doc({**good_w, "version": ">=0.13"}))})
    if not any("unpinned" in g for g in got):
        f.append(f"a range is not an exact pin, got {got}")
    return f


def main(argv: Sequence[str] | None = None) -> int:
    ap = site_lint.args_parser(GATE, __doc__)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.selftest:
        return site_lint.selftest_exit(GATE, selftest)
    root = site_lint.gate_root(a.root)
    seen = {"files": 0, "steps": 0}

    def scan() -> list[str]:
        docs = load(root)
        out, n = faults(docs)
        if n == 0:
            print(f"{GATE}: could not look: no {USES} or setup-tools step in {len(docs)} tracked workflow/action "
                  f"file(s) under {root} -- a repo that runs this gate has one")
            raise SystemExit(2)
        seen.update(files=len(docs), steps=n)
        return out

    return site_lint.check(
        [], gate=GATE, scan=scan, selftest=selftest,
        advice=[f"  fix: `download-from-astral-mirror: false`, then `{ANNOTATION}` directly above "
                f"an exact `version: \"X.Y.Z\"`, one version repo-wide"],
        ok=lambda: f"{GATE}: OK ({seen['steps']} setup-uv step(s) in {seen['files']} file(s), one exact "
                   f"annotated uv version, GitHub downloads)")


if __name__ == "__main__":
    sys.exit(main())
