"""ci-selftests-run must fire (v1.116.0). Driven as a caller runs it: a throwaway real git repo, the
CLI from inside it, the exit code the verdict. An unrun selftest fires; a run one (by `run:` or by a
kit action step) passes; a step NAME quoting the command is not a run; a stale waiver fires; the gate
missing from the workflow in main mode fires; no workflow, a malformed waiver file, or a tracked
language with no selftest at all is 2. Python-only trees, so no PowerShell is needed.
"""
from __future__ import annotations

from _pylint_repo import again, run

DECL = ('import sys\n\n\ndef selftest():\n    return []\n\n\n'
        'if __name__ == "__main__":\n    sys.exit(1 if "--selftest" in sys.argv and selftest() else 0)\n')
GATE = "      - run: ci-selftests-run\n"


def _wf(*runs: str) -> str:
    return "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n" + "".join(runs)


def _gate(new_repo, files: dict[str, str], *args: str):
    _, r = run(new_repo, "selftests_run", files, *args)
    return r


def test_a_run_selftest_passes(new_repo) -> None:
    r = _gate(new_repo, {"g.py": DECL, ".github/workflows/ci.yml": _wf("      - run: python g.py --selftest\n", GATE)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 run directly" in r.stdout, r.stdout


def test_an_unrun_selftest_fires(new_repo) -> None:
    r = _gate(new_repo, {"g.py": DECL, ".github/workflows/ci.yml": _wf(GATE)})
    assert r.returncode == 1, r.stdout + r.stderr
    assert "g.py declares --selftest and no CI step runs it" in r.stdout, r.stdout


def test_a_step_name_is_not_a_run(new_repo) -> None:
    wf = _wf("      - name: proves it (python g.py --selftest)\n        run: echo skipped\n", GATE)
    r = _gate(new_repo, {"g.py": DECL, ".github/workflows/ci.yml": wf})
    assert r.returncode == 1 and "no CI step runs it" in r.stdout, r.stdout


def test_a_kit_action_tool_step_counts_as_running_the_gate(new_repo) -> None:
    wf = _wf("      - run: python g.py --selftest\n",
             "      - uses: example/ci-kit@v1\n        with:\n          tool: ci-selftests-run\n")
    r = _gate(new_repo, {"g.py": DECL, ".github/workflows/ci.yml": wf})
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_gate_missing_in_main_mode_fires(new_repo) -> None:
    wf = _wf("      - run: python g.py --selftest\n", "      - run: ci-selftests-run --selftest\n")
    r = _gate(new_repo, {"g.py": DECL, ".github/workflows/ci.yml": wf})
    assert r.returncode == 1 and "no CI step runs this gate in MAIN mode" in r.stdout, r.stdout


def test_a_waiver_covers_and_a_stale_one_fires(new_repo) -> None:
    files = {"g.py": DECL, "ci/w.json": '{"g.py": "needs a desktop"}', ".github/workflows/ci.yml": _wf(GATE)}
    repo, r = run(new_repo, "selftests_run", files, "--waivers", "ci/w.json")
    assert r.returncode == 0, r.stdout + r.stderr
    (repo / "ci" / "w.json").write_text('{"g.py": "needs a desktop", "gone.py": "was removed"}', encoding="utf-8")
    r = again("selftests_run", repo, "--waivers", "ci/w.json")
    assert r.returncode == 1 and "gone.py, which is not a tracked script" in r.stdout, r.stdout


def test_a_malformed_waiver_file_is_2(new_repo) -> None:
    files = {"g.py": DECL, "ci/w.json": '["g.py"]', ".github/workflows/ci.yml": _wf(GATE)}
    r = _gate(new_repo, files, "--waivers", "ci/w.json")
    assert r.returncode == 2, r.stdout + r.stderr


def test_no_workflow_is_2(new_repo) -> None:
    r = _gate(new_repo, {"g.py": DECL})
    assert r.returncode == 2, r.stdout + r.stderr


def test_python_tracked_and_no_selftest_declared_is_2(new_repo) -> None:
    r = _gate(new_repo, {"g.py": "print(1)\n", ".github/workflows/ci.yml": _wf(GATE)})
    assert r.returncode == 2, r.stdout + r.stderr


def test_the_selftest_passes() -> None:
    from ci_kit.selftests_run import selftest
    assert selftest() == []


def test_another_steps_args_never_satisfy_the_main_mode_check(new_repo) -> None:
    # review of #289, case A: the only gate step is --selftest; a sibling step's args must not leak in
    wf = _wf("      - run: python g.py --selftest\n",
             "      - uses: example/ci-kit@v1\n        with:\n          tool: ci-line-cap\n          args: --root x\n",
             "      - uses: example/ci-kit@v1\n        with:\n          tool: ci-selftests-run\n          args: --selftest\n")
    r = _gate(new_repo, {"g.py": DECL, ".github/workflows/ci.yml": wf})
    assert r.returncode == 1 and "no CI step runs this gate in MAIN mode" in r.stdout, r.stdout


def test_another_actions_args_are_not_a_run(new_repo) -> None:
    # review of #289, case F: a foreign action's `args: g.py --selftest` executes nothing of g.py
    wf = _wf("      - uses: other/lint-action@v1\n        with:\n          args: g.py --selftest\n",
             "      - uses: other/install-action@v2\n        with:\n          tool: cargo-nextest\n", GATE)
    r = _gate(new_repo, {"g.py": DECL, ".github/workflows/ci.yml": wf})
    assert r.returncode == 1 and "g.py declares --selftest and no CI step runs it" in r.stdout, r.stdout
