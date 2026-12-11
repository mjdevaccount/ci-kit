"""The review gate's toolchain setup cannot hang -- must fire, both directions (v1.117.2).

On 2026-12-11 the sealed `model review` job hung in `Run actions/setup-node` (a stalled GitHub
release-CDN flow, no deadline) until the 45-min job timeout, twice (a consumer's runs 48729542032 and
48760002608): the one sealed runner held 45 min each time, and the cancel read as the PR's own hang
(redclass JUDGMENT), so nothing re-ran it. Now a STRICT `setup:` step fills the tool cache first
(ci_kit/node_prefetch.sh, ci_kit/uv_prefetch.sh, ci_kit/stall_fetch.sh) and a stall ends it red in
seconds-to-minutes with words redclass reads as MACHINERY.

These run the SHIPPED scripts in real bash against a local server that serves nodejs.org's layout the
way the WAN path did: the first connection trickles, a new one is fast. Proven: a stalled flow is cut
at the floor and a NEW connection installs Node in the layout setup-node's tc.find reads; a stall on
every try ends STRICT runs with exit 1 and the stall words, fast, and lax runs with exit 0; a checksum
mismatch ends without the stall words (a person's, not a rerun's); a cached major makes no request;
the workflow wires all of it before setup-uv / setup-node; and redclass calls the result MACHINERY.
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

from ci_kit import redclass

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ci_kit" / "node_prefetch.sh"
INSTALL = ROOT / "ci_kit" / "claude_code_install.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "review-gate.yml"
VER = "26.15.0"
FILE = f"node-v{VER}-linux-x64.tar.gz"
STALL_WORDS = re.search(r'^STALL_WORDS="([^"]+)"', (ROOT / "ci_kit" / "stall_fetch.sh").read_text(encoding="utf-8"),
                        re.M).group(1)


def _tarball() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for member, data in (("bin/node", b"#!/bin/sh\necho v" + VER.encode() + b"\n"),
                             ("bin/npm", b"#!/bin/sh\necho 11\n"),
                             ("pad", os.urandom(256 * 1024))):  # random: a trickle cannot finish in a window
            info = tarfile.TarInfo(f"node-v{VER}-linux-x64/{member}")
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _Dist:
    """nodejs.org/dist: `stall` archive connections (in order) trickle, the rest are fast."""

    def __init__(self, stall: int, sha: str | None = None) -> None:
        self.body = _tarball()
        self.sha = sha or hashlib.sha256(self.body).hexdigest()
        self.stall, self.archive_hits, self.requests = stall, 0, 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def _send(self, payload: bytes) -> None:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802
                outer.requests += 1
                if self.path == "/latest-v26.x/SHASUMS256.txt":
                    # the real file lists every platform; only linux-x64 .tar.gz is ours here
                    self._send((f"{'1' * 64}  node-v{VER}-darwin-arm64.tar.gz\n"
                                f"{outer.sha}  {FILE}\n"
                                f"{'2' * 64}  node-v{VER}-win-x64.zip\n").encode())
                    return
                if self.path != f"/v{VER}/{FILE}":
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


@pytest.fixture
def dist():
    made: list[_Dist] = []

    def make(stall: int, sha: str | None = None) -> _Dist:
        made.append(_Dist(stall, sha))
        return made[-1]

    yield make
    for d in made:
        d.close()


def _run(tmp: pathlib.Path, d: _Dist | None, **env: str) -> subprocess.CompletedProcess:
    cache, temp, shim = tmp / "toolcache", tmp / "temp", tmp / "shim"
    for p in (cache, temp, shim):
        p.mkdir(exist_ok=True)
    # no `xz` on PATH ahead of the real one would change the format; the server lists .tar.gz only,
    # and the script falls back to it whatever xz says
    e = {**os.environ, "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "RUNNER_TOOL_CACHE": cache.as_posix(),
         "RUNNER_TEMP": temp.as_posix(), "CI_KIT_NODE_DIST": d.url if d else "http://127.0.0.1:9",
         "CI_KIT_NODE_MAJOR": "26", "CI_KIT_NODE_SPEED_LIMIT": "100000", "CI_KIT_NODE_SPEED_TIME": "2",
         "CI_KIT_NODE_MAX_TIME": "20", "CI_KIT_NODE_ATTEMPTS": "3", **env}
    return subprocess.run([bash_path(), SCRIPT.as_posix()], env=e, capture_output=True, text=True, timeout=120)


def _entry(tmp: pathlib.Path) -> pathlib.Path:
    return tmp / "toolcache" / "node" / VER / "x64"


# ---- the script -----------------------------------------------------------------------------------

def test_a_stalled_flow_is_abandoned_and_a_new_one_installs(tmp_path, dist) -> None:
    d = dist(stall=1)
    t0 = time.monotonic()
    r = _run(tmp_path, d, CI_KIT_PREFETCH_STRICT="1")
    took = time.monotonic() - t0
    assert r.returncode == 0, r.stdout + r.stderr
    assert "::warning title=node-prefetch::attempt 1 of 3:" in r.stdout and "curl 28" in r.stdout, r.stdout
    assert "on attempt 2" in r.stdout, r.stdout
    assert d.archive_hits == 2  # two connections: the stalled one, then a NEW one
    assert took < 15, took      # cut at the floor, not ridden out: the trickle alone needs ~40 s
    e = _entry(tmp_path)
    assert (e / "bin" / "node").is_file() and (e / "bin" / "npm").is_file()
    assert e.with_name("x64.complete").is_file(), "tc.find needs the .complete marker"


def test_strict_stall_on_every_try_fails_fast_with_the_stall_words(tmp_path, dist) -> None:
    d = dist(stall=99)
    t0 = time.monotonic()
    r = _run(tmp_path, d, CI_KIT_PREFETCH_STRICT="1", CI_KIT_NODE_ATTEMPTS="2")
    took = time.monotonic() - t0
    assert r.returncode == 1, r.stdout + r.stderr
    assert d.archive_hits == 2
    assert "::error title=node-prefetch::gave up after 2 attempt(s)" in r.stdout, r.stdout
    assert STALL_WORDS in r.stdout
    assert took < 20, took
    assert not _entry(tmp_path).with_name("x64.complete").exists()
    # and the line it ends on is what redclass's NETWORK reads
    assert redclass.NETWORK.search(r.stdout)


def test_lax_stall_on_every_try_warns_and_leaves_setup_node_the_fallback(tmp_path, dist) -> None:
    d = dist(stall=99)
    r = _run(tmp_path, d, CI_KIT_NODE_ATTEMPTS="2")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "::warning title=node-prefetch::gave up after 2 attempt(s)" in r.stdout and "::error" not in r.stdout


def test_an_unreachable_dist_is_a_network_giveup(tmp_path) -> None:
    r = _run(tmp_path, None, CI_KIT_PREFETCH_STRICT="1", CI_KIT_NODE_ATTEMPTS="2")
    assert r.returncode == 1 and STALL_WORDS in r.stdout, r.stdout + r.stderr


def test_a_checksum_mismatch_is_not_called_a_stall(tmp_path, dist) -> None:
    d = dist(stall=0, sha="0" * 64)
    r = _run(tmp_path, d, CI_KIT_PREFETCH_STRICT="1", CI_KIT_NODE_ATTEMPTS="1")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "is not SHASUMS256.txt's" in r.stdout and STALL_WORDS not in r.stdout, r.stdout
    assert not redclass.NETWORK.search(r.stdout)  # a person's red, never a blind rerun
    assert not _entry(tmp_path).exists()


def test_a_cached_major_makes_no_request(tmp_path, dist) -> None:
    d = dist(stall=0)
    e = tmp_path / "toolcache" / "node" / "26.1.0" / "x64"
    (e / "bin").mkdir(parents=True)
    (e / "bin" / "node").write_text("#!/bin/sh\n", encoding="utf-8")
    (e / "bin" / "node").chmod(0o755)
    e.with_name("x64.complete").write_text("", encoding="utf-8")
    r = _run(tmp_path, d, CI_KIT_PREFETCH_STRICT="1")
    assert r.returncode == 0 and "already in the tool cache" in r.stdout, r.stdout + r.stderr
    assert d.requests == 0


def test_another_major_in_the_cache_is_not_a_hit(tmp_path, dist) -> None:
    d = dist(stall=0)
    e = tmp_path / "toolcache" / "node" / "24.9.0" / "x64"
    (e / "bin").mkdir(parents=True)
    (e / "bin" / "node").write_text("#!/bin/sh\n", encoding="utf-8")
    e.with_name("x64.complete").write_text("", encoding="utf-8")
    r = _run(tmp_path, d, CI_KIT_PREFETCH_STRICT="1")
    assert r.returncode == 0 and f"Node {VER} into the tool cache" in r.stdout, r.stdout + r.stderr


def test_a_bad_major_is_a_caller_error_in_both_modes(tmp_path) -> None:
    for strict in ("", "1"):
        r = _run(tmp_path, None, CI_KIT_NODE_MAJOR="lts", CI_KIT_PREFETCH_STRICT=strict)
        assert r.returncode == 1 and "is not a major version number" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize(("os_", "arch"), [("Windows", "X64"), ("macOS", "ARM64"), ("Linux", "ARM")])
def test_a_platform_it_does_not_serve_is_skipped(tmp_path, os_, arch) -> None:
    r = _run(tmp_path, None, RUNNER_OS=os_, RUNNER_ARCH=arch, CI_KIT_PREFETCH_STRICT="1")
    assert r.returncode == 0 and "skipped" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "toolcache" / "node").exists()


# ---- the Claude Code CLI install ------------------------------------------------------------------

def _npm_shim(tmp: pathlib.Path, body: str) -> dict:
    shim = tmp / "bin"
    shim.mkdir(exist_ok=True)
    (shim / "npm").write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
    (shim / "npm").chmod(0o755)
    temp = tmp / "temp"
    temp.mkdir(exist_ok=True)
    return {**os.environ, "SHIM": shim.as_posix(), "RUNNER_TEMP": temp.as_posix(),
            "GITHUB_PATH": (tmp / "ghpath").as_posix(), "CI_KIT_NPM_ATTEMPTS": "2", "CI_KIT_NPM_ATTEMPT_SECONDS": "2"}


def _install(env: dict) -> subprocess.CompletedProcess:
    # a drive path (C:/...) would split on its colon in PATH: cygpath where there is one (Git Bash)
    cmd = f'PATH="$(cygpath -u "$SHIM" 2>/dev/null || echo "$SHIM"):$PATH" bash "{INSTALL.as_posix()}"'
    return subprocess.run([bash_path(), "-c", cmd], env=env, capture_output=True, text=True, timeout=120)


def test_a_stalled_npm_is_retried_in_a_new_process_then_fails_with_the_stall_words(tmp_path) -> None:
    count = tmp_path / "count"
    env = _npm_shim(tmp_path, f'echo x >> "{count.as_posix()}"; sleep 30')
    t0 = time.monotonic()
    r = _install(env)
    took = time.monotonic() - t0
    assert r.returncode == 1, r.stdout + r.stderr
    assert len(count.read_text().splitlines()) == 2, "each attempt is a new npm process"
    assert "attempt 1 of 2: npm ci stalled" in r.stdout and STALL_WORDS in r.stdout, r.stdout + r.stderr
    assert redclass.NETWORK.search(r.stdout)
    assert took < 40, took  # 2 x the 2 s cap, + kill-after; the 30 s sleep is never ridden out


def test_a_lockfile_error_fails_at_once_without_the_stall_words(tmp_path) -> None:
    count = tmp_path / "count"
    env = _npm_shim(tmp_path, f'echo x >> "{count.as_posix()}"; echo "npm error code EUSAGE" >&2; exit 1')
    r = _install(env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert len(count.read_text().splitlines()) == 1, "a non-network failure is not retried"
    assert STALL_WORDS not in r.stdout + r.stderr


# ---- the workflow wiring --------------------------------------------------------------------------

def _review_steps() -> list[dict]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["review"]["steps"]


def _idx(steps: list[dict], pred) -> int:
    return next(i for i, s in enumerate(steps) if pred(s))


def test_the_review_job_fills_the_tool_cache_strictly_before_setup_uv_and_setup_node() -> None:
    steps = _review_steps()
    pre = _idx(steps, lambda s: "ci_kit/node_prefetch.sh" in str(s.get("run", "")))
    assert "ci_kit/uv_prefetch.sh" in steps[pre]["run"]
    uv = _idx(steps, lambda s: str(s.get("uses", "")).startswith("astral-sh/setup-uv@"))
    node = _idx(steps, lambda s: str(s.get("uses", "")).startswith("actions/setup-node@"))
    assert pre < uv and pre < node, "the cache must be filled BEFORE the actions look in it"
    s = steps[pre]
    assert s["env"]["CI_KIT_PREFETCH_STRICT"] == "1", "lax = setup-node gets the unbounded fetch back"
    assert str(s["env"]["CI_KIT_NODE_MAJOR"]) == str(steps[node]["with"]["node-version"]), \
        "a different major is a tool-cache MISS for setup-node"
    assert not s.get("continue-on-error"), "a stall must end the job here, not hand on to setup-node"
    assert s.get("if") == steps[uv].get("if") == steps[node].get("if")
    assert int(s["timeout-minutes"]) < 45


@pytest.mark.parametrize("script", ["ci_kit/node_prefetch.sh", "ci_kit/claude_code_install.sh"])
def test_each_bounded_setup_step_is_one_redclass_calls_setup(script) -> None:
    s = _review_steps()[_idx(_review_steps(), lambda s: script in str(s.get("run", "")))]
    assert redclass.SETUP_STEP.search(s["name"]), s["name"]
    assert not s.get("continue-on-error"), f"{s['name']}: a stall must fail HERE, not reach Review as BLIND"
    assert int(s["timeout-minutes"]) < 45


# ---- redclass reads the result --------------------------------------------------------------------

def _job(step: str) -> dict:
    return {"name": "reviewer / model review", "conclusion": "failure",
            "steps": [{"name": "Set up job", "conclusion": "success"},
                      {"name": step, "conclusion": "failure"},
                      {"name": "Review", "conclusion": "skipped"}]}


def test_a_stalled_setup_step_is_machinery() -> None:
    tail = f"::error title=node-prefetch::gave up after 3 attempt(s) on Node 26 -- {STALL_WORDS}"
    cls, why = redclass.job_class(_job("setup: uv + node into the tool cache, stall-bounded"), log_tail=tail)
    assert cls == redclass.MACHINERY, why


def test_a_setup_step_without_the_network_words_stays_judgment() -> None:
    tail = "::error title=node-prefetch::node-v26.tar.gz sha256 x is not SHASUMS256.txt's 'y'"
    cls, _ = redclass.job_class(_job("setup: uv + node into the tool cache, stall-bounded"), log_tail=tail)
    assert cls == redclass.JUDGMENT


def test_the_stall_words_in_a_non_setup_step_stay_judgment() -> None:
    # the PR's own step printing the phrase must not launder its failure into a rerun
    cls, _ = redclass.job_class(_job("Install"), log_tail=STALL_WORDS)
    assert cls == redclass.JUDGMENT
