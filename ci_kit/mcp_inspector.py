"""mcp_inspector -- the pinned MCP Inspector CLI, installed once per lockfile and asked for `tools/list`.

WHY THE INSPECTOR AND NOT A HAND-ROLLED CLIENT. Asking a server for its tools means the whole MCP
client side: `initialize`, the `initialized` notification, cursor pagination, stdio framing, the
HTTP and SSE transports, a connect deadline. The MCP project ships all of that as the Inspector
CLI (`@modelcontextprotocol/inspector`, `--cli --method tools/list`), so the kit runs it instead of
keeping a second client that has to follow every protocol revision. Measured on 2.17.0: it reads
every page, keeps every field the spec defines (`title`, `outputSchema`, `annotations`, `_meta`),
drops keys the spec does not define, and exits non-zero with a JSON error on stdout when the
server never answers.

PINNED BY LOCKFILE. `ci_kit/npm/mcp-inspector/package-lock.json` pins the Inspector and every
transitive package by version and integrity hash; `npm ci --ignore-scripts` installs exactly that
tree into `$CI_KIT_CACHE_DIR` (default `~/.cache/ci-kit`) under `mcp-inspector-<version>-<lock
digest>`, once, and renames it into place only when complete (a peer never sees half a tree).
Renovate moves the pin; the kit's own CI proves the new version still passes a known `tools/list`
through unchanged before any caller sees it. `$CI_KIT_MCP_INSPECTOR` names a launcher script to
use instead (offline runs, tests).

THE SERVER'S ENVIRONMENT. The Inspector starts a stdio server with a minimal environment (PATH,
HOME and a few more), NOT the caller's: a variable the server needs is passed explicitly, `NAME`
(inherit this process's value) or `NAME=VALUE` (`$VAR` or `${VAR}` in VALUE is expanded here;
an unset one exits 2, and `$$` is a literal `$`).
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import string
import subprocess
import sys
import tempfile
from collections.abc import Sequence

LOCK_DIR = pathlib.Path(__file__).parent / "npm" / "mcp-inspector"
PACKAGE = "@modelcontextprotocol/inspector"


class CouldNotLook(RuntimeError):
    """The Inspector could not be installed, or the server never answered: exit 2, never 0."""


def pinned_version() -> str:
    """The Inspector version the lockfile installs (the root package's resolved dependency)."""
    lock = json.loads((LOCK_DIR / "package-lock.json").read_text(encoding="utf-8"))
    return lock["packages"][f"node_modules/{PACKAGE}"]["version"]


def _cache_root() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CI_KIT_CACHE_DIR") or pathlib.Path.home() / ".cache" / "ci-kit")


def _launcher(prefix: pathlib.Path) -> pathlib.Path:
    """The CLI entry point, read from the installed package's own `bin` (never a guessed path)."""
    pkg_dir = prefix / "node_modules" / PACKAGE
    try:
        meta = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CouldNotLook(f"{PACKAGE} is not installed in {prefix}: {exc}") from None
    bins = (meta.get("bin") if isinstance(meta, dict) else None) or {}
    entry = bins.get("mcp-inspector") if isinstance(bins, dict) else None
    if not entry:
        raise CouldNotLook(f"{PACKAGE} declares no `mcp-inspector` bin in {pkg_dir / 'package.json'}")
    path = pkg_dir / entry
    if not path.is_file():
        raise CouldNotLook(f"{PACKAGE}'s `mcp-inspector` bin {path} is not a file")
    return path


def _set_aside(prefix: pathlib.Path) -> None:
    """A cache dir marked complete whose tree is broken: move it out of the way so it reinstalls."""
    aside = pathlib.Path(tempfile.mkdtemp(prefix=prefix.name + ".broken.", dir=prefix.parent))
    try:
        prefix.rename(aside / "tree")
    except OSError:
        pass  # a peer set it aside (or replaced it) first; the install below settles which tree wins
    shutil.rmtree(aside, ignore_errors=True)


def launcher(*, log: bool = True) -> pathlib.Path:
    """The pinned Inspector's launcher script, installed with `npm ci` on first use."""
    override = os.environ.get("CI_KIT_MCP_INSPECTOR")
    if override:
        path = pathlib.Path(override)
        if not path.is_file():
            raise CouldNotLook(f"$CI_KIT_MCP_INSPECTOR={override} is not a file")
        return path
    try:
        lock_bytes = (LOCK_DIR / "package-lock.json").read_bytes()
        version = pinned_version()
    except (OSError, KeyError, ValueError) as exc:
        raise CouldNotLook(f"the packaged Inspector lockfile is unreadable: {exc}") from None
    prefix = _cache_root() / f"mcp-inspector-{version}-{hashlib.sha256(lock_bytes).hexdigest()[:12]}"
    if (prefix / ".complete").is_file():
        try:
            return _launcher(prefix)
        except CouldNotLook as exc:
            if log:
                print(f"ci-mcp-contract: cached Inspector at {prefix} is broken ({exc}); reinstalling", file=sys.stderr)
            _set_aside(prefix)
    npm = shutil.which("npm")
    if npm is None:
        raise CouldNotLook("npm is not on PATH: the Inspector CLI needs Node.js (actions/setup-node)")
    if log:
        print(f"ci-mcp-contract: installing {PACKAGE} {version} into {prefix} (npm ci)", file=sys.stderr)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    stage = pathlib.Path(tempfile.mkdtemp(prefix=prefix.name + ".", dir=prefix.parent))
    try:
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(LOCK_DIR / name, stage / name)
        done = subprocess.run(
            [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund", "--loglevel=error"],
            cwd=stage, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
        )
        if done.returncode != 0:
            raise CouldNotLook(f"npm ci exited {done.returncode}: {(done.stderr or done.stdout).strip()[-1500:]}")
        _launcher(stage)  # the tree is usable before it is published
        (stage / ".complete").write_text(version + "\n", encoding="utf-8")
        try:
            stage.rename(prefix)
        except OSError:
            if not (prefix / ".complete").is_file():  # not a peer winning the same race
                raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CouldNotLook(f"could not install the Inspector: {type(exc).__name__}: {exc}") from None
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return _launcher(prefix)


def server_env(pairs: Sequence[str]) -> list[str]:
    """`NAME` -> `NAME=<this process's value>`; `NAME=VALUE` -> `$VAR`-expanded. Unset NAME = exit 2."""
    out = []
    for raw in pairs:
        name, eq, value = raw.partition("=")
        if not name or not name.replace("_", "").isalnum():
            raise CouldNotLook(f"--env {raw!r}: not NAME or NAME=VALUE")
        if not eq:
            if name not in os.environ:
                raise CouldNotLook(f"--env {name}: not set in this environment, so the server cannot inherit it")
            value = os.environ[name]
        else:
            try:  # an unset $VAR is a blind run, never the literal text `$VAR` handed to the server
                value = string.Template(value).substitute(os.environ)
            except KeyError as exc:
                raise CouldNotLook(f"--env {name}=...: ${exc.args[0]} is not set in this environment") from None
            except ValueError as exc:
                raise CouldNotLook(f"--env {name}=...: {exc} (write a literal $ as $$)") from None
        out.append(f"{name}={value}")
    return out


def list_tools(target: Sequence[str], *, env: Sequence[str] = (), cwd: str | None = None,
               timeout_s: float = 120.0) -> list[dict]:
    """Every tool the server serves, as the Inspector reports it. Raises CouldNotLook otherwise."""
    if not target:
        raise CouldNotLook("no server given: put the server command (or URL) after `--`")
    node = shutil.which("node")
    if node is None:
        raise CouldNotLook("node is not on PATH: the Inspector CLI needs Node.js (actions/setup-node)")
    argv = [node, str(launcher()), "--cli", "--method", "tools/list",
            "--connect-timeout", str(int(timeout_s * 1000))]
    for pair in server_env(env):
        argv += ["-e", pair]
    if cwd:
        argv += ["--cwd", cwd]
    argv += ["--", *target]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout_s + 30)
    except subprocess.TimeoutExpired:
        raise CouldNotLook(f"the Inspector did not finish within {timeout_s + 30:.0f}s") from None
    except OSError as exc:
        raise CouldNotLook(f"could not start the Inspector: {exc}") from None
    tail = "\n".join("    | " + ln for ln in (done.stderr or "").strip().splitlines()[-15:]) or "    | (no stderr)"
    if done.returncode != 0:
        raise CouldNotLook(f"the Inspector exited {done.returncode}: {done.stdout.strip()[:600]}\n"
                           f"  its stderr (the server's included):\n{tail}")
    try:
        doc = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise CouldNotLook(f"the Inspector printed no JSON ({exc}): {done.stdout.strip()[:300]}") from None
    tools = doc.get("tools") if isinstance(doc, dict) else None
    if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
        raise CouldNotLook(f"the Inspector's reply has no `tools` list: {done.stdout.strip()[:300]}")
    return tools
