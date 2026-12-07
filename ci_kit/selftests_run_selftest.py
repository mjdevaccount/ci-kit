"""ci-selftests-run's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).
Every case builds its own input; none reads the caller's checkout."""
from __future__ import annotations

import pathlib
import tempfile

from ci_kit.selftests_run import (
    _PY_FLAG,
    CannotLook,
    PowerShellUnavailable,
    chained_modules,
    ci_runs,
    ci_tool_steps,
    close_forward,
    declared,
    flag_reaches_selftest,
    gate_runs,
    load_waivers,
    parse_probe,
    ps_facts,
    runs_selftest,
)

#: A workflow whose step NAME quotes the command while its `run:` does something else. Not
#: hypothetical: it is the exact shape that made the sibling's first cut report OK with the real
#: step deleted, and every step name in this repo's workflow is written that way.
_CI_NAME_ONLY = """jobs:
  scripts:
    steps:
      - name: stale-proc proves its ownership rule (stale-process-scan.ps1 -SelfTest)
        run: echo skipped
      - name: memory-dedup proves its rules (scripts/memory_dedup.py --selftest)
        run: echo skipped
      - name: a block scalar step
        run: |
          ./scripts/other.ps1 -SelfTest
          # ./scripts/disabled.ps1 -SelfTest   (commented out, flaky)
          echo done
"""


def _case_1(fails: list[str]) -> None:
    runs = "\n".join(ci_runs(_CI_NAME_ONLY))
    # THE REGRESSION GUARD. If this ever passes, the linter is matching prose again and every
    # verdict it prints is worthless.
    if "stale-process-scan.ps1 -SelfTest" in runs:
        fails.append("a step NAME quoting the command was read as CI running it")
    if "memory_dedup.py --selftest" in runs:
        fails.append("a step NAME quoting a python command was read as CI running it")
    if "other.ps1 -SelfTest" not in runs:
        fails.append("a block-scalar `run: |` body was not read as executed")
    if "echo done" not in runs:
        fails.append("a block scalar stopped at its first line")
    # THE SAME DEFECT ONE LAYER DOWN. A block-scalar body is shell, and commenting a line out is
    # how anyone actually disables a step -- likelier than deleting it, and it was silent.
    if "disabled.ps1" in runs:
        fails.append("a `#` comment inside `run: |` was read as a command")


def _case_2(fails: list[str]) -> None:
    # CASE FOLLOWS THE LANGUAGE, both directions.
    if not runs_selftest("pwsh ./scripts/a.ps1 -selftest", "a.ps1"):
        fails.append("PowerShell -selftest must match case-insensitively")
    if runs_selftest("python scripts/a.py --SelfTest", "a.py"):
        fails.append("python --SelfTest must NOT count: the argv compare is case-sensitive")
    if not runs_selftest("python3 hooks/a.py --selftest", "a.py"):
        fails.append("a real python selftest step was not recognised")


