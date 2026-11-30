"""ci-claude-permissions must fire: a deny that swallows a routine command -> 1, a destructive
command no rule denies -> 1, a non-Bash rule never denies a shell command; a clean pair -> 0; a
missing settings file, a settings file with no deny list, a missing or empty command list -> 2."""
from __future__ import annotations

import json

from _pylint_repo import again, run

LISTS = ("--routine", "cfg/routine.txt", "--destructive", "cfg/destructive.txt")
ARGS = ("--settings", "cfg/settings.json", *LISTS)
ROUTINE = "# every turn\ngit commit -m 'wip -n x'\ngit status\n"
DESTRUCTIVE = "git push -f origin x\ngit commit --no-verify -m x\n"


def _settings(*deny: str) -> str:
    return json.dumps({"permissions": {"allow": ["Bash(git:*)"], "deny": list(deny)}})


def _files(settings: str, routine: str = ROUTINE, destructive: str = DESTRUCTIVE) -> dict[str, str]:
    return {"cfg/settings.json": settings, "cfg/routine.txt": routine, "cfg/destructive.txt": destructive}


GOOD = _settings("Bash(git push -f*)", "Bash(git commit *--no-verify*)", "mcp__x__y")


def test_a_deny_that_meets_every_destructive_command_and_no_routine_one_passes(new_repo) -> None:
    _, r = run(new_repo, "claude_permissions", _files(GOOD), *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 routine" in r.stdout and "2 destructive" in r.stdout, r.stdout


def test_a_deny_that_swallows_a_routine_command_fires(new_repo) -> None:
    bad = _settings("Bash(git push -f*)", "Bash(git commit *--no-verify*)", "Bash(git commit * -n *)")
    _, r = run(new_repo, "claude_permissions", _files(bad), *ARGS)
    assert r.returncode == 1 and "routine command denied" in r.stdout, r.stdout + r.stderr


def test_an_unmet_destructive_command_fires_and_a_non_bash_rule_does_not_meet_it(new_repo) -> None:
    bad = _settings("Bash(git push -f*)", "PowerShell(git commit *--no-verify*)")
    _, r = run(new_repo, "claude_permissions", _files(bad), *ARGS)
    assert r.returncode == 1 and "destructive command not denied" in r.stdout, r.stdout + r.stderr
    assert "--no-verify" in r.stdout, r.stdout


def test_missing_settings_no_deny_list_and_a_missing_or_empty_list_are_blind(new_repo) -> None:
    repo, r = run(new_repo, "claude_permissions", _files('{"permissions": {}}'), *ARGS)
    assert r.returncode == 2, r.stdout + r.stderr
    assert again("claude_permissions", repo, "--settings", "cfg/nope.json", *LISTS).returncode == 2
    assert again("claude_permissions", repo, "--settings", "cfg/settings.json").returncode == 2


def test_an_empty_command_list_is_blind(new_repo) -> None:
    _, r = run(new_repo, "claude_permissions", _files(GOOD, routine="# only a comment\n"), *ARGS)
    assert r.returncode == 2, r.stdout + r.stderr


def test_selftest_proves_both_directions(new_repo) -> None:
    _, r = run(new_repo, "claude_permissions", _files(GOOD), "--selftest")
    assert r.returncode == 0, r.stdout + r.stderr
