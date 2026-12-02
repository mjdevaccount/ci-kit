"""ci-attest-verify -- the git pins a uv.lock holds are releases their producer ATTESTED, built from
the very commit the lock installs.

WHY. A consumer that pins a package by git tag (`{ git = ..., tag = "<pkg>-vX.Y.Z" }`) installs
whatever commit that tag names on the day it locks. The producer's release workflow signs SLSA
build provenance for every artifact it publishes (`actions/attest`, Sigstore); the provenance names
the signer workflow, the tag and the commit it built from. This tool joins the two halves: for
every (tag, commit) the lock pins from `--repo`, download that tag's release artifacts and run
`gh attestation verify` with `--signer-workflow` (built by the producer's release workflow),
`--source-ref refs/tags/<tag>` (from that tag) and `--source-digest <commit>` (from THE commit
this lock installs). A tag moved, a release built elsewhere, an artifact swapped, or a release
that was never attested all fail it.

The cryptography is GitHub CLI's (`gh attestation verify`, Sigstore public-good instance); this
module only decides WHAT to verify -- uv.lock read with `tomllib`, never regex.

  --since ISO   releases PUBLISHED before this instant predate the producer's attestation step:
                reported, not failed (exit 0). A release after it with no attestation is a finding.
                Without --since, every pinned release must verify.

Exit: 0 every pin verified (or predates --since) | 1 a pin failed verification, or its tag has no
release | 2 could not look (no lock, no `gh`, an API read that failed, nothing pinned from --repo).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

PROG = "ci-attest-verify"
ARTIFACTS = ("*.whl", "*.tar.gz")

Run = Callable[[list[str]], "tuple[int, str, str]"]


class Blind(Exception):
    """Could not look: exit 2, never read as clean."""


@dataclass(frozen=True)
class Pin:
    tag: str
    commit: str
    packages: tuple[str, ...]


def pins_from_lock(text: str, repo: str) -> list[Pin]:
    """Every distinct (tag, commit) the lock installs from github.com/<repo>, with its packages."""
    try:
        lock = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise Blind(f"uv.lock is not TOML: {e}") from e
    want = f"github.com/{repo.lower()}"
    seen: dict[tuple[str, str], list[str]] = {}
    for pkg in lock.get("package") or []:
        src = (pkg.get("source") or {}).get("git") if isinstance(pkg, dict) else None
        if not isinstance(src, str):
            continue
        u = urllib.parse.urlsplit(src)
        if f"{u.netloc}{u.path}".lower().removesuffix(".git") != want:
            continue
        tag = (urllib.parse.parse_qs(u.query).get("tag") or [""])[0]
        if not tag or not u.fragment:
            raise Blind(f"{pkg.get('name')}: {src} pins no tag or no locked commit (a branch or rev pin "
                        "has no release to verify): pin a tag")
        seen.setdefault((tag, u.fragment), []).append(str(pkg.get("name")))
    return [Pin(t, c, tuple(sorted(p))) for (t, c), p in sorted(seen.items())]


def _published(run: Run, repo: str, tag: str) -> dt.datetime | None:
    """The release's publish instant; None = the tag has no release (a finding, not blindness)."""
    rc, out, err = run(["gh", "release", "view", tag, "--repo", repo, "--json", "publishedAt"])
    if rc != 0:
        if "release not found" in err.lower():
            return None
        raise Blind(f"gh release view {tag}: {err.strip() or f'rc {rc}'}")
    try:
        return dt.datetime.fromisoformat(json.loads(out)["publishedAt"].replace("Z", "+00:00"))
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise Blind(f"gh release view {tag}: no publishedAt ({e})") from e


