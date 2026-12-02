"""ci-repo-settings-audit: an account's repositories' security settings, DECLARED, and held to live.

WHY. A repository's security switches (secret scanning, push protection, Dependabot alerts,
private vulnerability reporting, immutable releases, CodeQL default setup, even its visibility)
change on a settings page, which no commit, run or log records. A switch turned off by hand -- or
never turned on for a repository created last week -- fails OPEN: nothing that depended on it
turns red, it simply stops seeing. This makes the intended state a file under review and the
difference from live a red run. It is ci-app-audit's sibling (the same exit contract, transport
and pagination, ci_kit/github_apps.py) for repositories instead of Apps.

THE MANIFEST (YAML or JSON):

    owner: example-user                 # the account whose repositories are audited
    every_repo:                         # held on every declared repository
      vulnerability_alerts: true
      dependabot_security_updates: false
    public_repos:                       # added for every repository DECLARED public
      secret_scanning: true
      secret_scanning_push_protection: true
    repos:                              # EVERY non-archived repository, each with its visibility
      lib-a: {visibility: public, immutable_releases: true, code_scanning: [actions, python]}
      app-b: {visibility: private}

A repository's own keys win over `public_repos`, which wins over `every_repo`. A live repository
the manifest does not name is drift (a new repository starts with every switch off); a declared
one that is gone or archived is drift too. Archived repositories are read-only and skipped.

SETTINGS (each read only where declared):
  visibility                       public | private | internal  (GET /repos/O/R)
  vulnerability_alerts             bool  (GET .../vulnerability-alerts: 204 on, 404 off)
  secret_scanning, secret_scanning_push_protection, secret_scanning_non_provider_patterns,
  secret_scanning_validity_checks  bool  (GET /repos/O/R .security_and_analysis.<key>.status;
                                   public repositories, or private ones with paid GHAS)
  dependabot_security_updates      bool  (GET .../automated-security-fixes .enabled)
  private_vulnerability_reporting  bool  (GET .../private-vulnerability-reporting .enabled)
  immutable_releases               bool  (GET .../immutable-releases .enabled)
  code_scanning                    false | [languages]  (GET .../code-scanning/default-setup)

THE TOKEN (`--token-env`, default GH_TOKEN then GITHUB_TOKEN; never argv, never printed) needs
Administration READ on every repository (an App installation token, or the owner's own token).
The repository list is the installation's (GET /installation/repositories), else the owner's
(GET /user/repos?affiliation=owner) for a user token.

Exit 0 clean, 1 drift, 2 could not look (the manifest unreadable or invalid, a list or setting read
that failed, a declared security_and_analysis key GitHub did not return). `--validate` is the
pre-merge half: the manifest parsed, no network (invalid = 1, unreadable = 2).

    ci-repo-settings-audit --manifest ci/github-repo-settings.yml [--token-env VAR] [--validate] [--selftest]

Libraries checked (v1.89.0): github/safe-settings and probot/settings APPLY settings from a repo
(a hosted App with write access; no read-only audit, no exit contract); the Terraform GitHub
provider's github_repository covers security_and_analysis and vulnerability_alerts but needs state
and a plan job, and has no immutable-releases or private-vulnerability-reporting attribute;
OpenSSF Allstar enforces policies for organizations, not a personal account. The read, the
comparison and the exit contract are this module, on github_apps' transport.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from dataclasses import dataclass

from ci_kit import github_apps as ga
from ci_kit.github_apps import Blind, HTTPStatus, Invalid, Transport

PROG = "ci-repo-settings-audit"
SA_KEYS = ("secret_scanning", "secret_scanning_push_protection", "secret_scanning_non_provider_patterns",
           "secret_scanning_validity_checks")
ENABLED_PATHS = {"private_vulnerability_reporting": "private-vulnerability-reporting",
                 "immutable_releases": "immutable-releases",
                 # not security_and_analysis: GitHub returns that null on a private repo without GHAS
                 "dependabot_security_updates": "automated-security-fixes"}
BOOL_KEYS = (*SA_KEYS, "vulnerability_alerts", *ENABLED_PATHS)
VISIBILITIES = ("public", "private", "internal")
TOP_KEYS = {"owner", "every_repo", "public_repos", "repos"}

Value = bool | str | tuple[str, ...]


@dataclass(frozen=True)
class Manifest:
    owner: str
    repos: dict[str, dict[str, Value]]  # lower-cased name -> the merged, declared settings


def _settings(raw: object, where: str, need_visibility: bool) -> dict[str, Value]:
    if raw is None and not need_visibility:
        return {}
    if not isinstance(raw, dict):
        raise Invalid(f"{where}: must be a mapping of settings")
    out: dict[str, Value] = {}
    for k, v in raw.items():
        if k in BOOL_KEYS:
            if not isinstance(v, bool):
                raise Invalid(f"{where}: {k} must be true or false, got {v!r}")
            out[k] = v
        elif k == "visibility":
            if not need_visibility:
                raise Invalid(f"{where}: visibility is declared per repository, not in a shared block")
            if v not in VISIBILITIES:
                raise Invalid(f"{where}: visibility must be one of {', '.join(VISIBILITIES)}, got {v!r}")
            out[k] = v
        elif k == "code_scanning":
            if v is False:
                out[k] = False
            elif isinstance(v, list) and v and all(isinstance(x, str) and x for x in v):
                out[k] = tuple(sorted({x.lower() for x in v}))
            else:
                raise Invalid(f"{where}: code_scanning must be false or a non-empty list of languages")
        else:
            raise Invalid(f"{where}: unknown setting {k!r}")
    if need_visibility and "visibility" not in out:
        raise Invalid(f"{where}: visibility is required (a repository flipped public is drift)")
    return out


def parse_manifest(data: object) -> Manifest:
    if not isinstance(data, dict):
        raise Invalid("the manifest must be a mapping")
    extra = set(data) - TOP_KEYS
    if extra:
        raise Invalid(f"unknown top-level key(s) {', '.join(sorted(map(str, extra)))}")
    owner = data.get("owner")
    if not isinstance(owner, str) or not owner:
        raise Invalid("`owner` (the account) is required")
    every = _settings(data.get("every_repo"), "every_repo", False)
    public = _settings(data.get("public_repos"), "public_repos", False)
    repos = data.get("repos")
    if not isinstance(repos, dict) or not repos:
        raise Invalid("`repos` must be a non-empty mapping: every non-archived repository, by name")
    out: dict[str, dict[str, Value]] = {}
    for name, raw in repos.items():
        if not isinstance(name, str) or not name:
            raise Invalid(f"repos: {name!r} is not a repository name")
        if name.lower() in out:
            raise Invalid(f"repos: {name} is declared twice")
        own = _settings(raw, f"repos.{name}", True)
        out[name.lower()] = {**every, **(public if own["visibility"] == "public" else {}), **own}
    return Manifest(owner, out)


def load_manifest(path: pathlib.Path) -> Manifest:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise Blind(f"manifest {path}: {type(e).__name__}: {e}") from e
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            import yaml  # the `apps` extra
            data = yaml.safe_load(text)
    except ImportError as e:
        raise Blind("reading a YAML manifest needs PyYAML (install ci-kit[apps])") from e
    except Exception as e:  # noqa: BLE001 -- JSONDecodeError, yaml.YAMLError: the file is not a manifest
        raise Invalid(f"manifest {path}: {type(e).__name__}: {e}") from e
    return parse_manifest(data)


# ── the live read ────────────────────────────────────────────────────────────────────────────────
def list_repos(call: Transport, owner: str, token: str) -> tuple[dict[str, dict], str]:
    """(lower name -> repo object, where the list came from). Non-archived, the owner's only."""
    try:
        head = call("GET", "/installation/repositories?per_page=1", token, None)
        sel = head.get("repository_selection") if isinstance(head, dict) else None
        if sel != "all":
            # a `selected` installation never gains a new repository: the undeclared-repo check
            # would go quiet on exactly the repository that starts with every switch off
            raise Blind(f"the token's installation covers repository_selection={sel!r}, not all: "
                        "a repository outside it would never be flagged as undeclared")
        got, src = ga.pages(call, "/installation/repositories", token, "repositories"), "installation"
    except HTTPStatus as e:
        if e.code not in (401, 403, 404):
            raise
        got, src = ga.pages(call, "/user/repos?affiliation=owner", token, None), "owner token"
    mine = [r for r in got if str((r.get("owner") or {}).get("login") or "").lower() == owner.lower()]
    if not mine:
        raise Blind(f"the {src} list holds no repository of {owner}: nothing to audit")
    return {str(r.get("name") or "").lower(): r for r in mine if not r.get("archived")}, src