def _case_3(fails: list[str]) -> None:
    # A LONGER NAME MUST NOT SATISFY A SHORTER ONE'S CHECK, and the repo has the pair that
    # would prove it wrong the expensive way: memory_index.py / memory_index_gen.py.
    if runs_selftest("python scripts/memory_index_gen.py --selftest", "index_gen.py"):
        fails.append("a name matched mid-token — `x_gen.py` satisfied `gen.py`")

    with tempfile.TemporaryDirectory() as d:
        t = pathlib.Path(d)

        def w(name: str, body: str) -> pathlib.Path:
            p = t / name
            p.write_text(body, encoding="utf-8")
            return p

        # THE .ps1 CASES, in ONE PowerShell round trip. Each fixture carries the DECLARATION'S OWN
        # TEXT in a place that is or is not a declaration. The old "prose" case (a comment saying
        # `fleet-collect.ps1 -SelfTest`) could never fail: it does not contain `[switch]$SelfTest`,
        # so it passed the raw-text regex that shipped the defect. These do contain it.
        #
        # The last two are the shapes that KILLED the hand-written lexer in review, and they are
        # why this half now asks PowerShell: `$Mode = 'fast'# c` IS a comment (context-sensitive --
        # `Write-Output 1#c` is not), and the lexer read the apostrophe in "caller's" as a string
        # opener and blanked the declaration, the closing paren and the branch. Silent exit 0.
        # `reaches` is None where the script declares nothing: the question is only asked of a
        # script that DECLARES and is wired (see main()), and a function's or scriptblock's own
        # param() does put a $SelfTest reference outside the script block. Asserting a value there
        # would pin behaviour nothing reads.
        ps_cases = {
            # name: (body, declares, reaches or None)
            "real.ps1": ("param([switch]$Quiet, [switch]$SelfTest)\nif ($SelfTest) { exit 0 }\n", True, True),
            "prose.ps1": ("# see scripts/fleet-collect.ps1 -SelfTest for the pattern\n", False, None),
            "c155.ps1": ("# its top level in the CALLER'S scope, so a `param([switch]$SelfTest)` here would reset the\n"
                         "function Invoke-Native { }\n", False, None),
            "block.ps1": ("<#\n.EXAMPLE\n  param([switch]$SelfTest)\n#>\nWrite-Output 1\n", False, None),
            "sq.ps1": ("$probe = 'param([switch]$SelfTest)'\n", False, None),
            "dq.ps1": ('$probe = "param([switch]$SelfTest)"\n', False, None),
            "here.ps1": ("$fixture = @'\nit's a fixture, not a declaration\nparam([switch]$SelfTest)\n'@\n",
                         False, None),
            "func.ps1": ("function Test-It {\n    param([switch]$SelfTest)\n}\n", False, None),
            "sb.ps1": ("$b = { param([switch]$SelfTest) }\n", False, None),
            "late.ps1": ("Write-Output 1\nparam([switch]$SelfTest)\n", False, None),
            "lower.ps1": ("param([switch]$selftest)\nif ($selftest) { exit 0 }\n", True, True),
            "hard.ps1": ('<#\n.SYNOPSIS\n  does a thing (not a param block)\n#>\n'
                         '[CmdletBinding()]\n'
                         'param(\n'
                         '    [string]$Tag = "issue #12",\n'
                         '    [string]$Stamp = "$(Get-Date -Format "yyyy")",\n'
                         "    [string]$Quote = 'it''s',\n"
                         "    [string]$Dq = \"$('\"')\",\n"
                         '    # the flag CI passes\n'
                         '    [switch]$SelfTest\n'
                         ')\n'
                         'if ($SelfTest) { exit 0 }\n', True, True),
            # EVERY reaches=False FIXTURE CARRIES ANOTHER VARIABLE. Without one, dropping the
            # NAME filter from the probe (`UnqualifiedPath -eq 'SelfTest'`) passes the whole
            # selftest: with no other variable in the file there is nothing for the loosened
            # rule to match. Review round 2 killed that mutant this way.
            "dead.ps1": ("param([switch]$SelfTest)\n$ErrorActionPreference = 'Stop'\n"
                         "# if ($SelfTest) { exit 0 }\nWrite-Output $ErrorActionPreference\n", True, False),
            "instring.ps1": ('param([switch]$SelfTest)\n$Root = \'x\'\n'
                             'Get-ChildItem $Root\nWrite-Output "flag=$SelfTest"\n', True, False),
            # A param block that declares something else: without it, dropping the name filter
            # from the DECLARED half also passes the selftest (while the live run gains 19).
            "otherparam.ps1": ("param([switch]$Quiet)\nif ($Quiet) { exit 0 }\n", False, None),
            # A nested function's own switch is a DIFFERENT variable; the script's -SelfTest
            # never reaches it, so this declares but does not branch.
            "nestedfunc.ps1": ("param([switch]$SelfTest)\n$Tag = 'x'\n"
                               "function Inner { param([switch]$SelfTest) if ($SelfTest) { exit 0 } }\n"
                               "Inner\nWrite-Output $Tag\n", True, False),
            # ...but a $( ) subexpression inside a string IS code and can branch.
            "subexpr.ps1": ('param([switch]$SelfTest)\n$Tag = \'x\'\n'
                            'Write-Output "$(if ($SelfTest) { exit 0 })$Tag"\n', True, True),
            # A [string] $SelfTest is not the switch CI passes: bare `-SelfTest` would not bind.
            "typed.ps1": ("param([string]$SelfTest = 'no')\nif ($SelfTest) { exit 0 }\n", False, None),
            # A scriptblock with its own param() shadows it, exactly as a function does.
            "sbshadow.ps1": ("param([switch]$SelfTest)\n$Tag = 'x'\n"
                             "$b = { param([switch]$SelfTest) if ($SelfTest) { exit 0 } }\n"
                             "& $b\nWrite-Output $Tag\n", True, False),
            # $env:SelfTest is the environment, not the switch -- a drive qualifier is a
            # different variable, so it must not read as the branch.
            "envvar.ps1": ("param([switch]$SelfTest)\n$Tag = 'x'\n"
                           "if ($env:SelfTest) { exit 0 }\nWrite-Output $Tag\n", True, False),
            # A script-scoped reference IS the same switch, so the qualifier is stripped.
            "scoped.ps1": ("param([switch]$SelfTest)\n$Tag = 'x'\n"
                           "if ($script:SelfTest) { exit 0 }\nWrite-Output $Tag\n", True, True),
            "quotecomment.ps1": ("<# .SYNOPSIS a real audit #>\nparam(\n"
                                 "    [string]$Mode = 'fast'# the caller's choice\n"
                                 "    ,[switch]$SelfTest\n)\nif ($SelfTest) { exit 0 }\n", True, True),
            "trailing.ps1": ("param([switch]$SelfTest)\n$x = 1#  don't do this\nif ($SelfTest) { exit 0 }\n",
                             True, True),
        }
        for name, (body, _d, _r) in ps_cases.items():
            w(name, body)
        try:
            ps = ps_facts([t / name for name in ps_cases])
        except PowerShellUnavailable as e:
            # A selftest that cannot run its own cases has not passed them.
            # It RAISES: a case function's return value is discarded, and a `return 2` here once
            # skipped every PowerShell case and printed OK (review of ci-kit#289, finding 1).
            raise PowerShellUnavailable(f"SELFTEST CANNOT RUN -- {e}") from e
        # THE DEGRADED PATHS, as cases rather than a command someone typed once. Each of these
        # rules survived mutation in review round 2 -- deleting the parse-error branch made an
        # unreadable file answer `declared=True`, and deleting the missing-answer check turned
        # silence from PowerShell into "no script declares a selftest".
        bad = t / "unparseable.ps1"
        bad.write_text("param([switch]$SelfTest\n", encoding="utf-8")   # `(` never closed
        try:
            ps_facts([bad])
            fails.append("a .ps1 that does NOT PARSE returned a verdict instead of could-not-look")
        except PowerShellUnavailable as e:
            if "does not parse" not in str(e):
                fails.append(f"an unparseable .ps1 raised the wrong reason: {e}")
        probe_cases = {
            "silence": "",
            "a truncated line": f"{t / 'real.ps1'}|1\n",
            "an answer for a path nobody asked about": f"{t / 'other.ps1'}|1|1\n",
            "an answer for only SOME of them": f"{t / 'real.ps1'}|1|1\n",
        }
        for label, stdout in probe_cases.items():
            try:
                parse_probe([t / "real.ps1", t / "dead.ps1"], stdout)
                fails.append(f"{label} from the probe was read as a verdict, not could-not-look")
            except PowerShellUnavailable:
                pass
        good = f"{t / 'real.ps1'}|1|1\n{t / 'dead.ps1'}|1|0\n"
        if parse_probe([t / "real.ps1", t / "dead.ps1"], good) != {
                str(t / "real.ps1"): {"declared": True, "reaches": True},
                str(t / "dead.ps1"): {"declared": True, "reaches": False}}:
            fails.append("a complete, well-formed probe answer was not parsed")

        for name, (body, want_decl, want_reach) in ps_cases.items():
            p = t / name
            if declared(p, body, ps) != want_decl:
                fails.append(f"{name}: declared() said {not want_decl}, PowerShell says {want_decl}")
            if want_reach is not None and flag_reaches_selftest(p, body, ps) != want_reach:
                fails.append(f"{name}: flag_reaches_selftest() said {not want_reach}, expected {want_reach}")

        pyreal = w("pyreal.py", 'def selftest():\n    return []\n\n\n'
                                'def main(argv):\n    if "--selftest" in argv:\n        pass\n')
        if not declared(pyreal, pyreal.read_text(encoding="utf-8")):
            fails.append("a `def selftest(` was not read as declaring one")
        if not _PY_FLAG.search(pyreal.read_text(encoding="utf-8")):
            fails.append('`"--selftest" in argv` was not read as a branch')
        # THE PROSE CASE, python flavour: usage lines and comments name a sibling's flag all
        # over this repo. Neither a mention nor a helper named _selftest_x is a declaration.
        pyprose = w("pyprose.py", '"""usage:\n    other.py --selftest    offline\n"""\n'
                                  '# see scripts/memory_index.py --selftest\n'
                                  'def _selftest_rank():\n    return []\n')
        if declared(pyprose, pyprose.read_text(encoding="utf-8")):
            fails.append("a usage line / helper named _selftest_* was read as declaring one")
        # ARGPARSE is the other real spelling (tool-usage-audit.py, mcp_smoke.py).
        if not _PY_FLAG.search('ap.add_argument("--selftest", action="store_true")'):
            fails.append("an argparse --selftest flag was not read as a branch")
        # THE FLAGLESS MODULE: declares a selftest, offers no branch. memory_write_gate.py.
        noflag = w("noflag.py", "def selftest():\n    return []\n")
        if not declared(noflag, noflag.read_text(encoding="utf-8")):
            fails.append("a module-level `def selftest(` must be a declaration even with no CLI")
        if _PY_FLAG.search(noflag.read_text(encoding="utf-8")):
            fails.append("a module with no argv handling must not look like it has a branch")


