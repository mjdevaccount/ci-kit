"""ci-unlocked-installs must fire: a new unlocked install (Scorecard's half and the kit's half) -> 1,
a baselined one -> 0, growth and a loose row -> 1, a Scorecard that did not read the workflows or
spoke garbage -> 2, Windows -> 2. Scorecard is stubbed in-process with probe JSON of the real
5.7.0 shape (ci.yml runs the real binary on a planted fixture, both directions)."""
from __future__ import annotations

import json

import pytest
from _sqlrepo import tracked_repo
from conftest import git, write

from ci_kit import unlocked_installs as ui

WF = ("on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
      "      - uses: actions/checkout@v4\n      - run: pip install -r requirements.txt\n")
PS1 = "& $py -m pip install -q -r $req\n"
LOCK_OK = ("#    uv pip compile --universal --generate-hashes --python-version=3.12 "
           "--output-file=requirements.lock requirements.in\n"
           "anyio==4.0.0 \\\n    --hash=sha256:" + "a" * 64 + "\n")


def finding(path: str, line: int, outcome: str = "False", dep: str = "pipCommand", snippet: str = "",
            message: str = "") -> dict:
    return {"probe": ui.PROBE, "outcome": outcome, "message": message,
            "values": {"dependencyType": dep},
            "location": {"path": path, "lineStart": line, "lineEnd": line, "snippet": snippet}}


def stub(monkeypatch, *findings: dict, raw: str | None = None) -> None:
    out = raw if raw is not None else json.dumps({"date": "2026-12-04", "findings": list(findings)})
    monkeypatch.setattr(ui, "_scorecard", lambda tree: out)


CHECKOUT = finding(".github/workflows/ci.yml", 6, "False", "GitHubAction", "actions/checkout@v4")
# Scorecard 5.7.0 reports a one-line `run:` one line late (8 for line 7)
PIP_RUN = finding(".github/workflows/ci.yml", 8, snippet="pip install -r requirements.txt")


def gate(repo, capsys, *args: str) -> tuple[int, str]:
    try:
        rc = ui.main(["--root", str(repo), *args])
    except SystemExit as exc:
        rc = int(exc.code or 0)
    cap = capsys.readouterr()
    return rc, cap.out + cap.err


def test_scorecard_and_kit_halves_both_fire(new_repo, monkeypatch, capsys) -> None:
    repo = tracked_repo(new_repo, {".github/workflows/ci.yml": WF, "ops/install.ps1": PS1,
                                   "Makefile": "dev:\n\tuv sync\n"})
    stub(monkeypatch, CHECKOUT, PIP_RUN)
    rc, out = gate(repo, capsys)
    assert rc == 1, out
    assert "NEW: .github/workflows/ci.yml|pip now 1, baseline 0 -- L7 [scorecard]" in out  # line corrected
    assert "NEW: ops/install.ps1|pip now 1" in out and "NEW: Makefile|uv-sync now 1" in out


def test_baselined_passes_growth_and_slack_fail_write_keeps_header(new_repo, monkeypatch, capsys) -> None:
    base = "# OWNER ops/install.ps1|pip: ops -- lock it\n.github/workflows/ci.yml|pip|1\nops/install.ps1|pip|1\n"
    repo = tracked_repo(new_repo, {".github/workflows/ci.yml": WF, "ops/install.ps1": PS1,
                                   "ci/unlocked-installs-baseline.txt": base})
    stub(monkeypatch, CHECKOUT, PIP_RUN)
    rc, out = gate(repo, capsys)
    assert rc == 0, out
    write(repo / "ops/install.ps1", PS1 + "npm install -g x@1\npip install fastapi\n")
    git(repo, "add", "-A")
    rc, out = gate(repo, capsys)
    assert rc == 1 and "GREW: ops/install.ps1|pip now 2, baseline 1" in out and "NEW: ops/install.ps1|npm" in out, out
    # fixed back to locked: the baseline rows are looser than the tree -> slack fails until re-frozen
    write(repo / "ops/install.ps1", "& $py -m pip install --require-hashes --no-deps -r $lock\n")
    git(repo, "add", "-A")
    rc, out = gate(repo, capsys)
    assert rc == 1 and "ops/install.ps1|pip: 0 site(s), baseline 1" in out, out
    assert gate(repo, capsys, "--slack-ok", "lock lands next PR")[0] == 0
    assert gate(repo, capsys, "--write")[0] == 0
    text = (repo / "ci/unlocked-installs-baseline.txt").read_text(encoding="utf-8")
    assert text.startswith("# OWNER ops/install.ps1|pip") and "ops/install.ps1|pip" not in text.split("\n", 1)[1]