def _enabled_flag(call: Transport, path: str, token: str) -> bool:
    got = call("GET", path, token, None)
    if not isinstance(got, dict) or not isinstance(got.get("enabled"), bool):
        raise Blind(f"GET {path}: no `enabled` in the answer")
    return got["enabled"]


def read_setting(call: Transport, owner: str, repo: dict, key: str, token: str) -> Value:
    """One setting of one repository, live. Raises Blind when it cannot be read."""
    base = f"/repos/{owner}/{repo['name']}"
    if key == "visibility":
        return str(repo.get("visibility") or ("private" if repo.get("private") else "public"))
    if key in SA_KEYS:
        sa = repo.get("security_and_analysis")
        if not isinstance(sa, dict):
            raise Blind("GitHub returned no security_and_analysis (the token lacks admin read, or the "
                        "repository is private without GHAS: declare secret scanning on public ones only)")
        st = (sa.get(key) or {}).get("status") if isinstance(sa.get(key), dict) else None
        if st not in ("enabled", "disabled"):
            raise Blind(f"{key} is not offered on this repository (declared, not returned)")
        return st == "enabled"
    if key == "vulnerability_alerts":
        try:
            call("GET", f"{base}/vulnerability-alerts", token, None)
            return True
        except HTTPStatus as e:
            if e.code == 404:
                return False
            raise
    if key in ENABLED_PATHS:
        try:
            return _enabled_flag(call, f"{base}/{ENABLED_PATHS[key]}", token)
        except HTTPStatus as e:
            # GitHub documents automated-security-fixes as 404 "if Dependabot is not enabled": with
            # alerts off, security updates are off -- an answer, not a failed read
            if e.code == 404 and key == "dependabot_security_updates":
                return False
            raise
    if key == "code_scanning":
        got = call("GET", f"{base}/code-scanning/default-setup", token, None)
        if not isinstance(got, dict) or got.get("state") not in ("configured", "not-configured"):
            raise Blind(f"GET {base}/code-scanning/default-setup: no state in the answer")
        if got["state"] == "not-configured":
            return False
        return tuple(sorted({str(x).lower() for x in got.get("languages") or ()}))
    raise Invalid(f"no reader for setting {key!r}")


