"""runner_plan_seconds times the DECISION, apart from what the decision then serves (v1.92.0).

runner_decide_seconds runs from the tick's lock to the first publish, so it also carries every
reclaim and start the plan granted; a busy tick read as a slow reader on it (2026-12-02:
p90 53 s under load, 18 s idle). runner_plan_seconds must be taken AFTER the allocator answers and
BEFORE anything the plan grants runs, and must reach the first publish. Held on the packaged script's
own text -- the ordering is the contract, and a later edit that moves the stamp below a start (or
drops its emit) fails here.
"""

from __future__ import annotations

import re

from ci_kit.runners.scripts import SH_DIR

SUP = (SH_DIR / "supervisor.sh").read_text(encoding="utf-8")
LINES = SUP.split("\n")


def _first(pattern: str, start: int = 0) -> int:
    rx = re.compile(pattern)
    for i in range(start, len(LINES)):
        if rx.search(LINES[i]):
            return i
    raise AssertionError(f"no line matches {pattern!r} after line {start + 1}")


def test_the_stamp_follows_the_allocators_answer_and_precedes_every_start():
    t0 = _first(r"^TICK_T0=\$\(date \+%s\)")
    plan = _first(r'^plan="\$\(decide ', t0)
    stamp = _first(r"^PLAN_S=\$\(\( \$\(date \+%s\) - TICK_T0 \)\)$", plan)
    # nothing the plan grants may run between the answer and the stamp
    for i in range(plan + 1, stamp):
        assert not re.search(r"\bfill \"|gh_api DELETE|guest 30 docker rm", LINES[i]), (i + 1, LINES[i])
    first_reclaim = _first(r"gh_api DELETE ", plan)
    first_fill = _first(r'\bfill "\$\{repo\}"', plan)
    assert stamp < first_reclaim and stamp < first_fill


def test_the_gauge_is_emitted_before_the_first_publish_beside_decide():
    decide = _first(r'^emit "\$\{MP\}runner_decide_seconds ')
    gauge = _first(r'^emit "\$\{MP\}runner_plan_seconds \$\{PLAN_S\}"$')
    first_publish_after = _first(r"^publish$", decide)
    assert decide < gauge < first_publish_after


def test_must_fire_a_stamp_moved_below_a_start_is_caught():
    # the check above, run against a copy with the stamp moved past the first fill: it must fail
    moved = [ln for ln in LINES if not ln.startswith("PLAN_S=")]
    fill_at = next(i for i, ln in enumerate(moved) if re.search(r'\bfill "\$\{repo\}"', ln))
    moved.insert(fill_at + 1, "PLAN_S=$(( $(date +%s) - TICK_T0 ))")
    stamp = next(i for i, ln in enumerate(moved) if ln.startswith("PLAN_S="))
    first_fill = next(i for i, ln in enumerate(moved) if re.search(r'\bfill "\$\{repo\}"', ln))
    assert not stamp < first_fill
