"""The Claude Code CLI's tarball cannot ride out a stalled flow -- must fire, both directions (v1.118.1).

On 2026-12-12 `setup: Claude Code CLI` took 385 s (a consumer's run 48921711376): `npm ci` has no
speed floor, so two attempts rode a stalled flow to their 180 s cap, each throwing its bytes away, and
the third took 5 s. Now ci_kit/npm_prefetch.sh fetches the locked tarballs into npm's cache first.

These run the SHIPPED scripts, with the real node and npm, against a local registry whose first
connections trickle. Proven: a stall is cut at the floor and the next connection RESUMES the bytes;
`npm ci` then installs with the registry gone, so the cache is what it read; only this platform's
packages are fetched; wrong bytes never reach the cache; a stall on every try ends at the deadline.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import subprocess
import time

import pytest
from _supervisor_sh import bash_path
from _trickle_server import TrickleServer, tarball

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ci_kit" / "npm_prefetch.sh"
PATH = "/tool/-/tool-1.0.0.tgz"
PKG = json.dumps({"name": "tool", "version": "1.0.0"}).encode()


def _sri(body: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(body).digest()).decode()


def _project(tmp: pathlib.Path, body: bytes, integrity: str | None = None) -> pathlib.Path:
    """A locked project: `tool`, and one package for an OS no runner has."""
    proj = tmp / "proj"
    proj.mkdir()
    root = {"name": "p", "version": "1.0.0", "dependencies": {"tool": "1.0.0"}}
    host = "https://registry.npmjs.org"
    (proj / "package.json").write_text(json.dumps(root), encoding="utf-8")
    (proj / "package-lock.json").write_text(json.dumps({
        "name": "p", "version": "1.0.0", "lockfileVersion": 3, "requires": True, "packages": {
            "": root,
            "node_modules/tool": {"version": "1.0.0", "resolved": host + PATH, "integrity": integrity or _sri(body)},
            "node_modules/tool-aix": {"version": "1.0.0", "resolved": host + "/tool-aix/-/tool-aix-1.0.0.tgz",
                                      "integrity": _sri(b"other"), "optional": True, "os": ["aix"]},
        }}), encoding="utf-8")
    return proj


@pytest.fixture
def registry():
    made: list[TrickleServer] = []

    def make(stall: int) -> TrickleServer:
        body = tarball("package", (("package.json", PKG),))
        made.append(TrickleServer(body, stall, None, lambda p: p == PATH, lambda _s, _p: None))
        return made[-1]

    yield make
    for s in made:
        s.close()


def _env(tmp: pathlib.Path, url: str, **env: str) -> dict:
    temp = tmp / "temp"
    temp.mkdir(exist_ok=True)
    return {**os.environ, "RUNNER_TEMP": temp.as_posix(), "npm_config_cache": (tmp / "cache").as_posix(),
            "npm_config_update_notifier": "false", "CI_KIT_NPM_REGISTRY": url, "CI_KIT_NPM_SPEED_LIMIT": "100000",
            "CI_KIT_NPM_SPEED_TIME": "2", "CI_KIT_NPM_PREFETCH_SECONDS": "60", **env}


def _prefetch(proj: pathlib.Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([bash_path(), SCRIPT.as_posix(), (proj / "package-lock.json").as_posix()],
                          env=env, capture_output=True, text=True, timeout=120)


def _npm_ci_offline(proj: pathlib.Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([bash_path(), "-c", "npm ci --offline --no-fund --no-audit"], cwd=proj, env=env,
                          capture_output=True, text=True, timeout=120)


def test_a_stall_is_cut_and_resumed_and_npm_ci_installs_from_the_cache(tmp_path, registry) -> None:
    srv = registry(stall=1)
    proj, env = _project(tmp_path, srv.body), _env(tmp_path, srv.url)
    assert _npm_ci_offline(proj, env).returncode != 0, "the control: nothing cached yet, so offline must fail"
    r = _prefetch(proj, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "connection 1 stalled or failed (curl 28" in r.stdout, r.stdout
    assert "1 tarball(s) in npm's cache after 1 cut connection(s)" in r.stdout, r.stdout
    assert srv.archive_hits == 2 and srv.requests == 2, "the aix package is not this platform's: never asked for"
    assert srv.resumed_at > 0, "the second connection must resume the bytes, not restart"
    done = _npm_ci_offline(proj, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (proj / "node_modules" / "tool" / "package.json").read_bytes() == PKG


def test_a_healthy_fetch_is_one_connection_and_no_warning(tmp_path, registry) -> None:
    srv = registry(stall=0)
    r = _prefetch(_project(tmp_path, srv.body), _env(tmp_path, srv.url))
    assert r.returncode == 0 and srv.archive_hits == 1, r.stdout + r.stderr
    assert "::warning" not in r.stdout


def test_a_stall_on_every_try_ends_at_the_deadline(tmp_path, registry) -> None:
    srv = registry(stall=99)
    t0 = time.monotonic()
    r = _prefetch(_project(tmp_path, srv.body), _env(tmp_path, srv.url, CI_KIT_NPM_PREFETCH_SECONDS="6"))
    took = time.monotonic() - t0
    assert r.returncode == 1, r.stdout + r.stderr
    assert "gave up on tool-1.0.0.tgz at the deadline" in r.stdout, r.stdout
    assert took < 25, took   # the trickle alone needs minutes


def test_bytes_that_are_not_the_locks_never_reach_the_cache(tmp_path, registry) -> None:
    srv = registry(stall=0)
    proj, env = _project(tmp_path, srv.body, integrity=_sri(b"not these bytes")), _env(tmp_path, srv.url)
    r = _prefetch(proj, env)
    assert r.returncode == 1 and "does not match the lock's sha512, twice" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "cache" / "_cacache").exists()


def test_an_unreadable_lock_is_said_and_not_a_success(tmp_path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "package-lock.json").write_text("{", encoding="utf-8")
    r = _prefetch(proj, _env(tmp_path, "http://127.0.0.1:9"))
    assert r.returncode == 1 and "could not read the tarballs out of" in r.stdout, r.stdout + r.stderr