def _show(v: Value) -> str:
    if isinstance(v, bool):
        return "on" if v else "off"
    return "[" + ", ".join(v) + "]" if isinstance(v, tuple) else str(v)


def audit(m: Manifest, call: Transport, token: str) -> tuple[list[str], list[str], list[str]]:
    """(drift findings, notes, blind). One repository unread never hides another's findings."""
    live, src = list_repos(call, m.owner, token)
    findings = [f"{n}: live ({live[n].get('visibility', '?')}) and NOT DECLARED -- its settings are nobody's"
                for n in sorted(set(live) - set(m.repos))]
    findings += [f"{n}: declared, not live (gone, renamed or archived)" for n in sorted(set(m.repos) - set(live))]
    blind: list[str] = []
    checked = 0
    for name in sorted(set(m.repos) & set(live)):
        repo = live[name]
        full: dict | Blind | None = None  # the full repository object, read once, for the SA keys
        rname = str(repo.get("name") or name)
        for key, want in sorted(m.repos[name].items()):
            # per KEY, not per repository: one unreadable setting must not hide the others' drift
            try:
                if key in SA_KEYS:
                    if isinstance(full, Blind):
                        raise full  # the repository object was unreadable: never re-GET per key
                    if full is None:
                        full = {**repo, **_obj(call("GET", f"/repos/{m.owner}/{rname}", token, None))}
                    got = read_setting(call, m.owner, full, key, token)
                else:
                    got = read_setting(call, m.owner, repo, key, token)
            except Blind as e:
                if key in SA_KEYS and full is None:
                    full = e
                blind.append(f"{rname}: {key}: {e}")
                continue
            checked += 1
            if got != want:
                findings.append(f"{rname}: {key} declared {_show(want)}, live {_show(got)}")
    notes = [f"{len(live)} live repositories of {m.owner} (from the {src} list), {len(m.repos)} declared, "
             f"{checked} setting(s) read"]
    return findings, notes, blind