def test_lock_header_renovate_cannot_rerun_fires(new_repo, monkeypatch, capsys) -> None:
    bad = "#    uv pip compile --generate-hashes -o requirements.lock requirements.in\nanyio==4.0.0\n"
    repo = tracked_repo(new_repo, {"svc/requirements.lock": bad, "ok/requirements.lock": LOCK_OK})
    stub(monkeypatch)
    rc, out = gate(repo, capsys)
    assert rc == 1 and "NEW: svc/requirements.lock|lock-header now 3" in out and "ok/requirements.lock" not in out, out


def test_unparsed_installer_fires_sql_is_counted_and_locked_restore_passes(new_repo, monkeypatch, capsys) -> None:
    repo = tracked_repo(new_repo, {"host/bake.sh": "#!/bin/sh\nssh box 'pip install x'\n", "db.sh": "psql\n"})
    err = "Possibly incomplete results: error parsing shell code"
    stub(monkeypatch,
         finding("host/bake.sh", 2, "Error", snippet="Invoke-Expression (pip install x)", message=err),
         finding("db.sh", 1, "Error", snippet="SELECT count(*) FROM t", message=err),
         finding("Dockerfile", 3, dep="nugetCommand", snippet="dotnet restore a.sln -p:RestoreLockedMode=true"))
    rc, out = gate(repo, capsys)
    assert rc == 1 and "NEW: host/bake.sh|unparsed now 1" in out and "db.sh|" not in out, out
    assert "could not parse 1 embedded snippet(s)" in out and "nuget" not in out


def test_exempt_prefix_drops_a_fixture_tree(new_repo, monkeypatch, capsys) -> None:
    repo = tracked_repo(new_repo, {"tests/fixtures/bad.ps1": PS1, "src/a.py": "x = 1\n"})
    stub(monkeypatch)
    assert gate(repo, capsys)[0] == 1
    rc, out = gate(repo, capsys, "--exempt-prefix", "tests/fixtures/")
    assert rc == 0, out


@pytest.mark.parametrize("raw", ["not json", json.dumps({"nofindings": 1}),
                                 json.dumps({"findings": [{"probe": ui.PROBE, "outcome": "Error"}]})])
def test_garbage_or_unlocated_error_is_2(new_repo, monkeypatch, capsys, raw) -> None:
    repo = tracked_repo(new_repo, {"a.sh": "echo\n"})
    stub(monkeypatch, raw=raw)
    rc, out = gate(repo, capsys)
    assert rc == 2 and "DID NOT FINISH LOOKING" in out, out


def test_scorecard_that_read_no_workflow_is_2(new_repo, monkeypatch, capsys) -> None:
    """The Windows-build failure mode, as a standing guard: workflows with steps, none reported."""
    repo = tracked_repo(new_repo, {".github/workflows/ci.yml": WF, "Dockerfile": "FROM x\n"})
    stub(monkeypatch, finding("Dockerfile", 1, "True", "containerImage"))
    rc, out = gate(repo, capsys)
    assert rc == 2 and "did not read the workflows" in out, out


def test_windows_is_refused_before_any_scan(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ui.sys, "platform", "win32")
    with pytest.raises(SystemExit) as exc:
        ui._scorecard(tmp_path)
    assert exc.value.code == 2


def test_selftest_passes_and_can_fail(monkeypatch) -> None:
    assert ui.selftest() == []
    monkeypatch.setattr(ui, "UV_SYNC_OK", ui.re.compile(r""))  # every `uv sync` now reads as locked
    assert any("setup.sh" in f or "Makefile" in f for f in ui.selftest())


def test_pip_judgement_matches_scorecard() -> None:
    """The 5.7.0 verdicts observed on planted workflow lines (2026-12-04)."""
    unlocked = [". ", "-e .", '-e ".[dev]"', "--no-deps x==1.0", "--upgrade pip", "-r requirements.lock",
                "-c constraints.txt foo"]
    locked = ["./dist/x-1.0-py3-none-any.whl", "dist/*.whl", "--require-hashes -r requirements.txt"]
    assert all(ui.pip_unlocked(a) for a in unlocked)
    assert not any(ui.pip_unlocked(a) for a in locked)
