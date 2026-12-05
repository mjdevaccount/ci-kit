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
    repo = tracked_repo(new_repo, {"scripts/build.sh": "#!/bin/sh\nssh build-host 'pip install x'\n",
                                   "db.sh": "psql\n"})
    err = "Possibly incomplete results: error parsing shell code"
    stub(monkeypatch,
         finding("scripts/build.sh", 2, "Error", snippet="Invoke-Expression (pip install x)", message=err),
         finding("db.sh", 1, "Error", snippet="SELECT count(*) FROM t", message=err),
         finding("Dockerfile", 3, dep="nugetCommand", snippet="dotnet restore a.sln -p:RestoreLockedMode=true"))
    rc, out = gate(repo, capsys)
    assert rc == 1 and "NEW: scripts/build.sh|unparsed now 1" in out and "db.sh|" not in out, out
    assert "could not parse 1 embedded snippet(s)" in out and "nuget" not in out


def test_exempt_prefix_drops_a_fixture_tree(new_repo, monkeypatch, capsys) -> None:
    repo = tracked_repo(new_repo, {"tests/fixtures/bad.ps1": PS1, "src/a.py": "x = 1\n"})
    stub(monkeypatch)
    assert gate(repo, capsys)[0] == 1
    rc, out = gate(repo, capsys, "--exempt-prefix", "tests/fixtures/")
    assert rc == 0, out


@pytest.mark.parametrize("prefix", ["", ".", "./", "/", "tests", "../x/", "tests//"])
def test_exempt_prefix_that_is_not_a_directory_is_2(new_repo, monkeypatch, capsys, prefix) -> None:
    """An empty or `.` prefix would excuse the whole tree: refused, never a silent pass."""
    repo = tracked_repo(new_repo, {"tests/bad.ps1": PS1})
    stub(monkeypatch)
    rc, out = gate(repo, capsys, "--exempt-prefix", prefix)
    assert rc == 2 and "DID NOT FINISH LOOKING" in out, out


def test_exempt_prefix_expires_itself(new_repo, monkeypatch, capsys) -> None:
    repo = tracked_repo(new_repo, {"tests/fixtures/ok.ps1": "npm ci\n", "src/a.py": "x = 1\n"})
    stub(monkeypatch)
    rc, out = gate(repo, capsys, "--exempt-prefix", "tests/fixtures/")
    assert rc == 2 and "excuses nothing any more" in out, out
    rc, out = gate(repo, capsys, "--exempt-prefix", "nope/")
    assert rc == 2 and "holds no tracked file" in out, out


def test_undecodable_file_under_an_exempt_prefix_is_still_exempt(new_repo, monkeypatch, capsys) -> None:
    repo = tracked_repo(new_repo, {"tests/fixtures/bad.ps1": PS1})
    (repo / "tests/fixtures/latin.ps1").write_bytes(b"pip install caf\xe9\n")
    git(repo, "add", "-A")
    stub(monkeypatch)
    rc, out = gate(repo, capsys, "--exempt-prefix", "tests/fixtures/")
    assert rc == 0, out


def test_long_unparsed_snippet_is_judged_whole(new_repo, monkeypatch, capsys) -> None:
    """An installer past character 160 of an unparsed snippet still fires (the display is cut, the
    judgement is not); so does a locked-restore spelling past 160 not excuse a nuget finding."""
    repo = tracked_repo(new_repo, {"scripts/build.sh": "#!/bin/sh\nx\n"})
    long_sql = "SELECT " + ", ".join(f"c{i}" for i in range(80)) + " FROM t; pip install requests"
    stub(monkeypatch, finding("scripts/build.sh", 2, "Error", snippet=long_sql, message="parse error"))
    rc, out = gate(repo, capsys)
    assert rc == 1 and "NEW: scripts/build.sh|unparsed now 1" in out, out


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
    assert rc == 2 and "did not read them" in out, out


@pytest.mark.parametrize("uses", ["    steps:\n      - name: co\n        uses: actions/checkout@v4\n",
                                  "    uses: org/repo/.github/workflows/x.yml@v1\n"])
def test_workflow_guard_is_per_file_and_reads_every_uses_shape(new_repo, monkeypatch, capsys, uses) -> None:
    """ci.yml reported, release.yml (a name-first step, or a job-level reusable) not: exit 2."""
    other = "on: push\njobs:\n  b:\n    runs-on: ubuntu-latest\n" + uses
    repo = tracked_repo(new_repo, {".github/workflows/ci.yml": WF, ".github/workflows/release.yml": other})
    stub(monkeypatch, CHECKOUT, PIP_RUN)
    rc, out = gate(repo, capsys)
    assert rc == 2 and ".github/workflows/release.yml" in out, out