def _obj(got: object) -> dict:
    if not isinstance(got, dict):
        raise Blind("GET /repos/O/R: not an object")
    return got


# ── the CLI ──────────────────────────────────────────────────────────────────────────────────────
def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=PROG, description=__doc__.split("\n", 1)[0])
    ap.add_argument("--manifest", type=pathlib.Path)
    ap.add_argument("--token-env", action="append", default=[], metavar="VAR",
                    help="the token's environment variable (default GH_TOKEN, then GITHUB_TOKEN)")
    ap.add_argument("--validate", action="store_true",
                    help="check the manifest's shape only, no network (invalid = 1, unreadable = 2)")
    ap.add_argument("--selftest", action="store_true")
    return ap


def main(argv: list[str] | None = None, call: Transport = ga.urllib_transport) -> int:
    a = _parser().parse_args(argv)
    if a.selftest:
        from ci_kit import repo_settings_selftest
        fails = repo_settings_selftest.selftest()
        for x in fails:
            print(f"{PROG} selftest: {x}", file=sys.stderr)
        print(f"{PROG} selftest: {'FAILED' if fails else 'ok'}")
        return 1 if fails else 0
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    try:
        if a.manifest is None:
            raise Blind("--manifest is required")
        m = load_manifest(a.manifest)
        if a.validate:
            print(f"{PROG}: {a.manifest} is valid: {len(m.repos)} repositories of {m.owner}")
            return 0
        token = next((os.environ[v] for v in (a.token_env or ["GH_TOKEN", "GITHUB_TOKEN"]) if os.environ.get(v)), "")
        if not token:
            raise Blind("no token: set GH_TOKEN (or --token-env VAR) to one with Administration read")
        findings, notes, blind = audit(m, call, token)
    except Invalid as e:
        if not a.validate:
            return _blind(str(e))
        print(f"::error title={PROG}::INVALID {e}" if in_actions else f"INVALID {e}")
        _summary([f"**{PROG}: the manifest is invalid** -- {e}"])
        return 1
    except Blind as e:
        return _blind(str(e))
    except Exception as e:  # noqa: BLE001 - a crash is "could not look", never drift
        return _blind(ga._crash(e))
    for n in notes:
        print(n)
    for x in findings:
        print(f"::error title={PROG}::{x}" if in_actions else f"DRIFT {x}")
    for x in blind:
        print(f"{PROG}: COULD NOT LOOK: {x}", file=sys.stderr)
    print(f"{PROG}: repos={len(m.repos)} findings={len(findings)} unread={len(blind)}")
    _summary([f"**{PROG}**: {len(m.repos)} repositories, {len(findings)} drift finding(s), "
                 f"{len(blind)} unread", *notes, *findings, *(f"could not look: {x}" for x in blind)])
    return 2 if blind else 1 if findings else 0


def _blind(why: str) -> int:
    print(f"{PROG}: COULD NOT LOOK: {why}", file=sys.stderr)
    _summary([f"**{PROG}: could not look** -- {why}"])
    return 2


def _summary(lines: list[str]) -> None:
    """The step summary is a courtesy copy: failing to write it must not turn an exit into 1."""
    try:
        ga._summary(lines)
    except OSError as e:
        print(f"{PROG}: step summary not written: {e}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
