"""ci-mcp-contract (ci_kit/mcp_contract.py): a server's tools/list equals its committed snapshot and
every tool is described and annotated. Bad -> 1, good -> 0, blind -> 2: first on saved lists
(`--served`, no Node.js), then end to end through the pinned Inspector against a stdio fake server."""
from __future__ import annotations

import json
import pathlib
import shutil
import sys

import pytest

from ci_kit import mcp_contract as mc
from ci_kit import mcp_contract_selftest as st

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="the Inspector half needs Node.js")


def _save(path: pathlib.Path, tools: list[dict]) -> pathlib.Path:
    path.write_text(json.dumps({"tools": tools}), encoding="utf-8")
    return path


@pytest.fixture
def snap(tmp_path: pathlib.Path) -> pathlib.Path:
    return _save(tmp_path / "snap.json", st.BASE)


# ---------------------------------------------------------------- saved lists (no Node.js)

def test_good_an_equal_list_in_another_order_with_other_top_level_keys_is_clean(tmp_path, snap, capsys) -> None:
    served = tmp_path / "served.json"
    served.write_text(json.dumps({"generated_by": "something else", "tools": list(reversed(st.BASE))}), encoding="utf-8")
    assert mc.main(["--check", str(snap), "--served", str(served)]) == 0
    assert "clean -- 5 tool(s)" in capsys.readouterr().out


def test_bad_a_rename_names_both_sides(tmp_path, snap, capsys) -> None:
    served = _save(tmp_path / "served.json", [st.tool("get_apple_v2"), *st.BASE[1:]])
    assert mc.main(["--check", str(snap), "--served", str(served)]) == 1
    out = capsys.readouterr().out
    assert "tools added: ['get_apple_v2']" in out and "tools removed: ['get_apple']" in out


def test_bad_a_changed_annotation_is_a_contract_change(tmp_path, snap) -> None:
    served = _save(tmp_path / "served.json", [*st.BASE[:3], st.tool("delete_dune", False, False), *st.BASE[4:]])
    assert mc.main(["--check", str(snap), "--served", str(served)]) == 1


@pytest.mark.parametrize(("bad", "finding"), [
    (st.tool("x_tool", ro=None), "x_tool: no readOnlyHint"),
    (st.tool("x_tool", False, None), "x_tool: not read-only and no destructiveHint"),
    (st.tool("x_tool", desc=""), "x_tool: empty description"),
])
def test_bad_an_unannotated_or_undescribed_tool_fails_even_when_snapshotted(tmp_path, bad, finding, capsys) -> None:
    both = _save(tmp_path / "s.json", [*st.BASE, bad])
    assert mc.main(["--check", str(both), "--served", str(both)]) == 1
    assert finding in capsys.readouterr().out


def test_bad_a_forbidden_name_fails_and_a_near_miss_does_not(tmp_path, capsys) -> None:
    forbid = tmp_path / "forbid.txt"
    forbid.write_text("# verbs never served\n(^|_)place(_|$)\n", encoding="utf-8")
    hit = _save(tmp_path / "hit.json", [*st.BASE, st.tool("Shop_placeOrder")])
    assert mc.main(["--check", str(hit), "--served", str(hit), "--forbid-file", str(forbid)]) == 1
    assert "Shop_placeOrder: name matches forbidden pattern" in capsys.readouterr().out
    near = _save(tmp_path / "near.json", [*st.BASE, st.tool("replacement_cost")])
    assert mc.main(["--check", str(near), "--served", str(near), "--forbid-file", str(forbid)]) == 0


def test_write_then_check_round_trips(tmp_path) -> None:
    served = _save(tmp_path / "served.json", list(reversed(st.BASE)))
    out = tmp_path / "nested" / "snap.json"
    assert mc.main(["--write", str(out), "--served", str(served)]) == 0
    assert [t["name"] for t in json.loads(out.read_text(encoding="utf-8"))["tools"]] == sorted(t["name"] for t in st.BASE)
    assert mc.main(["--check", str(out), "--served", str(served)]) == 0


@pytest.mark.parametrize("case", ["missing snapshot", "snapshot not json", "served not json", "no tools key",
                                  "empty forbid file", "forbid not a regex", "served and a server", "no server",
                                  "selftest with a flag"])
def test_blind_is_two_never_zero(tmp_path, snap, case, capsys) -> None:
    good = _save(tmp_path / "served.json", st.BASE)
    junk = tmp_path / "junk.json"
    junk.write_text("not json", encoding="utf-8")
    nokey = tmp_path / "nokey.json"
    nokey.write_text("{}", encoding="utf-8")
    empty = tmp_path / "empty.txt"
    empty.write_text("# only a comment\n", encoding="utf-8")
    broken = tmp_path / "broken.txt"
    broken.write_text("(unclosed\n", encoding="utf-8")
    argv = {
        "missing snapshot": ["--check", str(tmp_path / "missing.json"), "--served", str(good)],
        "snapshot not json": ["--check", str(junk), "--served", str(good)],
        "served not json": ["--check", str(snap), "--served", str(junk)],
        "no tools key": ["--check", str(snap), "--served", str(nokey)],
        "empty forbid file": ["--check", str(snap), "--served", str(good), "--forbid-file", str(empty)],
        "forbid not a regex": ["--check", str(snap), "--served", str(good), "--forbid-file", str(broken)],
        "served and a server": ["--check", str(snap), "--served", str(good), "--", sys.executable, "x.py"],
        "no server": ["--check", str(snap)],
        "selftest with a flag": ["--selftest", "--served", str(good)],
    }[case]
    assert mc.main(argv) == 2
    assert "DID NOT LOOK" in capsys.readouterr().out or case == "selftest with a flag"


