"""ci-repo-settings-audit's selftest: two declared repositories on an in-process fake GitHub, read
the way the live run reads (an installation list, pagination, 204/404 flags), held to bad = 1,
good = 0, blind = 2.

`FakeGitHub` is also the must-fire suite's world (tests/test_repo_settings_must_fire.py), so the
selftest and the suite cannot disagree about what GitHub answers.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import tempfile
from collections.abc import Callable

from ci_kit.github_apps import HTTPStatus
from ci_kit.repo_settings import SA_KEYS, main

SELFTEST_MANIFEST = {
    "owner": "example-user",
    "every_repo": {"vulnerability_alerts": True, "dependabot_security_updates": False},
    "public_repos": {"secret_scanning": True, "secret_scanning_push_protection": True},
    "repos": {"lib-a": {"visibility": "public", "immutable_releases": True, "private_vulnerability_reporting": True,
                        "code_scanning": ["python", "actions"]},
              "app-b": {"visibility": "private"}},
}


class FakeGitHub:
    """Enough of GitHub's repository endpoints for an installation token. Mutate `.repos` /
    `.flags` to plant drift; `fail` = a path prefix that answers HTTP 500."""

    def __init__(self) -> None:
        sa = {k: {"status": "disabled"} for k in SA_KEYS}  # a public repository's answer
        sa["secret_scanning"] = sa["secret_scanning_push_protection"] = {"status": "enabled"}
        own = {"login": "example-user"}
        self.repos = {"lib-a": {"name": "lib-a", "owner": own, "visibility": "public", "security_and_analysis": sa},
                      "app-b": {"name": "app-b", "owner": own, "visibility": "private",
                                "security_and_analysis": None},
                      "old-c": {"name": "old-c", "owner": own, "visibility": "private", "archived": True}}
        self.flags: dict[tuple[str, str], object] = {
            ("lib-a", "vulnerability-alerts"): True, ("app-b", "vulnerability-alerts"): True,
            ("lib-a", "immutable-releases"): {"enabled": True},
            ("lib-a", "automated-security-fixes"): {"enabled": False, "paused": False},
            ("app-b", "automated-security-fixes"): {"enabled": False, "paused": False},
            ("lib-a", "private-vulnerability-reporting"): {"enabled": True},
            ("lib-a", "code-scanning/default-setup"): {"state": "configured", "languages": ["actions", "python"]}}
        self.fail = ""
        self.selection = "all"  # the installation's repository_selection
        self.calls: list[str] = []

    def __call__(self, method: str, path: str, bearer: str, body: dict | None = None) -> object:
        self.calls.append(f"{method} {path}")
        if method != "GET" or bearer != "tok":
            raise HTTPStatus(f"{method} {path}: HTTP 401", 401)
        if self.fail and path.startswith(self.fail):
            raise HTTPStatus(f"{method} {path}: HTTP 500", 500)
        bare = path.split("?", 1)[0]
        if bare == "/installation/repositories":
            return {"repository_selection": self.selection, "repositories": [] if not path.endswith("&page=1") else
                    [{k: v for k, v in r.items() if k != "security_and_analysis"} for r in self.repos.values()]}
        parts = bare.split("/", 4)  # '', repos, owner, name, rest
        if len(parts) >= 4 and parts[1] == "repos" and parts[3] in self.repos:
            if len(parts) == 4:
                return dict(self.repos[parts[3]])
            got = self.flags.get((parts[3], parts[4]))
            if parts[4] == "automated-security-fixes" and not self.flags.get((parts[3], "vulnerability-alerts")):
                got = None  # GitHub: 404 "if Dependabot is not enabled for the repository"
            if got is None or got is False:
                raise HTTPStatus(f"{method} {path}: HTTP 404", 404)
            return {} if got is True else got
        raise HTTPStatus(f"{method} {path}: HTTP 404", 404)


def run(manifest: dict, world: Callable, extra: list[str] | None = None, out: io.StringIO | None = None) -> int:
    """main() over `world`; stdout + stderr land in `out` when given (else discarded)."""
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "m.json"
        p.write_text(json.dumps(manifest), encoding="utf-8")
        old = os.environ.get("GH_TOKEN")
        os.environ["GH_TOKEN"] = "tok"
        try:
            sink = out if out is not None else io.StringIO()
            with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                return main(["--manifest", str(p), *(extra or [])], call=world)
        finally:
            os.environ.pop("GH_TOKEN") if old is None else os.environ.__setitem__("GH_TOKEN", old)


def selftest() -> list[str]:
    fails = []
    if (rc := run(SELFTEST_MANIFEST, FakeGitHub())) != 0:
        fails.append(f"good: the declared repositories exit {rc}, want 0")
    w = FakeGitHub()
    w.flags[("lib-a", "vulnerability-alerts")] = False  # alerts turned off by hand
    if (rc := run(SELFTEST_MANIFEST, w)) != 1:
        fails.append(f"bad: Dependabot alerts turned off exit {rc}, want 1")
    w = FakeGitHub()
    w.fail = "/repos/example-user/lib-a/immutable-releases"
    w.flags[("lib-a", "vulnerability-alerts")] = False  # read AFTER the blind key, same repository
    if (rc := run(SELFTEST_MANIFEST, w, out=(o := io.StringIO()))) != 2 \
            or "lib-a: vulnerability_alerts declared on, live off" not in o.getvalue():
        fails.append(f"blind: a settings read answering 500 exit {rc} (want 2) or hid the same repo's drift")
    return fails