def verify_pin(run: Run, repo: str, workflow: str, pin: Pin, since: dt.datetime | None,
               workdir: pathlib.Path) -> tuple[str, str]:
    """('ok' | 'old' | 'bad', detail) for one pinned (tag, commit). Raises Blind when it cannot look."""
    published = _published(run, repo, pin.tag)
    if published is None:
        return "bad", f"{pin.tag}: no GitHub release -- nothing attested this tag (pins {', '.join(pin.packages)})"
    old = since is not None and published < since
    d = workdir / pin.tag
    d.mkdir(parents=True, exist_ok=True)
    pats = [x for p in ARTIFACTS for x in ("--pattern", p)]
    rc, _, err = run(["gh", "release", "download", pin.tag, "--repo", repo, "--dir", str(d), *pats])
    if rc != 0:
        raise Blind(f"gh release download {pin.tag}: {err.strip() or f'rc {rc}'}")
    files = sorted(p for p in d.iterdir() if p.is_file())
    if not files:
        return "bad", f"{pin.tag}: the release carries no wheel or sdist to verify"
    failed = []
    for f in files:
        rc, _, err = run(["gh", "attestation", "verify", str(f), "--repo", repo, "--signer-workflow", workflow,
                          "--source-ref", f"refs/tags/{pin.tag}", "--source-digest", pin.commit])
        if rc != 0:
            failed.append(f"{f.name}: {(err.strip().splitlines() or [f'rc {rc}'])[-1]}")
    if not failed:
        return "ok", f"{pin.tag} @ {pin.commit[:12]}: {len(files)} artifact(s) attested ({', '.join(pin.packages)})"
    if old:
        return "old", (f"{pin.tag}: published {published:%Y-%m-%d %H:%MZ}, before --since -- predates "
                       f"attestation, not verified ({', '.join(pin.packages)})")
    return "bad", f"{pin.tag} @ {pin.commit[:12]} ({', '.join(pin.packages)}): " + "; ".join(failed)


def _gh(cmd: list[str]) -> tuple[int, str, str]:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    return p.returncode, p.stdout, p.stderr


def audit(lock_text: str, repo: str, workflow: str, since: dt.datetime | None, run: Run) -> dict[str, list[str]]:
    pins = pins_from_lock(lock_text, repo)
    if not pins:
        raise Blind(f"the lock pins nothing from github.com/{repo}: nothing to verify (wrong --repo?)")
    got: dict[str, list[str]] = {"ok": [], "old": [], "bad": []}
    with tempfile.TemporaryDirectory(prefix="attest-") as tmp:
        for pin in pins:
            kind, detail = verify_pin(run, repo, workflow, pin, since, pathlib.Path(tmp))
            got[kind].append(detail)
    return got


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=PROG, description=__doc__.split("\n", 1)[0])
    ap.add_argument("--lock", type=pathlib.Path, default=pathlib.Path("uv.lock"))
    ap.add_argument("--repo", required=False, help="the producer, OWNER/NAME (its git pins are verified)")
    ap.add_argument("--signer-workflow", help="default: OWNER/NAME/.github/workflows/release.yml")
    ap.add_argument("--since", help="ISO instant: releases published before it predate attestation")
    ap.add_argument("--selftest", action="store_true")
    return ap


def main(argv: list[str] | None = None, run: Run = _gh) -> int:
    a = _parser().parse_args(argv)
    if a.selftest:
        from ci_kit.attest_verify_selftest import selftest
        fails = selftest()
        for x in fails:
            print(f"{PROG} selftest: {x}", file=sys.stderr)
        print(f"{PROG} selftest: {'FAILED' if fails else 'ok'}")
        return 1 if fails else 0
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    try:
        if not a.repo or a.repo.count("/") != 1:
            raise Blind("--repo OWNER/NAME is required")
        since = dt.datetime.fromisoformat(a.since.replace("Z", "+00:00")) if a.since else None
        if since is not None and since.tzinfo is None:
            raise Blind(f"--since {a.since}: give a timezone (Z or +00:00)")
        if run is _gh and shutil.which("gh") is None:
            raise Blind("the GitHub CLI (gh) is not on PATH: attestations cannot be verified")
        text = a.lock.read_text(encoding="utf-8")
        got = audit(text, a.repo, a.signer_workflow or f"{a.repo}/.github/workflows/release.yml", since, run)
    except (Blind, OSError, ValueError) as e:
        print(f"{PROG}: COULD NOT LOOK: {e}", file=sys.stderr)
        return 2
    for x in got["ok"]:
        print(f"verified  {x}")
    for x in got["old"]:
        print(f"::notice title={PROG}::{x}" if in_actions else f"predates  {x}")
    for x in got["bad"]:
        print(f"::error title={PROG}::{x}" if in_actions else f"FAILED    {x}")
    print(f"{PROG}: {a.repo} pins={sum(map(len, got.values()))} verified={len(got['ok'])} "
          f"predate={len(got['old'])} failed={len(got['bad'])}")
    return 1 if got["bad"] else 0


if __name__ == "__main__":
    sys.exit(main())