def _case_4(fails: list[str]) -> None:
    # INDIRECT COVERAGE: all three import spellings the repo uses, and the span rule.
    dotted = ('import memory_write_gate\n\n\n'
              'def selftest():\n    return memory_write_gate.selftest()\n')
    if chained_modules(dotted) != {"memory_write_gate"}:
        fails.append("`import M` + `M.selftest()` inside selftest was not read as a chain")
    aliased = ('import memory_index_gen as gen\n\n\n'
               'def selftest():\n    f = []\n    f.extend(gen.selftest())\n    return f\n')
    if chained_modules(aliased) != {"memory_index_gen"}:
        fails.append("`import M as A` + `A.selftest()` was not read as a chain")
    renamed = ('from heredoc_rules import selftest as heredoc_selftest\n\n\n'
               'def selftest():\n    return [x for x in heredoc_selftest()]\n')
    if chained_modules(renamed) != {"heredoc_rules"}:
        fails.append("`from M import selftest as A` + `A()` was not read as a chain")


def _case_5(fails: list[str]) -> None:
    # THE SPAN RULE. A call from main() proves nothing when CI passes --selftest, and this is
    # the shape that would silently waive a real finding.
    from_main = ('import memory_write_gate\n\n\n'
                 'def selftest():\n    return []\n\n\n'
                 'def main(argv):\n    return memory_write_gate.selftest()\n')
    if chained_modules(from_main):
        fails.append("a sibling selftest called from main() was read as covering it")