def test_local_action_only_workflow_needs_no_report(new_repo, monkeypatch, capsys) -> None:
    local = "on: push\njobs:\n  b:\n    runs-on: x\n    steps:\n      - uses: ./\n"
    repo = tracked_repo(new_repo, {".github/workflows/self.yml": local})
    stub(monkeypatch)
    assert gate(repo, capsys)[0] == 0


def test_line_correction_is_for_workflows_only(new_repo, monkeypatch, capsys) -> None:
    """A Dockerfile line is exact: Scorecard's line stands even when the line above matches."""
    repo = tracked_repo(new_repo, {"Dockerfile": "FROM x\nRUN pip install a\nRUN pip install a\n"})
    stub(monkeypatch, finding("Dockerfile", 3, snippet="pip install a"))
    rc, out = gate(repo, capsys)
    assert rc == 1 and "L3 [scorecard]" in out, out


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


WRAPPED_WF = ("on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
              "      - uses: actions/checkout@v4\n"
              "      - run: |\n"
              "          for attempt in 1 2 3; do\n"
              '            timeout --kill-after=5 45 python3 -m pip install --quiet '
              '"kit @ git+https://example.invalid/kit@v1.0.0" && exit 0\n'
              "          done\n")


def test_installer_behind_a_wrapper_fires_when_scorecard_reads_nothing(new_repo, monkeypatch, capsys) -> None:
    # Scorecard 5.7.0 judged nothing behind `timeout` (planted 2026-12-05): only the checkout comes back
    repo = tracked_repo(new_repo, {".github/workflows/ci.yml": WRAPPED_WF})
    stub(monkeypatch, CHECKOUT)
    rc, out = gate(repo, capsys)
    assert rc == 1, out
    assert "NEW: .github/workflows/ci.yml|pip now 1, baseline 0 -- L9 [kit]" in out, out


def test_wrapped_installer_scorecard_does_read_is_counted_once(new_repo, monkeypatch, capsys) -> None:
    # a wrapper Scorecard DOES see (a `run: |` block line is exact): the kit's site drops one for one
    repo = tracked_repo(new_repo, {".github/workflows/ci.yml": WRAPPED_WF})
    stub(monkeypatch, CHECKOUT, finding(".github/workflows/ci.yml", 9, snippet="python3 -m pip install --quiet kit"))
    rc, out = gate(repo, capsys)
    assert rc == 1, out
    assert "NEW: .github/workflows/ci.yml|pip now 1, baseline 0" in out and "now 2" not in out, out


@pytest.mark.parametrize("line", ["timeout" + " -k 5" * 200 + " echo done", "env" + " -u A=1" * 200 + " true",
                                  "sudo" + " -n 5" * 200 + " ls"])
def test_wrapper_regex_is_linear_on_a_line_with_no_installer(line) -> None:
    # `-k 5` read two ways once backtracked 2^n paths (22 pairs: 4 s); 200 pairs must be instant
    import time
    t = time.perf_counter()
    assert ui.kit_sites(line + "\n", "x.sh") == []
    assert time.perf_counter() - t < 0.5


@pytest.mark.skipif(ui.shutil.which("bash") is None, reason="needs bash -n")
def test_unparsed_whole_file_gets_bash_verdict_a_valid_one_keeps_scorecards(new_repo, monkeypatch, capsys) -> None:
    # 2026-12-05: one apostrophe in a comment inside a single-quoted `ssh '...'` script closed the
    # quote; Scorecard's "Possibly incomplete results" read like a tool fault, and the file was broken
    broken = ("#!/bin/bash\nssh h 'sudo install -d /x || exit 1\n"
              "sudo install -m 0644 a /x/a || exit 1   # host-kit's writer\n"
              "pip install y'\nif (true); then echo ok; fi\n# a (paren) comment\n")
    valid = "#!/bin/bash\nssh h 'pip install x'\n"
    repo = tracked_repo(new_repo, {"ops/deploy.sh": broken, "ops/ok.sh": valid})
    err = "Possibly incomplete results: error parsing shell code"
    stub(monkeypatch, finding("ops/deploy.sh", 0, "Error", snippet="pip install y", message=err),
         finding("ops/ok.sh", 2, "Error", snippet="pip install x", message=err))
    rc, out = gate(repo, capsys)
    assert rc == 1, out
    deploy = next(ln for ln in out.splitlines() if "ops/deploy.sh|unparsed" in ln)
    assert "NOT VALID SHELL (bash -n)" in deploy and " -- L0 " not in deploy, deploy
    ok = next(ln for ln in out.splitlines() if "ops/ok.sh|unparsed" in ln)
    assert "NOT VALID SHELL" not in ok and "Possibly incomplete results" in ok, ok
