"""ci_kit/uv_prefetch.sh bounds a stalled uv download -- must fire, both directions (v1.113.2).

On 2026-12-06 a stalled release-CDN flow held a consumer's ci-green advance inside the composite's
setup-uv until the job timeout cancelled it: setup-uv has no stall timeout and a composite step
takes no timeout-minutes. action.yml now runs uv_prefetch.sh first. These tests run the SHIPPED
script in real bash against a local server that serves the release the way the WAN path did: the
first connection trickles, a new one is fast. Proven here: the stalled flow is abandoned at the
speed floor and a NEW connection installs uv in the tool-cache layout setup-uv reads (<cache>/uv/
<ver>/<arch>/uv + <arch>.complete); a bad checksum or a stall on every try leaves NO cache entry
(setup-uv then downloads as before); a cached version makes no request; and every path exits 0.
"""
from __future__ import annotations

import hashlib
import io
import os
import pathlib
import re
import subprocess
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from _supervisor_sh import bash_path

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ci_kit" / "uv_prefetch.sh"
ACTION = ROOT / "action.yml"
NAME = "uv-x86_64-unknown-linux-gnu"


def _pin() -> str:
    doc = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    step = next(s for s in doc["runs"]["steps"] if str(s.get("uses", "")).startswith("astral-sh/setup-uv@"))
    return str(step["with"]["version"])


def _tarball() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        # `pad`: random, so the archive stays large compressed and a trickle cannot finish in a window
        for member, data in (("uv", b"#!/bin/sh\necho fake uv\n"), ("uvx", b"#!/bin/sh\necho fake uvx\n"),
                             ("pad", os.urandom(256 * 1024))):
            info = tarfile.TarInfo(f"{NAME}/{member}")
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _Release:
    """A release server: `stall` connections (in order) trickle the archive, the rest are fast."""

    def __init__(self, stall: int, sha: str | None = None) -> None:
        self.body = _tarball()
        self.sha = sha or hashlib.sha256(self.body).hexdigest()
        self.stall, self.archive_hits, self.requests = stall, 0, 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                outer.requests += 1
                if self.path.endswith(".tar.gz.sha256"):
                    payload = f"{outer.sha}  {NAME}.tar.gz\n".encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if not self.path.endswith(f"/{NAME}.tar.gz"):
                    self.send_error(404)
                    return
                outer.archive_hits += 1
                self.send_response(200)
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                try:
                    if outer.archive_hits <= outer.stall:
                        for i in range(0, len(outer.body), 64):  # ~640 B/s: far under any floor
                            self.wfile.write(outer.body[i:i + 64])
                            self.wfile.flush()
                            time.sleep(0.1)
                    else:
                        self.wfile.write(outer.body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _run(tmp: pathlib.Path, rel: _Release | None, **env: str) -> subprocess.CompletedProcess:
    cache, temp = tmp / "toolcache", tmp / "temp"
    cache.mkdir(exist_ok=True)
    temp.mkdir(exist_ok=True)
    e = {**os.environ, "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "RUNNER_TOOL_CACHE": cache.as_posix(),
         "RUNNER_TEMP": temp.as_posix(), "CI_KIT_UV_RELEASES": rel.url if rel else "http://127.0.0.1:9",
         "CI_KIT_UV_SPEED_LIMIT": "100000", "CI_KIT_UV_SPEED_TIME": "2", "CI_KIT_UV_MAX_TIME": "20",
         "CI_KIT_UV_ATTEMPTS": "3", **env}
    return subprocess.run([bash_path(), SCRIPT.as_posix()], env=e, capture_output=True, text=True, timeout=120)


def _entry(tmp: pathlib.Path) -> pathlib.Path:
    return tmp / "toolcache" / "uv" / _pin() / "x86_64"


@pytest.fixture
def release():
    made: list[_Release] = []

    def make(stall: int, sha: str | None = None) -> _Release:
        made.append(_Release(stall, sha))
        return made[-1]

    yield make
    for r in made:
        r.close()


def test_action_runs_the_prefetch_before_setup_uv() -> None:
    steps = yaml.safe_load(ACTION.read_text(encoding="utf-8"))["runs"]["steps"]
    pre = next(i for i, s in enumerate(steps) if "ci_kit/uv_prefetch.sh" in str(s.get("run", "")))
    uv = next(i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("astral-sh/setup-uv@"))
    assert pre < uv, "the prefetch must fill the tool cache BEFORE setup-uv looks in it"


def test_the_script_reads_the_setup_uv_pin(tmp_path, release) -> None:
    # the script's version is the one setup-uv looks up: a different one would be a cache MISS
    rel = release(stall=0)
    r = _run(tmp_path, rel)
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(rf"uv {re.escape(_pin())} into the tool cache", r.stdout), r.stdout


def test_a_stalled_flow_is_abandoned_and_a_new_one_installs(tmp_path, release) -> None:
    rel = release(stall=1)
    t0 = time.monotonic()
    r = _run(tmp_path, rel)
    took = time.monotonic() - t0
    assert r.returncode == 0, r.stdout + r.stderr
    assert "::warning title=uv-prefetch::attempt 1 of 3:" in r.stdout and "curl 28" in r.stdout, r.stdout
    assert "on attempt 2" in r.stdout, r.stdout
    assert rel.archive_hits == 2  # two connections: the stalled one, then a NEW one
    # the stall was cut at the floor, not ridden out: the trickle alone needs ~45 s
    assert took < 15, took
    d = _entry(tmp_path)
    assert (d / "uv").is_file() and (d / "uvx").is_file()
    assert d.with_name("x86_64.complete").is_file(), "tc.find needs the .complete marker"


def test_a_stall_on_every_try_leaves_no_entry(tmp_path, release) -> None:
    rel = release(stall=99)
    r = _run(tmp_path, rel, CI_KIT_UV_ATTEMPTS="2")
    assert r.returncode == 0, r.stdout + r.stderr  # setup-uv stays the fallback
    assert rel.archive_hits == 2
    assert "gave up after 2 attempt(s)" in r.stdout
    assert not _entry(tmp_path).with_name("x86_64.complete").exists()


def test_a_checksum_mismatch_leaves_no_entry(tmp_path, release) -> None:
    rel = release(stall=0, sha="0" * 64)
    r = _run(tmp_path, rel, CI_KIT_UV_ATTEMPTS="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "sha256" in r.stdout and "is not the release's" in r.stdout, r.stdout
    assert not _entry(tmp_path).exists()


def test_a_cached_version_makes_no_request(tmp_path, release) -> None:
    rel = release(stall=0)
    d = _entry(tmp_path)
    d.mkdir(parents=True)
    (d / "uv").write_text("#!/bin/sh\n", encoding="utf-8")
    (d / "uv").chmod(0o755)
    d.with_name("x86_64.complete").write_text("", encoding="utf-8")
    r = _run(tmp_path, rel)
    assert r.returncode == 0 and "already in the tool cache" in r.stdout, r.stdout + r.stderr
    assert rel.requests == 0


@pytest.mark.parametrize(("os_", "arch"), [("Windows", "X64"), ("macOS", "ARM64"), ("Linux", "ARM")])
def test_a_platform_it_does_not_serve_is_skipped(tmp_path, os_, arch) -> None:
    r = _run(tmp_path, None, RUNNER_OS=os_, RUNNER_ARCH=arch)
    assert r.returncode == 0 and "skipped" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "toolcache" / "uv").exists()
