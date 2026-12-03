"""ci_kit.sql.code_edges: which module reads and which writes each table, and how much it read.

A reader, not a gate, so its contract is the MAP plus its coverage: a write is the statement's
TARGET only, an unparseable value is counted (never silently dropped), and a scope that names
nothing is exit 2 (an empty map from it would read as "no edges").
"""

from __future__ import annotations

import ast
import json
import pathlib

import pytest
from sqlglot import exp

from ci_kit.sql import code_edges as ce
from ci_kit.sql import sqlast

NL = chr(10)
Q3 = '"' * 3


def _edges(sql: str) -> list[tuple[str, str]]:
    return [e for s in sqlast.one(sql).statements for e in ce.statement_edges(s)]


def _write(root: pathlib.Path, rel: str, body: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


def test_an_INSERT_writes_its_target_and_READS_its_source() -> None:
    """The reader this replaced marked every table under the INSERT node written."""
    assert _edges("INSERT INTO a.x (c) SELECT c FROM b.y") == [("a.x", "writes"), ("b.y", "reads")]


@pytest.mark.parametrize(("sql", "want"), [
    ("UPDATE a.x SET c = 1 FROM b.y WHERE b.y.k = a.x.k", [("a.x", "writes"), ("b.y", "reads")]),
    ("DELETE FROM a.x USING b.y WHERE b.y.k = a.x.k", [("a.x", "writes"), ("b.y", "reads")]),
    ("DELETE FROM a.x WHERE EXISTS (SELECT 1 FROM b.y)", [("a.x", "writes"), ("b.y", "reads")]),
    ("TRUNCATE a.x, b.y", [("a.x", "writes"), ("b.y", "writes")]),
    ("WITH d AS (DELETE FROM a.x RETURNING *) INSERT INTO b.y SELECT * FROM d",
     [("b.y", "writes"), ("a.x", "writes")]),
    ("INSERT INTO a.x VALUES (1) ON CONFLICT (c) DO UPDATE SET c = 2", [("a.x", "writes")]),
])
def test_write_targets(sql: str, want: list[tuple[str, str]]) -> None:
    assert sorted(_edges(sql)) == sorted(want)


@pytest.mark.parametrize(("sql", "want"), [
    ("CREATE TABLE s.snap AS SELECT * FROM s.src", [("s.snap", "writes"), ("s.src", "reads")]),
    ("SELECT * INTO s.new FROM s.old", [("s.new", "writes"), ("s.old", "reads")]),
])
def test_a_table_the_statement_CREATES_is_written(sql: str, want: list[tuple[str, str]]) -> None:
    assert sorted(_edges(sql)) == sorted(want)


def test_names_fold_the_way_postgres_folds_them() -> None:
    """Unquoted `S.T` IS `s.t`; quoted `"S"."T"` is another table."""
    assert _edges('SELECT 1 FROM S.T JOIN s.t ON true JOIN "S"."T" ON true') == [("s.t", "reads"), ("S.T", "reads")]


def test_a_name_with_a_hole_is_counted_never_an_edge() -> None:
    holes: list[str] = []
    stmts = sqlast.sites("m.py", "def f(t, sc):\n    return f'DELETE FROM s.{t} WHERE k IN (SELECT k FROM {sc}.u)'\n",
                         ast.parse("def f(t, sc):\n    return f'DELETE FROM s.{t} WHERE k IN (SELECT k FROM {sc}.u)'\n"))
    assert [e for s in stmts for st in s.statements for e in ce.statement_edges(st, holes)] == []
    assert len(holes) == 2


@pytest.mark.parametrize("body", [
    "SELECT * FROM s.t{x}", "SELECT * FROM s.t_{x}", "SELECT * FROM {x}_raw.t",
    "INSERT INTO s.t{x} (a) VALUES (1)",
])
def test_a_hole_GLUED_to_a_name_maps_nothing_from_the_value(tmp_path: pathlib.Path, body: str) -> None:
    """The fill spaces a hole off, so `s.t{x}` parses as `s.t` aliased: a wrong name, once a wrong
    WRITE. Found at review; no name in such a value is trusted, all are counted as holes."""
    _write(tmp_path, "src/r.py", "def f(x):" + NL + f"    return f'{body}'" + NL)
    got = ce.code_edges(tmp_path, ["src"])
    assert got["edges"] == [] and got["holes"] == 1


def test_a_hole_that_is_a_whole_clause_keeps_the_value(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "src/r.py", "def f(where):" + NL + "    return f'SELECT * FROM s.t {where}'" + NL)
    got = ce.code_edges(tmp_path, ["src"])
    assert got["edges"] == [{"src": "src/r.py", "dst": "s.t", "kind": "reads"}] and got["holes"] == 0


def test_a_MERGE_writes_its_target_only() -> None:
    sql = ("MERGE INTO a.x t USING b.y s ON t.k = s.k "
           "WHEN MATCHED THEN UPDATE SET c = s.c WHEN NOT MATCHED THEN INSERT (k) VALUES (s.k)")
    stmt = sqlast.one(sql).statements[0]
    assert isinstance(stmt, exp.Merge)
    assert sorted(ce.statement_edges(stmt)) == [("a.x", "writes"), ("b.y", "reads")]


def test_lower_case_merge_into_is_prose() -> None:
    src = "msg = 'merge into main once green'" + NL

    assert sqlast.sites("m.py", src, ast.parse(src)) == []


def test_an_unqualified_name_is_not_an_edge() -> None:
    """A CTE alias and an unqualified table look the same; the map does not guess."""
    assert _edges("WITH r AS (SELECT 1 FROM s.t) SELECT * FROM r JOIN u ON true") == [("s.t", "reads")]


def test_a_CTE_named_like_a_keyword_is_still_SQL() -> None:
    """`ref` tokenizes as a keyword: `WITH ref AS (...)` was read as prose and every table in it
    was invisible to every gate."""
    assert _edges("WITH ref AS (SELECT max(d) d FROM a.x) SELECT d FROM ref") == [("a.x", "reads")]


def test_the_tree_dedups_per_module_and_counts_coverage(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "app/repos/one.py", NL.join([
        "from sqlalchemy import text",
        f"Q = {Q3}INSERT INTO s.a SELECT * FROM s.b{Q3}",
        "def f(t):",
        "    return text(f'SELECT * FROM s.b WHERE k = :k AND {t}')",
        "def g():",
        "    return text('SELECT FROM WHERE (((')",
    ]))
    _write(tmp_path, "app/repos/two.py", "x = 'UPDATE s.a SET c = 1'" + NL)
    _write(tmp_path, "app/repos/broken.py", "def (:" + NL)
    got = ce.code_edges(tmp_path, ["app/repos"])
    assert got["edges"] == [
        {"src": "app/repos/one.py", "dst": "s.a", "kind": "writes"},
        {"src": "app/repos/one.py", "dst": "s.b", "kind": "reads"},
        {"src": "app/repos/two.py", "dst": "s.a", "kind": "writes"},
    ]
    assert (got["files"], got["parsed"], got["failed"]) == (3, 3, 2)
    assert any("broken.py" in u for u in got["unparsed"])
    assert any("one.py:6" in u for u in got["unparsed"])


def test_a_glob_dir_expands_sorted_one_segment(tmp_path: pathlib.Path) -> None:
    for name in ("zeta", "alpha"):
        _write(tmp_path, f"app/plugins/{name}/repos/r.py", f"Q = 'SELECT 1 FROM {name}.t'" + NL)
    _write(tmp_path, "app/plugins/alpha/deeper/repos/r.py", "Q = 'SELECT 1 FROM no.t'" + NL)
    got = ce.code_edges(tmp_path, ["app/plugins/*/repos"])
    assert [e["src"] for e in got["edges"]] == ["app/plugins/alpha/repos/r.py", "app/plugins/zeta/repos/r.py"]


@pytest.mark.parametrize("dirs", [["nope"], ["app/*/nope"], ["empty"], ["src", "empty"], ["src", "e*"]])
def test_a_scope_that_names_nothing_is_exit_2(tmp_path: pathlib.Path, dirs: list[str],
                                               capsys: pytest.CaptureFixture[str]) -> None:
    """Each DIR must hold python: a renamed or emptied directory would otherwise drop out of the
    map with exit 0 while the rest of the scope still read."""
    (tmp_path / "empty").mkdir()
    _write(tmp_path, "src/r.py", "Q = 'SELECT 1 FROM s.a'" + NL)
    out = tmp_path / "edges.json"
    assert ce.main([str(tmp_path), "--dirs", *dirs, "--out", str(out)]) == 2
    assert not out.exists()
    assert "DID NOT FINISH LOOKING" in capsys.readouterr().err


def test_the_cli_writes_the_json(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "src/r.py", "Q = 'DELETE FROM s.a'" + NL)
    out = tmp_path / "edges.json"
    assert ce.main([str(tmp_path), "--dirs", "src", "--out", str(out)]) == 0
    got = json.loads(out.read_text(encoding="utf-8"))
    assert got["edges"] == [{"src": "src/r.py", "dst": "s.a", "kind": "writes"}]
    assert (got["files"], got["parsed"], got["failed"], got["unparsed"]) == (1, 1, 0, [])


def test_an_unwritable_out_is_exit_2_not_1(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "src/r.py", "Q = 'DELETE FROM s.a'" + NL)
    assert ce.main([str(tmp_path), "--dirs", "src", "--out", str(tmp_path / "no" / "such" / "x.json")]) == 2


def test_a_BOM_module_is_read(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "src/r.py", chr(0xFEFF) + "Q = 'DELETE FROM s.a'" + NL)
    got = ce.code_edges(tmp_path, ["src"])
    assert got["failed"] == 0 and got["edges"] == [{"src": "src/r.py", "dst": "s.a", "kind": "writes"}]


def test_the_cli_reads_an_args_file_with_comments(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "src/a/r.py", "Q = 'SELECT 1 FROM s.a'" + NL)
    _write(tmp_path, "src/b/r.py", "Q = 'SELECT 1 FROM s.b'" + NL)
    args = tmp_path / "edges.args"
    out = tmp_path / "edges.json"
    args.write_text(NL.join(["# the swept dirs", "--dirs", "src/*", "", "--out", str(out)]) + NL,
                    encoding="utf-8")
    assert ce.main([str(tmp_path), f"@{args}"]) == 0
    got = json.loads(out.read_text(encoding="utf-8"))
    assert [e["dst"] for e in got["edges"]] == ["s.a", "s.b"]


def test_sites_on_unparsed_keeps_reading_the_module() -> None:
    src = "a = 'SELECT FROM WHERE ((('" + NL + "b = 'SELECT 1 FROM s.t'" + NL

    with pytest.raises(sqlast.Unparsed):
        sqlast.sites("m.py", src, ast.parse(src))
    seen: list[sqlast.Unparsed] = []
    got = sqlast.sites("m.py", src, ast.parse(src), on_unparsed=seen.append)
    assert [s.line for s in got] == [2] and len(seen) == 1 and "m.py:1" in str(seen[0])