def test_an_unset_inherited_env_name_is_blind(monkeypatch) -> None:
    monkeypatch.delenv("CI_KIT_TEST_UNSET_NAME", raising=False)
    with pytest.raises(mc.CouldNotLook, match="not set"):
        mc.mcp_inspector.server_env(["CI_KIT_TEST_UNSET_NAME"])
    monkeypatch.setenv("CI_KIT_TEST_SET_NAME", "v")
    assert mc.mcp_inspector.server_env(["CI_KIT_TEST_SET_NAME", "B=$CI_KIT_TEST_SET_NAME/x"]) == [
        "CI_KIT_TEST_SET_NAME=v", "B=v/x"]


def test_no_node_means_the_selftest_is_blind_not_green(monkeypatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert st.selftest() == 2


# ---------------------------------------------------------------- end to end through the Inspector

@needs_node
def test_the_selftest_passes_end_to_end() -> None:
    assert mc.main(["--selftest"]) == 0


@needs_node
def test_end_to_end_a_live_rename_is_red_and_a_dead_server_is_blind(tmp_path, capsys) -> None:
    server = tmp_path / "server.py"
    server.write_text(st.FAKE_SERVER, encoding="utf-8")
    raw = tmp_path / "raw.json"
    raw.write_text(json.dumps(st.BASE), encoding="utf-8")
    snap = tmp_path / "snap.json"
    target = ["--", sys.executable, str(server), str(raw)]
    assert mc.main(["--write", str(snap), *target]) == 0
    assert mc.main(["--check", str(snap), *target]) == 0
    raw.write_text(json.dumps([st.tool("get_apple_v2"), *st.BASE[1:]]), encoding="utf-8")
    assert mc.main(["--check", str(snap), *target]) == 1
    assert "get_apple_v2" in capsys.readouterr().out
    assert mc.main(["--check", str(snap), "--timeout", "20", "--", sys.executable, "-c", "pass"]) == 2


def test_bad_a_value_moving_from_1_to_true_is_a_contract_change(tmp_path) -> None:
    # dict equality says 1 == True, so the comparison must be on the rendered JSON
    one, true = (dict(st.BASE[0], inputSchema={"type": "object", "default": v}) for v in (1, True))
    committed = _save(tmp_path / "snap.json", [one, *st.BASE[1:]])
    served = _save(tmp_path / "served.json", [true, *st.BASE[1:]])
    assert mc.main(["--check", str(committed), "--served", str(served)]) == 1


def test_a_strict_cp1252_stdout_still_reports_instead_of_crashing(tmp_path, monkeypatch) -> None:
    import io

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", errors="strict"))
    committed = _save(tmp_path / "snap.json", st.BASE)
    served = _save(tmp_path / "served.json", [st.tool("get_apple", desc="a → b"), *st.BASE[1:]])
    assert mc.main(["--check", str(committed), "--served", str(served)]) == 1
    sys.stdout.flush()
    assert b"tools/list differs" in raw.getvalue()


def _cache_prefix(cache: pathlib.Path) -> pathlib.Path:
    import hashlib

    lock = (mc.mcp_inspector.LOCK_DIR / "package-lock.json").read_bytes()
    return cache / f"mcp-inspector-{mc.mcp_inspector.pinned_version()}-{hashlib.sha256(lock).hexdigest()[:12]}"


@pytest.mark.parametrize("broken", ["no node_modules", "package.json not json", "bin missing"])
def test_a_broken_cache_marked_complete_is_set_aside_and_reinstalled_not_exit_1(tmp_path, monkeypatch, broken) -> None:
    monkeypatch.delenv("CI_KIT_MCP_INSPECTOR", raising=False)
    monkeypatch.setenv("CI_KIT_CACHE_DIR", str(tmp_path))
    prefix = _cache_prefix(tmp_path)
    pkg = prefix / "node_modules" / mc.mcp_inspector.PACKAGE
    prefix.mkdir(parents=True)
    (prefix / ".complete").write_text("x\n", encoding="utf-8")
    if broken != "no node_modules":
        pkg.mkdir(parents=True)
        body = "{not json" if broken == "package.json not json" else json.dumps({"bin": {"mcp-inspector": "cli.js"}})
        (pkg / "package.json").write_text(body, encoding="utf-8")
    # with npm absent the reinstall cannot run: the proof is that it was ATTEMPTED (exit 2), not a crash
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(mc.CouldNotLook, match="npm is not on PATH"):
        mc.mcp_inspector.launcher(log=False)
    assert not prefix.exists(), "the broken tree is still in place, so every later run hits it again"


def test_env_values_an_unset_var_is_blind_and_a_doubled_dollar_is_literal(monkeypatch) -> None:
    monkeypatch.delenv("CI_KIT_TEST_UNSET_NAME", raising=False)
    monkeypatch.setenv("CI_KIT_TEST_SET_NAME", "v")
    for bad in ("A=$CI_KIT_TEST_UNSET_NAME", "A=${CI_KIT_TEST_UNSET_NAME}/x", "A=cost $"):
        with pytest.raises(mc.CouldNotLook):
            mc.mcp_inspector.server_env([bad])
    assert mc.mcp_inspector.server_env(["A=${CI_KIT_TEST_SET_NAME}x", "B=$$5"]) == ["A=vx", "B=$5"]
