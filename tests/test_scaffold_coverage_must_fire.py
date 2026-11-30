"""ci-scaffold-coverage must fire: a new hand-rolled gate -> 1, a baselined key with no `# why:`
line -> 1, a baselined key that moved onto the scaffold -> 1; a gate on `run` / `check` / a kit CLI
-> 0; no --gates, an unparseable gate, a delegation to a kit module that does not exist -> 2."""
from __future__ import annotations

import subprocess

from _pylint_repo import again, run
from conftest import write

ARGS = ("--gates", "gates/lint_*.py", "--baseline", "gates/baseline.txt")
ON_RUN = "from ci_kit import site_lint\n\n\ndef main():\n    return site_lint.run([], gate='g')\n"
ON_CHECK = "from ci_kit.site_lint import check\n\nif __name__ == '__main__':\n    check([])\n"
VIA_KIT = "from ci_kit import line_cap as _k\n\n\ndef main():\n    return _k.main([])\n"
HAND = "import argparse\n\n\ndef main():\n    argparse.ArgumentParser().parse_args()\n    return 0\n"
MENTION = "'''built on site_lint.run'''\nfrom ci_kit import site_lint\n\n\ndef main():\n    return 0\n"


def _on(**extra: str) -> dict[str, str]:
    return {"gates/lint_a.py": ON_RUN, "gates/lint_b.py": ON_CHECK, "gates/lint_c.py": VIA_KIT, **extra}


def _add(repo, rel: str, text: str) -> None:
    write(repo / rel, text)
    subprocess.run(["git", "-C", str(repo), "add", rel], check=True, capture_output=True)


def test_gates_on_run_check_and_a_kit_cli_pass(new_repo) -> None:
    _, r = run(new_repo, "scaffold_coverage", _on(), *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 of 3" in r.stdout and "1 through a kit CLI" in r.stdout, r.stdout


def test_a_new_hand_rolled_gate_fires_and_a_mention_is_not_a_call(new_repo) -> None:
    files = _on(**{"gates/lint_d.py": HAND, "gates/lint_e.py": MENTION})
    _, r = run(new_repo, "scaffold_coverage", files, *ARGS)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "lint_d" in r.stdout and "lint_e" in r.stdout, r.stdout


def test_a_baselined_gate_needs_a_why_line(new_repo) -> None:
    files = _on(**{"gates/lint_d.py": HAND, "gates/baseline.txt": "lint_d\n"})
    repo, r = run(new_repo, "scaffold_coverage", files, *ARGS)
    assert r.returncode == 1 and "# why:" in r.stdout, r.stdout + r.stderr
    _add(repo, "gates/baseline.txt", "# why: its CLI is a daemon entry point\nlint_d\n")
    r = again("scaffold_coverage", repo, *ARGS)
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_baselined_gate_that_moved_must_leave_the_baseline(new_repo) -> None:
    files = _on(**{"gates/lint_d.py": ON_RUN, "gates/baseline.txt": "# why: not yet\nlint_d\n"})
    _, r = run(new_repo, "scaffold_coverage", files, *ARGS)
    assert r.returncode == 1 and "no longer hand-rolled" in r.stdout, r.stdout + r.stderr


def test_an_excluded_gate_is_not_counted(new_repo) -> None:
    files = _on(**{"gates/lint_d.py": HAND})
    _, r = run(new_repo, "scaffold_coverage", files, *ARGS, "--exclude", "lint_d")
    assert r.returncode == 0 and "1 excluded" in r.stdout, r.stdout + r.stderr


def test_no_gates_an_unparseable_gate_and_a_missing_kit_module_are_blind(new_repo) -> None:
    repo, r = run(new_repo, "scaffold_coverage", _on(), "--baseline", "gates/baseline.txt")
    assert r.returncode == 2, r.stdout + r.stderr
    missing = "from ci_kit import no_such_gate as _k\n\n\ndef main():\n    return _k.main([])\n"
    _add(repo, "gates/lint_x.py", missing)
    assert again("scaffold_coverage", repo, *ARGS).returncode == 2
    _add(repo, "gates/lint_x.py", "def f(:\n")
    assert again("scaffold_coverage", repo, *ARGS).returncode == 2


def test_selftest_proves_both_directions(new_repo) -> None:
    _, r = run(new_repo, "scaffold_coverage", _on(), "--selftest")
    assert r.returncode == 0, r.stdout + r.stderr
