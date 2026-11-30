"""ci-sql-casts's shapes (moved from the source repo's unit tests when its wrapper was retired): each
rule's red and green shape, the forms a line regex got wrong, the Rule-D key's exact shape and its
recorded KNOWN MISSES, and the blind paths. A parser or key regression shows as a named shape, not
a count. The CLI contract (bad 1 / good 0 / blind 2) is tests/test_sql_casts_must_fire.py.
"""
from __future__ import annotations

import pytest

pytest.importorskip("sqlglot")

from _sqlrepo import tracked_repo  # noqa: E402
from conftest import NL  # noqa: E402

from ci_kit import discover  # noqa: E402
from ci_kit.sql import casts  # noqa: E402

CFG = casts.Config()


def _scan(src: str, rel: str = "x.py") -> tuple[list[str], set[str], set[str]]:
    return casts.scan_text(rel, src, CFG)


def _q(sql: str) -> str:
    """A one-line python module calling `q()` on `sql`."""
    return "q(" + repr(sql) + ")"


def _w(cond: str) -> str:
    """A python module calling `q()` on a whole statement whose WHERE is `cond`."""
    return _q("SELECT 1 FROM t WHERE " + cond)


# ── Rule A: a bind spelled `:x::type` ───────────────────────────────────────────────────────

def test_rule_a_flags_a_bind_adjacent_cast() -> None:
    assert _scan("rows = q('SELECT :x::int FROM t')")[0]


def test_rule_a_ignores_column_cast_chains() -> None:
    a, _, _ = _scan("q('SELECT (ts AT TIME ZONE $$UTC$$)::date::text, updated_at::text FROM t')")
    assert a == [], f"column-cast chains must not trip Rule A: {a}"


# ── Rule B: CAST(:p AS <a type asyncpg will not encode from a str>) ─────────────────────────

def test_rule_b_flags_a_temporal_cast() -> None:
    assert "x.py|CAST(:since AS timestamptz)" in _scan(_w("ts >= CAST(:since AS timestamptz)"))[1]


def test_rule_b_ignores_str_safe_types() -> None:
    keys = _scan("q('SELECT CAST(:a AS jsonb), CAST(:b AS text), CAST(:c AS vector)')")[1]
    assert keys == set(), f"json/text/vector casts must not be flagged: {keys}"


def test_rule_b_ignores_the_double_cast_through_text() -> None:
    """The canonical fix: the outer cast's operand is a Cast node, not a bind."""
    assert _scan(_q("SELECT CAST(CAST(:as_of AS text) AS timestamptz)"))[1] == set()


def test_rule_b_honors_its_inline_waiver_in_python_and_in_sql() -> None:
    for src in (_q("SELECT CAST(:t AS date)") + "  # asyncpg-cast-ok",
                _q("SELECT CAST(:t AS date)  -- asyncpg-cast-ok")):
        assert _scan(src)[1] == set(), f"the waiver in {src!r} must suppress the flag"


def test_rule_b_waiver_is_scoped_to_its_own_line() -> None:
    src = ("q('''" + NL + "SELECT CAST(:a AS date),  -- asyncpg-cast-ok" + NL
           + "       CAST(:b AS date)" + NL + "''')")
    assert _scan(src)[1] == {"x.py|CAST(:b AS date)"}


def test_a_new_unbaselined_rule_b_site_is_a_problem() -> None:
    probs = casts.problems([], {"app/new.py|CAST(:when AS timestamptz)"}, set(), set(), set(), CFG)
    assert any("RULE B" in p and "app/new.py" in p for p in probs)


# ── the shapes a line regex got wrong ───────────────────────────────────────────────────────

def test_a_cast_inside_a_cte_is_a_use() -> None:
    src = _q("WITH w AS (SELECT CAST(:since AS date) AS d) SELECT d FROM w")
    assert _scan(src)[1] == {"x.py|CAST(:since AS date)"}


def test_a_string_literal_containing_a_cast_is_data() -> None:
    src = _q("SELECT 'a::b', ':x::date' AS s, 'CAST(:y AS date)' AS t FROM u")
    assert _scan(src) == ([], set(), set())


def test_a_commented_out_cast_is_not_a_cast() -> None:
    """Whole-line AND trailing SQL comments are both mentions."""
    src = ("q('''" + NL + "    -- never write CAST(:until AS date) or :anchor - make_interval(secs => :x)"
           + NL + "    SELECT 1 FROM t WHERE a = 1  -- nor :z::date, CAST(:w AS date)" + NL + "''')")
    assert _scan(src) == ([], set(), set())


