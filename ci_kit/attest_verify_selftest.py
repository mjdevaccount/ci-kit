"""ci-attest-verify's selftest: a synthetic uv.lock and an in-process fake `gh` that answers release
view / download / attestation verify the way the real one does (rc + stderr), held to
verified = 0, tampered = 1, could not look = 2.

`FakeGh` is also the must-fire suite's world (tests/test_attest_verify_must_fire.py), so the two
cannot disagree about what gh answers.
"""
from __future__ import annotations

import contextlib
import io
import json
import pathlib
import tempfile

from ci_kit.attest_verify import main

REPO = "example-user/kit"
WORKFLOW = f"{REPO}/.github/workflows/release.yml"
LOCK = """version = 1
requires-python = ">=3.12"

[[package]]
name = "alpha"
version = "0.2.0"
source = { git = "https://github.com/example-user/kit?subdirectory=packages%2Falpha&tag=alpha-v0.2.0#aaaa1111" }

[[package]]
name = "beta"
version = "0.5.0"
source = { git = "https://github.com/example-user/kit?subdirectory=packages%2Fbeta&tag=alpha-v0.2.0#aaaa1111" }

[[package]]
name = "third"
version = "1.0.0"
source = { git = "https://github.com/example-user/kit?subdirectory=packages%2Fthird&tag=third-v1.0.0#cccc3333" }

[[package]]
name = "other"
version = "3.0.0"
source = { git = "https://github.com/someone/else?tag=v3.0.0#ffff0000" }

[[package]]
name = "requests"
version = "2.32.0"
source = { registry = "https://pypi.org/simple" }
"""


class FakeGh:
    """`releases`: tag -> {published, commit, assets: {name: bytes}}. An asset verifies when its
    bytes are in `attested` under the release's commit and tag; `fail` = a command prefix -> rc 1."""

    def __init__(self) -> None:
        self.releases = {
            "alpha-v0.2.0": {"published": "2026-12-03T00:00:00Z", "commit": "aaaa1111",
                             "assets": {"alpha-0.2.0-py3-none-any.whl": b"wheel-a", "alpha-0.2.0.tar.gz": b"sdist-a"}},
            "third-v1.0.0": {"published": "2026-12-04T00:00:00Z", "commit": "cccc3333",
                             "assets": {"third-1.0.0-py3-none-any.whl": b"wheel-c"}}}
        self.attested = {(b"wheel-a", "alpha-v0.2.0", "aaaa1111"), (b"sdist-a", "alpha-v0.2.0", "aaaa1111"),
                         (b"wheel-c", "third-v1.0.0", "cccc3333")}
        self.fail = ""
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> tuple[int, str, str]:
        self.calls.append(cmd)
        line = " ".join(cmd)
        if self.fail and line.startswith(self.fail):
            return 1, "", "error connecting to api.github.com"
        if cmd[:3] == ["gh", "release", "view"]:
            rel = self.releases.get(cmd[3])
            return (0, json.dumps({"publishedAt": rel["published"]}), "") if rel else (1, "", "release not found")
        if cmd[:3] == ["gh", "release", "download"]:
            rel = self.releases.get(cmd[3])
            if not rel:
                return 1, "", "release not found"
            d = pathlib.Path(cmd[cmd.index("--dir") + 1])
            for name, data in rel["assets"].items():
                (d / name).write_bytes(data)
            return 0, "", ""
        if cmd[:3] == ["gh", "attestation", "verify"]:
            data = pathlib.Path(cmd[3]).read_bytes()
            ref = cmd[cmd.index("--source-ref") + 1].removeprefix("refs/tags/")
            digest = cmd[cmd.index("--source-digest") + 1]
            ok = cmd[cmd.index("--signer-workflow") + 1] == WORKFLOW and (data, ref, digest) in self.attested
            return (0, "", "") if ok else (1, "", "Error: HTTP 404: Not Found (.../attestations/sha256:...)")
        return 1, "", f"unknown command {line}"


def run(world: FakeGh, lock: str = LOCK, extra: list[str] | None = None, out: io.StringIO | None = None) -> int:
    """main() over `world` with `lock` on disk; stdout + stderr land in `out` when given."""
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "uv.lock"
        p.write_text(lock, encoding="utf-8")
        sink = out if out is not None else io.StringIO()
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            return main(["--lock", str(p), "--repo", REPO, *(extra or [])], run=world)


def selftest() -> list[str]:
    fails = []
    if (rc := run(FakeGh())) != 0:
        fails.append(f"good: every pin attested exit {rc}, want 0")
    w = FakeGh()
    w.releases["third-v1.0.0"]["assets"]["third-1.0.0-py3-none-any.whl"] = b"wheel-c-TAMPERED"
    if (rc := run(w)) != 1:
        fails.append(f"bad: a swapped wheel exit {rc}, want 1")
    w = FakeGh()
    w.fail = "gh release view"
    if (rc := run(w)) != 2:
        fails.append(f"blind: a release read that failed exit {rc}, want 2")
    return fails
