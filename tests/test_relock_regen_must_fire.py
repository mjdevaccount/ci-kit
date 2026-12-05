"""relock's `regen` input: a bot bump that leaves a RENDER stale (a vendored-file kit's copies at the
new pin) gets the render pushed by the same no-secret-beside-PR-code machinery as a lockfile.

Each test names what it proves; the must_fire ones drive the refusal or the red, the rest the quiet
path. The end-to-end tests run real git against a bare origin with a stand-in render command
(sed), as test_pr_relock_must_fire does for the lock tool.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from test_heal_regen_must_fire import commit, g

from ci_kit import pr_regen, pr_relock

REF = "renovate/kit-0.2"
VENDOR = "vendor/x.py"
# the stand-in for `kit vendor --write`: renders the vendored file from the pin the bot moved
RENDER = "sed -n 's/^pin = \"\\(.*\\)\"$/RENDERED = \"\\1\"/p' kit.toml > vendor/x.py"
MAP = json.dumps([{"paths": [VENDOR], "run": RENDER}])


# ── the pure policy ─────────────────────────────────────────────────────────────────────────────
def test_a_regen_map_is_parsed_with_pr_heals_schema_and_a_toolchain() -> None:
    [e] = pr_relock.parse_regen(json.dumps([{"paths": ["./a/b.py", "a/b.py", "c.sh"], "run": "uvx kit vendor --write"}]))
    assert e.paths == ("a/b.py", "c.sh") and e.run == "uvx kit vendor --write" and e.tool == "uv"
    assert pr_relock.parse_regen(json.dumps([{"paths": "x", "run": "npx gen"}]))[0].tool == "node"
    assert pr_relock.parse_regen(json.dumps([{"paths": "x", "run": "bash gen.sh", "on": ["conflict"]}]))[0].tool == ""
    assert pr_relock.parse_regen("") == [] and pr_relock.parse_regen("  \n") == []


@pytest.mark.parametrize("bad", [
    '[{"paths": ["vendor/*.py"], "run": "r"}]',          # a glob: push compares exact paths
    '[{"paths": ["../x.py"], "run": "r"}]',
    '[{"paths": ["/x.py"], "run": "r"}]',
    '[{"paths": ["x.py"], "run": "r", "touches": ["README.md"]}]',
    '[{"paths": ["x.py"], "run": "r", "shrink": true}]',
    '[{"paths": ["x.py"], "run": ""}]',
    '[{"paths": [], "run": "r"}]',
    '[{"paths": ["x.py"], "run": "r", "typo": 1}]',
    '{"paths": ["x.py"], "run": "r"}',
    "not json",
    '[{"paths": [".github/workflows/ci.yml"], "run": "r"}]',   # pr-heal's FORBIDDEN: the token can write workflows
    '[{"paths": [".gitmodules"], "run": "r"}]',
    '[{"paths": ["a/.claude/settings.json"], "run": "r"}]',
])
def test_a_bad_regen_map_is_red_never_a_quiet_nothing_must_fire(bad: str) -> None:
    with pytest.raises(ValueError):
        pr_relock.parse_regen(bad)


def test_lockfiles_may_be_empty_only_beside_a_map_must_fire() -> None:
    assert pr_relock.parse_lockfiles("", required=False) == []
    with pytest.raises(ValueError):
        pr_relock.parse_lockfiles("")
    entries = pr_relock.parse_regen(MAP)
    assert pr_relock.targets(["uv.lock"], entries) == ["uv.lock", VENDOR]
    assert pr_relock.targets([], entries) == [VENDOR]
    with pytest.raises(ValueError):
        pr_relock.targets([], [])


# ── end to end on real git ──────────────────────────────────────────────────────────────────────
@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str, str]:
    """(bare origin, base sha, bot head sha): main holds kit.toml at 0.1.0 and its render; the bot
    branch moves the pin to 0.2.0 and leaves the render stale, as a hosted Renovate does."""
    bare, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
    g(work, "checkout", "-qb", "main")
    base = commit(work, {"kit.toml": 'pin = "0.1.0"\n', VENDOR: 'RENDERED = "0.1.0"\n', "app.py": "x = 1\n"}, "init")
    g(work, "push", "-q", "origin", "main")
    g(work, "checkout", "-qb", REF)
    head = commit(work, {"kit.toml": 'pin = "0.2.0"\n'}, "chore(deps): update groundwork/kit to v0.2.0")
    g(work, "push", "-q", "origin", REF)
    return bare, base, head


def _clone(bare: Path, tmp: Path, name: str, rev: str = "") -> Path:
    d = tmp / name
    subprocess.run(["git", "clone", "-q", str(bare), str(d)], check=True, capture_output=True)
    g(d, "checkout", "-qB", REF, f"origin/{REF}")
    if rev:
        g(d, "checkout", "-q", rev)
    return d


def _render(d: Path, base: str, out: Path, run: str = RENDER) -> str:
    """The lock job with a regen map: prepare, the render command, collect."""
    entries = pr_relock.parse_regen(json.dumps([{"paths": [VENDOR], "run": run}]))
    p = pr_relock.prepare(d, pr_relock.targets([], entries), base, entries)
    return pr_regen.collect(d, p, out, pr_regen.run(d, p.commands))


def _push(bare: Path, tmp: Path, art: Path, head: str, base: str, monkeypatch, paths=(VENDOR,)) -> tuple[str, str, str]:
    monkeypatch.setenv("CI_KIT_PUSH_URL", str(bare))
    monkeypatch.setenv("CI_KIT_PUSH_TOKEN", "unused-for-a-local-remote")
    d = _clone(bare, tmp, "push")
    return pr_relock.relock_push(d, art, paths=list(paths), head=head, base=base, ref=REF, repo="o/r")


def test_a_stale_render_is_one_commit_of_only_its_paths_then_quiet_must_fire(repo, tmp_path, monkeypatch) -> None:
    bare, base, head = repo
    art = tmp_path / "art"
    assert _render(_clone(bare, tmp_path, "lock"), base, art) == "regen"
    result, why, sha = _push(bare, tmp_path, art, head, base, monkeypatch)
    assert result == "pushed", why
    assert g(bare, "rev-list", "--parents", "-n", "1", sha).split()[1:] == [head]         # fast-forward, one commit
    assert g(bare, "diff-tree", "--no-commit-id", "--name-only", "-r", sha) == VENDOR
    assert g(bare, "show", f"{sha}:{VENDOR}") == 'RENDERED = "0.2.0"'
    assert g(bare, "log", "-1", "--format=%ae|%s", sha) == f"{pr_regen.BOT[1]}|{pr_relock.SUBJECT} {VENDOR}"
    assert _render(_clone(bare, tmp_path, "again", sha), base, tmp_path / "art2") == "nothing"


def test_a_render_that_writes_outside_its_paths_is_strayed_must_fire(repo, tmp_path) -> None:
    bare, base, _ = repo
    assert _render(_clone(bare, tmp_path, "lock"), base, tmp_path / "art", RENDER + " && echo y >> app.py") == "strayed"


def test_a_render_that_fails_is_failed_never_nothing_must_fire(repo, tmp_path) -> None:
    bare, base, _ = repo
    assert _render(_clone(bare, tmp_path, "lock"), base, tmp_path / "art", "exit 3") == "failed"


def test_push_writes_only_its_own_regen_paths_must_fire(repo, tmp_path, monkeypatch) -> None:
    bare, base, head = repo
    art = tmp_path / "art"
    assert _render(_clone(bare, tmp_path, "lock"), base, art) == "regen"
    # push's own input names a different file: the artifact's vendor/x.py is not its to write
    result, why, _ = _push(bare, tmp_path, art, head, base, monkeypatch, paths=("vendor/y.py",))
    assert result == "refused" and "not a file this relock may write" in why, why
    assert g(bare, "rev-parse", REF) == head


def test_the_cli_runs_a_regen_only_caller_end_to_end_must_fire(repo, tmp_path, monkeypatch, capsys) -> None:
    bare, base, head = repo
    d = _clone(bare, tmp_path, "cli")
    monkeypatch.chdir(d)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    gate = ["--event", "pull_request", "--head-repo", "o/r", "--repo", "o/r", "--ref", REF,
            "--branch-prefix", "renovate/", "--lockfiles", "", "--regen", MAP]
    state = tmp_path / "state.json"
    assert pr_relock.main(["prepare", *gate, "--base", base, "--state-file", str(state)]) == 0
    assert json.loads(state.read_text(encoding="utf-8"))["allowed"] == [VENDOR]
    assert pr_relock.main(["prepare", *gate[:-1], "[]", "--base", base, "--state-file", str(state)]) == 2
    assert "lockfiles: empty" in capsys.readouterr().out


def test_a_regen_entry_naming_a_lockfile_replaces_its_built_in_command_must_fire(repo, tmp_path) -> None:
    bare, base, _ = repo
    entries = pr_relock.parse_regen(json.dumps([{"paths": ["uv.lock"], "run": "make lock"}]))
    p = pr_relock.prepare(_clone(bare, tmp_path, "lock"), pr_relock.targets(["uv.lock"], entries), base, entries)
    assert [c["run"] for c in p.commands] == ["make lock"]
    p = pr_relock.prepare(_clone(bare, tmp_path, "lock2"), ["uv.lock"], base, [])
    assert [c["run"] for c in p.commands] != ["make lock"] and len(p.commands) == 1


def test_a_directory_is_not_a_tracked_file_must_fire(repo, tmp_path) -> None:
    d = _clone(repo[0], tmp_path, "dir")
    assert pr_relock.untracked(d, ["vendor", VENDOR, "nope.py"]) == ["vendor", "nope.py"]


def test_the_cli_push_reads_regen_end_to_end_must_fire(repo, tmp_path, monkeypatch, capsys) -> None:
    bare, base, head = repo
    art = tmp_path / "art"
    assert _render(_clone(bare, tmp_path, "lock"), base, art) == "regen"
    d = _clone(bare, tmp_path, "push")
    monkeypatch.chdir(d)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    gate = ["--event", "pull_request", "--head-repo", "o/r", "--repo", "o/r", "--ref", REF,
            "--branch-prefix", "renovate/", "--lockfiles", ""]
    run = ["--artifact", str(art), "--head", head, "--base", base, "--dry-run"]
    assert pr_relock.main(["push", *gate, "--regen", MAP, *run]) == 0
    assert "pushed" in (tmp_path / "out.txt").read_text(encoding="utf-8")
    assert g(d, "show", f"HEAD:{VENDOR}") == 'RENDERED = "0.2.0"'
    g(d, "reset", "-q", "--hard", head)
    assert pr_relock.main(["push", *gate, *run]) == 2           # a push that drops --regen: red, never a quiet write
    assert "lockfiles: empty" in capsys.readouterr().out