def test_a_docstring_mention_is_not_a_use_but_a_call_argument_is() -> None:
    """A baseline entry derived from prose is a permission nobody granted."""
    doc_only = ("def f():" + NL
                + '    """The old SQL used CAST(:as_of AS timestamptz) - make_interval(...) inline."""'
                + NL + "    return 1")
    assert _scan(doc_only, "app_repo.py") == ([], set(), set())
    assert _scan(_w("ts >= CAST(:as_of AS timestamptz)"), "app_repo.py")[1] == {
        "app_repo.py|CAST(:as_of AS timestamptz)"}


def test_unparseable_sql_exits_2_never_passes() -> None:
    with pytest.raises(SystemExit) as got:
        _scan(_q("SELECT FROM WHERE CAST(:x AS"))
    assert got.value.code == 2


# ── Rule C: temporal arithmetic on a bare bind, the SQL clock on the left ───────────────────

def test_rule_c_flags_a_bare_bind_in_date_arithmetic() -> None:
    """'operator is not unique: date + unknown', on every firing."""
    a = _scan(_w("event_date BETWEEN current_date AND current_date + :h"))[0]
    assert len(a) == 1 and "temporal arithmetic" in a[0]
    assert len(_scan(_w("ts > now() - :age"))[0]) == 1


def test_rule_c_accepts_the_cast_and_the_interval_product() -> None:
    assert _scan(_w("d < current_date + CAST(:h AS integer)"))[0] == []
    assert _scan(_w("ts > now() - :h * INTERVAL '1 hour'"))[0] == []
    assert _scan(_w("ts > now() - (INTERVAL '1 day' * :days)"))[0] == []


# ── Rule D: the bind on the LEFT, which Rule C cannot see ───────────────────────────────────

_OUTAGE = _w("a AND created_at > :anchor - make_interval(secs => :within)")


def test_rule_d_flags_the_shape_rule_c_was_blind_to() -> None:
    """asyncpg sends `:anchor` as `unknown`, Postgres reads interval-minus-interval, and the
    comparison becomes `timestamptz > interval` (42883). The first assertion pins the GAP, so
    narrowing Rule D back to the clock-on-the-left form fails here."""
    a, _, d = _scan(_OUTAGE, "app/jobs_repo.py")
    assert a == [], "Rule C never saw this shape -- that blindness is what Rule D exists for"
    assert d == {"app/jobs_repo.py|:anchor - make_interval"}


def test_rule_d_flags_the_interval_literal_form_too() -> None:
    d = _scan(_w("ts >= :since AND ts < :until + interval '1 day'"))[2]
    assert d == {"x.py|:until + interval"}, "`:since` is resolved by its own bare comparison"


def test_wrapping_the_bind_removes_it_from_the_population() -> None:
    """A FIXED SITE MUST LEAVE THE SET, or the ratchet can never shrink."""
    fixed = _w("created_at > CAST(:anchor AS timestamptz) - make_interval(secs => :within)")
    assert _scan(fixed)[2] == set()


def test_rule_d_ignores_the_multiplier_form() -> None:
    assert _scan(_w("ts > now() - :days * interval '1 day'"))[2] == set()


def test_rule_bs_waiver_does_not_silence_rule_d() -> None:
    """The fix for Rule D (a CAST) is itself a Rule-B flag, so it carries Rule B's waiver forever;
    one shared token would make the fixed-then-reverted line invisible to Rule D."""
    assert _scan(_OUTAGE + "  # asyncpg-cast-ok")[2] == {"x.py|:anchor - make_interval"}
    assert _scan(_OUTAGE + "  # asyncpg-bind-ok")[2] == set()
    assert _scan(_q("SELECT CAST(:t AS date)") + "  # asyncpg-cast-ok")[1] == set()


def test_the_rule_d_key_carries_the_operator_and_the_operand_kind() -> None:
    """A key too coarse is a baseline that permits what it never saw: file + bind NAME alone let one
    baselined `:t` permit every future `:t +/- interval` in that file."""
    assert _scan(_w("ts > :t - make_interval(days => :n)"))[2] == {"x.py|:t - make_interval"}
    assert _scan(_w("ts < :t + make_interval(days => :n)"))[2] == {"x.py|:t + make_interval"}
    lit = _scan(_w("ts < :t + interval '1 day'"))[2]
    assert lit == {"x.py|:t + interval"}, "the operand KIND is part of the site"
    # ...but retuning a window is not a new site: the kind is normalised, not the text.
    assert _scan(_w("ts < :t + interval '5 minutes'"))[2] == lit