def _case_6(fails: list[str]) -> None:
    # AND A MENTION IS NOT A CALL. Both spellings this repo actually writes: prose in a finding
    # string, and the LABEL these very chains carry — `f"memory_write_gate: {x}"` sits one line
    # from the real call, so a regex over raw source would prove coverage from the label alone.
    mention = ('import memory_write_gate\n\n\n'
               'def selftest():\n    return ["see memory_write_gate.selftest() for RULE 5"]\n')
    if chained_modules(mention):
        fails.append("a sibling selftest named inside a STRING was read as a call")
    labelled = ('import memory_write_gate\n\n\n'
                'def selftest():\n'
                '    return [f"memory_write_gate.selftest(): {x}" for x in range(3)]\n')
    if chained_modules(labelled):
        fails.append("a finding LABEL quoting the call was read as the call")
    # ...and the real labelled chain, which must still resolve.
    both = ('import memory_write_gate\n\n\n'
            'def selftest():\n'
            '    return [f"memory_write_gate: {x}" for x in memory_write_gate.selftest()]\n')
    if chained_modules(both) != {"memory_write_gate"}:
        fails.append("a labelled chain must still resolve after strings are blanked")


def _case_7(fails: list[str]) -> None:
    # COMMENTED OUT IS NOT CALLED. The likelier edit by far: nobody deletes a flaky line, they
    # `#` it. Reported as proven until 2026-09-19, and the string case above did not cover it.
    disabled = ('import memory_write_gate\n\n\n'
                'def selftest():\n    # return memory_write_gate.selftest()\n    return []\n')
    if chained_modules(disabled):
        fails.append("a COMMENTED-OUT chained call was read as a call")
    # ...and a `#` inside a string must not truncate the line that follows it on the same line.
    if not chained_modules('import g\n\n\ndef selftest():\n'
                           '    return ["# g.selftest()"] + list(g.selftest())\n'):
        fails.append("a `#` inside a string blanked the real call after it")


def _case_8(fails: list[str]) -> None:
    # A WAIVER MUST NOT PROPAGATE. A waived caller never runs on a runner, so its callees
    # are proven by nothing; folding it into the seed printed them as covered anyway.
    if close_forward(set(), {"waived.py": {"callee.py"}}) != set():
        fails.append("the closure ran from something CI does not run")
    if close_forward({"a.py"}, {"a.py": {"b.py"}, "b.py": {"c.py"}}) != {"a.py", "b.py", "c.py"}:
        fails.append("the closure stopped short of a two-hop chain")


def _case_9(fails: list[str]) -> None:
    # DOES THE FLAG REACH THE CASES? Both directions, both languages.
    with tempfile.TemporaryDirectory() as d:
        t = pathlib.Path(d)

        def f_reaches(name: str, body: str) -> bool:
            p = t / name
            p.write_text(body, encoding="utf-8")
            return flag_reaches_selftest(p, body)

        if not f_reaches("branch.py", 'def selftest():\n    return []\n\n\n'
                                      'if __name__ == "__main__":\n'
                                      '    main("--selftest" in sys.argv)\n'):
            fails.append("an argv branch must count as reaching the selftest")
        # heredoc_rules.py: no flag at all, and `--selftest` runs the cases regardless.
        if not f_reaches("uncond.py", 'def selftest():\n    return []\n\n\n'
                                      'if __name__ == "__main__":\n    fails = selftest()\n'):
            fails.append("a __main__ that runs selftest() unconditionally must count")
        # memory_write_gate.py: the flag arrives nowhere.
        if f_reaches("inert.py", "def selftest():\n    return []\n"):
            fails.append("a module with no argv handling must NOT count as reached")
        if f_reaches("commented.py", 'def selftest():\n    return []\n\n\n'
                                     'if __name__ == "__main__":\n    pass  # selftest()\n'):
            fails.append("a commented-out selftest() in __main__ was read as reaching it")
        # The two .ps1 cases that used to sit here are `real.ps1` and `dead.ps1` in `ps_cases`
        # above. They went through `f_reaches`, which passes no `facts`, so each spawned its own
        # PowerShell OUTSIDE the try that turns PowerShellUnavailable into exit 2 -- a selftest
        # that could not run would have exited 1, the findings code (review round 2).


_CI_TOOL_STEPS = """jobs:
  a:
    env:
      tool: ci-not-a-step
    steps:
      - name: line-cap selftest (ci-line-cap --selftest)
        uses: example/ci-kit@v1
        with:
          tool: ci-line-cap
          args: --selftest
      - uses: example/ci-kit@v1.2.3
        with:
          args: "--root scripts"
          tool: "ci-selftests-run"
      - uses: ./
        with:
          tool: ci-blind
          args: >-
            --selftest
            --strict
      - uses: example/ci-kit@v1
        with: {tool: ci-flow, args: --x}
      - uses: example/ci-kit@v1
        with:
          tool: ci-no-args
      - uses: other/install-action@v2
        with:
          tool: cargo-nextest
      - uses: other/lint-action@v1
        with:
          args: g.py --selftest
      # - uses: example/ci-kit@v1
      #   with:
      #     tool: ci-disabled
"""