def test_rule_d_known_misses_are_deliberate_and_recorded() -> None:
    """THE RULE WAS NARROWED BACK. The mirrored form, a parenthesised operand and an identifier
    operand once matched, and each produced a key that could collide with a baselined one. If a
    change makes any of these match, re-derive the key first; do not simply delete the assertion.
    A PREPARE against a migrated database closes all of them."""
    for cond in ("ts < make_interval(days => :n) + :until", "ts < interval '1 day' + :until",
                 "ts > :anchor - (interval '1 day')", "ts > :t - '1 day'::interval",
                 "ts > :t - CAST(:w AS interval)", "ts > :t - -interval '1 day'"):
        assert _scan(_w(cond))[2] == set(), cond
    # TWO SITES IN ONE FILE SHARE ONE KEY: line-number independence is the deliberate trade.
    two = _w("a > :t + make_interval(days => :n)") + NL + _w("b > :t + make_interval(days => :m)")
    assert _scan(two)[2] == {"x.py|:t + make_interval"}
    # a python comment mention is not a string value; the shape with no space before the quote is.
    assert _scan("x = 1  # never write :t - interval '1 day'")[2] == set()
    assert _scan(_w("ts < :until + interval'1 day'"))[2] == {"x.py|:until + interval"}


def test_rule_d_does_not_guess_at_an_identifier_on_the_right() -> None:
    """An identifier's type is not knowable from its shape (`:k + r.rank` is arithmetic on a number)."""
    assert _scan(_q("SELECT 1.0 / (:rrf_k + r.rank) FROM r"))[2] == set()
    assert _scan(_w("ts > :anchor - w.cooldown"))[2] == set()


def test_a_wrapped_statement_keeps_its_key_so_a_reformat_cannot_launder_it() -> None:
    """As a line scan, a wrap moved the key out of the live set, and re-freezing the baseline
    deleted the row while the site stayed. A parsed statement has no lines to wrap."""
    wrapped = ("q('''" + NL + "    SELECT 1 FROM t WHERE created_at > :anchor" + NL
               + "        - make_interval(secs => :within)" + NL + "''')")
    flat = _w("created_at > :anchor - make_interval(secs => :within)")
    assert _scan(wrapped)[2] == {"x.py|:anchor - make_interval"} == _scan(flat)[2]


def test_a_new_unbaselined_rule_d_site_is_a_problem_naming_the_failure_it_prevents() -> None:
    probs = casts.problems([], set(), {"app/new.py|:cutoff + interval"}, set(), set(), CFG)
    assert any("RULE D" in p and "app/new.py" in p for p in probs)
    assert any("42883" in p for p in probs), "the message must name the failure it prevents"


# ── blind paths: exit 2 means the gate did not finish looking ───────────────────────────────

def _repo_cfg(new_repo, dirs: tuple[str, ...], required: tuple[str, ...]) -> casts.Config:
    root = tracked_repo(new_repo, {"app/a.py": "x = 1" + NL, "lib/b.py": "y = 2" + NL})
    return casts.Config(root=root, scan_dirs=dirs, required_dirs=required)


def test_a_declared_dir_that_yields_nothing_exits_2(new_repo, monkeypatch) -> None:
    """The per-directory floor: a sparse checkout or a partly deleted index."""
    cfg = _repo_cfg(new_repo, ("app", "lib"), ("app", "lib"))
    assert len(casts.iter_files(cfg)) == 2
    real = discover.tracked
    monkeypatch.setattr(discover, "tracked",
                        lambda dirs, **kw: [] if tuple(dirs) == ("lib",) else real(dirs, **kw))
    with pytest.raises(SystemExit) as got:
        casts.iter_files(cfg)
    assert got.value.code == 2


def test_a_dir_that_does_not_exist_exits_2_not_clean(new_repo) -> None:
    with pytest.raises(SystemExit) as got:
        casts.iter_files(_repo_cfg(new_repo, ("no_such_dir",), ()))
    assert got.value.code == 2


def test_coverage_may_grow_and_may_not_shrink(new_repo) -> None:
    """`required_dirs` catches the DECLARATION shrinking, which a per-dir floor cannot."""
    with pytest.raises(SystemExit) as got:
        casts.iter_files(_repo_cfg(new_repo, ("app",), ("app", "lib")))
    assert got.value.code == 2


def test_an_unreadable_file_exits_2_not_1(tmp_path) -> None:
    """Indexing from git can name a file the worktree lacks; 1 is the FINDINGS code."""
    with pytest.raises(SystemExit) as got:
        casts.scan_files([tmp_path / "does_not_exist.py"], casts.Config(root=tmp_path))
    assert got.value.code == 2


def test_the_selftest_reports_a_shared_waiver_token() -> None:
    """A LIST, NOT AN EXIT CODE: a selftest that stopped returning findings must be noticed."""
    assert casts.selftest(CFG) == []
    regressed = casts.selftest(casts.Config(d_waiver=CFG.waiver))
    assert isinstance(regressed, list) and regressed