def _case_tool_steps(fails: list[str]) -> None:
    # A KIT ACTION STEP EXECUTES `<tool> <args>`. Each case here is a false pass the text scan had:
    # args stolen from a sibling step, a block-scalar args read as `>-`, a `tool:` under `env:`, a
    # flow mapping missed, another action's `tool:`/`args:` read as ours, a commented-out step.
    got = ci_tool_steps(_CI_TOOL_STEPS)
    want = ["ci-line-cap --selftest", "ci-selftests-run --root scripts", "ci-blind --selftest --strict",
            "ci-flow --x", "ci-no-args"]
    if got != want:
        fails.append(f"tool steps read as {got}, want {want}")
    try:
        ci_tool_steps("jobs: [unclosed")
        fails.append("a workflow that is not YAML was read")
    except CannotLook:
        pass


def _case_gate_runs(fails: list[str]) -> None:
    # THE GATE MUST BE THE COMMAND, in main mode.
    names = ("ci-selftests-run", "ci_kit.selftests_run")
    for line in ("ci-selftests-run", "ci-selftests-run --waivers w.json", "python -m ci_kit.selftests_run",
                 "python3 -m ci_kit.selftests_run --root .", "uvx --from ci-kit ci-selftests-run",
                 "uv run --locked python -m ci_kit.selftests_run", "/opt/v/bin/ci-selftests-run"):
        if not gate_runs(line, names):
            fails.append(f"{line!r} was not read as running the gate")
    for line in ('echo "TODO wire ci-selftests-run later"', "ci-selftests-run --selftest",
                 "python -m ci_kit.selftests_run --selftest", "ci-selftests-runner", "# ci-selftests-run"):
        if gate_runs(line, names):
            fails.append(f"{line!r} was read as running the gate in main mode")


def _case_dash_run(fails: list[str]) -> None:
    # A STEP WITH NO `name:` STARTS AT `- run:`. Read only `run:` at a line's start, every such
    # step was invisible: its selftest "never ran" and its block body was skipped.
    runs = ci_runs("jobs:\n  a:\n    steps:\n      - run: python g.py --selftest\n"
                   "      - run: |\n          pwsh ./h.ps1 -SelfTest\n          # python off.py --selftest\n"
                   "      - name: x\n        run: echo after\n")
    if runs != ["python g.py --selftest", "pwsh ./h.ps1 -SelfTest", "echo after"]:
        fails.append(f"`- run:` steps read as {runs}")
    # A `\` CONTINUATION IS ONE COMMAND: split, `--selftest` on the second line hid from gate_runs.
    bs = chr(92)
    cont = ci_runs(f"jobs:\n  a:\n    steps:\n      - run: |\n          ci-selftests-run {bs}\n            --selftest\n")
    if cont != ["ci-selftests-run --selftest"]:
        fails.append(f"a backslash continuation read as {cont}")
    if gate_runs(cont[0] if cont else "", ("ci-selftests-run",)):
        fails.append("a continued `--selftest` run was read as the gate in main mode")


def _case_waivers(fails: list[str]) -> None:
    # A MALFORMED WAIVER FILE IS "COULD NOT LOOK", never an empty list: an empty list would turn
    # every waived script into a finding, or a typo'd file into a silent pass of nothing.
    with tempfile.TemporaryDirectory() as d:
        t = pathlib.Path(d)
        ok = t / "ok.json"
        ok.write_text('{"a.py": "needs a desktop session"}', encoding="utf-8")
        if load_waivers(ok) != {"a.py": "needs a desktop session"}:
            fails.append("a well-formed waiver file was not read")
        if load_waivers(None) != {}:
            fails.append("no waiver file must mean no waivers")
        for bad in ('["a.py"]', '{"a.py": ""}', '{"a.py": 3}', "not json"):
            f = t / "bad.json"
            f.write_text(bad, encoding="utf-8")
            try:
                load_waivers(f)
                fails.append(f"waiver file {bad!r} was accepted")
            except CannotLook:
                pass
        try:
            load_waivers(t / "missing.json")
            fails.append("a missing waiver file was read as empty")
        except CannotLook:
            pass


CASES = (
    _case_dash_run,
    _case_tool_steps,
    _case_gate_runs,
    _case_waivers,
    _case_1,
    _case_2,
    _case_3,
    _case_4,
    _case_5,
    _case_6,
    _case_7,
    _case_8,
    _case_9,
)


def selftest() -> list[str]:
    fails: list[str] = []
    for case in CASES:
        case(fails)
    return fails
