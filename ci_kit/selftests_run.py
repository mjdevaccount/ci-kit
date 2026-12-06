#!/usr/bin/env python3
"""ci-selftests-run -- a script that declares a selftest and is never RUN by CI is a guard nothing invokes.

WHY THIS EXISTS. A script grew a `--selftest` with new assertions, its reduction deliberately hoisted
into a function so the selftest could drive it -- and no CI step ran it. The commit message's central
claim was false, and a regression would have reached production as a wrong number instead of a red
build. The instance is one line of YAML; the CLASS is this gate: nothing stopped it happening, and
four more scripts were in the same state when the first copy of this gate was written.

WHAT IT READS. Every tracked `.py` and `.ps1` (`git ls-files`, never a walk), and what the workflows
EXECUTE: `run:` values (block scalars included, shell comments excluded) plus each ci-kit action step's
`tool:` + `args:`. A step's `name:` quotes its command for the reader and is never read as running it.

  declared  python: a module-level `def selftest(`, a declaration, never a mention in prose.
            PowerShell: the SCRIPT's own param block has a [switch] $SelfTest -- answered by
            PowerShell's own parser (pwsh or Windows PowerShell), never a hand lexer. No PowerShell
            on the host = exit 2 for the .ps1 half, never a guess.
  run       a CI line names the file (by basename) with its flag, case following the language
            (python's `"--selftest" in argv` is case-sensitive, PowerShell's switch binding is not).
  reached   the flag actually reaches the selftest: a step passing `--selftest` to a module that
            never branches on it runs the normal mode and passes forever. A selftest called from a
            CALLER's selftest covers the callee (closed forward from what CI runs directly).

THE WAIVER FILE IS THE DESIGN, not an escape hatch (`--waivers FILE`, JSON {"name.py": "reason"}).
Some selftests genuinely cannot run on a runner -- they need a host's secrets, a socket, a desktop.
Declaring it with a REASON turns an absence into a statement someone can disagree with. A waiver
for a file that is gone, or that CI now runs anyway, is itself a finding (the ack that never
expires), and a waiver never propagates coverage to what the waived script calls.

AND THE GATE CHECKS THAT CI RUNS THE GATE, in MAIN mode: some workflow line must run
`ci-selftests-run` / `ci_kit.selftests_run` (or a name given with `--gate-name`) WITHOUT
`--selftest`. A gate proven only by its own unit tests checks nothing about the workflow.

LIMIT, stated: with no --workflow every tracked workflow counts as coverage, including ones that
only run on `workflow_dispatch`, a schedule or a tag -- a selftest wired only there counts as run.
Pass --workflow for the workflow(s) that gate a merge when that difference matters. A step carrying
`if:` or `|| true` is credited as the step itself.

    ci-selftests-run [--root DIR] [--workflow PATH ...] [--waivers FILE] [--gate-name NAME ...]
    ci-selftests-run --selftest

Exit 0 clean . 1 findings . 2 could not look (no workflow, no PowerShell for the .ps1 half, git
ls-files failed, a waiver file that is not a {name: reason} object, or no script of a language).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

#: The names a workflow line may use to run THIS gate in main mode (plus any --gate-name).
GATE_NAMES = ("ci-selftests-run", "ci_kit.selftests_run")


class CannotLook(Exception):
    """An input this gate needs could not be read: exit 2, never a verdict."""


def load_waivers(path: pathlib.Path | None) -> dict[str, str]:
    """{script basename: why CI cannot run its selftest}. No file = no waivers. A file that is not
    a JSON object of non-empty strings is CannotLook: a malformed waiver list must not read as empty."""
    if path is None:
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CannotLook(f"waiver file {path} unreadable: {e}") from e
    if not isinstance(doc, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                            for k, v in doc.items()):
        raise CannotLook(f"waiver file {path} is not a {{\"name\": \"reason\"}} object with a reason per entry")
    return doc


#: A python module-level `def selftest(`. The DECLARATION, never a mention: the sibling repo's
#: first cut matched the word and reported prose, because several scripts DESCRIBE another
#: script's selftest in a comment or a usage line. A file that only talks about one has nothing
#: for CI to run, and reporting it is the noise that gets a linter switched off.
_PY_DEF = re.compile(r"^(?:async )?def selftest\s*\(", re.M)

#: The `--selftest` BRANCH — argv membership or an argparse flag. Distinct from _PY_DEF on
#: purpose: a module can define the function without offering the flag (three do), and a step
#: that passes the flag to such a module runs its normal mode and passes forever.
_PY_FLAG = re.compile(
    r"""add_argument\(\s*['"]--selftest['"]"""
    r"""|['"]--selftest['"]\s*(?:not\s+)?in\s+[\w.]*argv"""
)

#: PowerShell's half is answered by POWERSHELL, not by a second tokenizer written here.
#:
#: WHY, measured. This gate used to match `\[switch\]\s*\$SelfTest` against RAW .ps1 text, so a
#: COMMENT counted as a declaration -- found 2026-09-21, where a dot-sourced helper
#: (`scripts/_native.ps1` in the first consumer) was reported as "declares -SelfTest and no CI step runs it". That file
#: has no param block and must not have one: it is dot-sourced, so one would reset every caller's
#: switch of the same name. The comment was reworded before it was committed, so `git log -S`
#: finds that wording in NO commit before this one -- the fixture in `selftest()` is the only
#: record of that wording.
#:
#: THE FIRST FIX WAS A HAND-WRITTEN LEXER, and review killed it: PowerShell's `#` rule is
#: CONTEXT-SENSITIVE. `$x = 'fast'# c` is a comment, `Write-Output 1#c` is not, and the lexer
#: had it backwards -- it then read the apostrophe in "caller's" as a string opener and blanked
#: the REST OF THE FILE, declaration and all. Exit 0, nothing red: the silent direction, in the
#: gate whose whole job is to notice an unwired selftest. Mutation could not find it, because a
#: mutant can only break a rule that EXISTS, and the missing rule was a seventh one.
#:
#: So the parser answers instead. It is on every host this gate runs on -- a CI runner (pwsh 7,
#: preinstalled on GitHub's images) and a Windows workstation (Windows PowerShell 5.1) -- and when it is NOT, this file says
#: "could not look" (exit 2) rather than guessing. Two questions, both AST-native:
#:   declared  the SCRIPT's own ParamBlock has a [switch] parameter named SelfTest. A function's
#:             or a scriptblock's param() is not the script's: `script.ps1 -SelfTest` would not
#:             bind, so a CI step written for it could not even start.
#:   reaches   a $SelfTest variable reference OUTSIDE that param block and outside a string. A
#:             declared switch nothing branches on runs the normal path and passes forever.
_PS_PROBE = r"""
$ErrorActionPreference = 'Stop'
# $PsParser, not $P: PowerShell variable names are CASE-INSENSITIVE, so the loop's $p overwrote
# a $P holding the type, and the probe died with "[System.String] does not contain ParseFile".
# It exited 2 and said so, which is the contract -- but the name is the fix.
$PsParser = [System.Management.Automation.Language.Parser]
$L = 'System.Management.Automation.Language.'

# The NAME without its scope: $script:SelfTest and $SelfTest are the same switch. Derived, not
# read off the object -- Windows PowerShell 5.1's VariablePath has no UnqualifiedPath property
# (5.1 members: DriveName, IsDriveQualified, IsGlobal, IsLocal, IsPrivate, IsScript,
# IsUnscopedVariable, IsVariable, UserPath), so asking for it returns $null and EVERY file
# answers "no declaration" -- silence, from a typo. A drive qualifier is a different variable:
# $env:SelfTest is the environment, not the switch.
function Get-UnqualifiedName($vp) {
    if ($null -eq $vp -or $vp.IsDriveQualified) { return '' }
    return ($vp.UserPath -split ':')[-1]
}

# Does this inner scope declare its OWN SelfTest? Then a reference inside it is that variable,
# and the SCRIPT's switch never reaches it: `script.ps1 -SelfTest` would run the normal path.
# Only nested scopes are asked -- the root script block's param() is the declaration itself.
function Test-Shadows($pb) {
    if ($null -eq $pb) { return $false }
    return @($pb.Parameters | Where-Object {
        (Get-UnqualifiedName $_.Name.VariablePath) -eq 'SelfTest'
    }).Count -gt 0
}
foreach ($p in (Get-Content -LiteralPath $env:LINT_SELFTESTS_LIST -Encoding UTF8)) {
    if (-not $p) { continue }
    $errs = $null
    $ast = $PsParser::ParseFile($p, [ref]$null, [ref]$errs)
    # ParseFile hands back a PARTIAL ast on a parse error, so this branch is the only thing that
    # turns "PowerShell could not read this file" into exit 2 instead of a confident answer.
    if (@($errs).Count -gt 0) { "$p|ERR|$(@($errs)[0].Message -replace '\|', ' ')"; continue }
    $pb = $ast.ParamBlock
    $decl = $false
    if ($pb) {
        $decl = @($pb.Parameters | Where-Object {
            (Get-UnqualifiedName $_.Name.VariablePath) -eq 'SelfTest' -and $_.StaticType -eq [switch]
        }).Count -gt 0
    }
    # A reference that could BRANCH. Excluded:
    #   * anything inside ANY param block -- the script's own, and a nested function's, whose
    #     $SelfTest is a different variable the script's switch never reaches;
    #   * interpolation in an expandable string (`"flag=$SelfTest"` runs no cases) -- but NOT a
    #     $( ) subexpression inside one, which is real code and can branch.
    $refs = @($ast.FindAll({
        param($n)
        $n -is [System.Management.Automation.Language.VariableExpressionAst] -and
        (Get-UnqualifiedName $n.VariablePath) -eq 'SelfTest'
    }, $true) | Where-Object {
        $keep = $true
        $q = $_.Parent
        while ($q -and $keep) {
            $t = $q.GetType().FullName
            if ($t -eq ($L + 'ParamBlockAst')) { $keep = $false }
            elseif ($t -eq ($L + 'SubExpressionAst')) { break }
            elseif ($t -eq ($L + 'ExpandableStringExpressionAst')) { $keep = $false }
            elseif ($t -eq ($L + 'FunctionDefinitionAst') -and (Test-Shadows $q.Body.ParamBlock)) { $keep = $false }
            elseif ($t -eq ($L + 'ScriptBlockExpressionAst') -and (Test-Shadows $q.ScriptBlock.ParamBlock)) { $keep = $false }
            $q = $q.Parent
        }
        $keep
    })
    "$p|$(if ($decl) { 1 } else { 0 })|$(if ($refs.Count -gt 0) { 1 } else { 0 })"
}
"""


class PowerShellUnavailable(RuntimeError):
    """No PowerShell to ask, or it could not answer — 'did not look', never a verdict."""


def _ps_exe() -> str:
    for exe in ("powershell", "pwsh"):
        if shutil.which(exe):
            return exe
    raise PowerShellUnavailable(
        "no powershell/pwsh on PATH — the .ps1 half of this gate asks PowerShell's own parser")


def parse_probe(paths: list[pathlib.Path], stdout: str) -> dict[str, dict[str, bool]]:
    """The probe's lines -> {path: {declared, reaches}}, or PowerShellUnavailable.

    Separate from the subprocess so the DEGRADED cases are testable without breaking PowerShell:
    a parse error, silence, a truncated line, an answer for a path nobody asked about. Each one
    is "did not look" (2). Dropping a malformed line and moving on would turn every unanswered
    script into `declared=False` -- silence, in the gate whose subject is silence.
    """
    facts: dict[str, dict[str, bool]] = {}
    for line in stdout.splitlines():
        parts = line.rsplit("|", 2)
        if len(parts) != 3:
            # Belt and braces: keeping a malformed line instead would file it under a path
            # nobody asked about, which the missing-answer check below catches anyway. That is
            # why mutating this `continue` is the one mutant of this file that survives -- the
            # two paths are equivalent, and the check below is the load-bearing one.
            continue
        path, decl, reach = parts
        if decl == "ERR":
            raise PowerShellUnavailable(f"{path} does not parse ({reach}) — its selftest is UNKNOWN")
        facts[path] = {"declared": decl == "1", "reaches": reach == "1"}
    answered = [p for p in paths if str(p) in facts]
    missing = [str(p) for p in paths if str(p) not in facts]
    if missing:
        raise PowerShellUnavailable(f"PowerShell answered for {len(answered)} of {len(paths)} "
                                    f"script(s); no answer for {missing[0]}")
    return facts


def ps_facts(paths: list[pathlib.Path]) -> dict[str, dict[str, bool]]:
    """{path: {declared, reaches}} straight from the PowerShell AST. One process for all files."""
    if not paths:
        return {}
    # THE PATH LIST TRAVELS AS A UTF-8 FILE, NOT STDIN. `subprocess.run(text=True)` encodes stdin
    # with the LOCALE codepage (cp1252 here), so one non-ASCII character in a path -- an accented
    # user name, a renamed script -- killed the writer thread, left stdin open, blocked PowerShell
    # until the timeout, and raised TimeoutExpired, which is NOT an OSError: traceback, exit 1,
    # the findings code for a run that never looked.
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="ascii") as fh:
        fh.write(_PS_PROBE)
        probe = fh.name
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
        fh.write("\n".join(str(p) for p in paths))
        listing = fh.name
    try:
        r = subprocess.run(
            [_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", probe],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
            env={**os.environ, "LINT_SELFTESTS_LIST": listing})
    except (OSError, subprocess.SubprocessError) as e:     # TimeoutExpired is a SubprocessError
        raise PowerShellUnavailable(f"could not run PowerShell: {e}") from e
    finally:
        pathlib.Path(probe).unlink(missing_ok=True)
        pathlib.Path(listing).unlink(missing_ok=True)
    if r.returncode != 0:
        raise PowerShellUnavailable(
            f"PowerShell probe exited {r.returncode}: {(r.stderr or '').strip()[:200]}")
    return parse_probe(paths, r.stdout)


#: Quoted text and `#` comments, blanked before any call is looked for. The chain check reads
#: CODE. Both halves are load-bearing and both were found by mutation: this repo's selftests
#: label their chained findings with the module name (`f"memory_write_gate: {x}"`), so a regex
#: over raw source finds the LABEL; and COMMENTING OUT the call — the normal way anyone disables
#: a flaky line, and likelier than deleting it — left `memory_index_gen` reported as proven.
#: Strings first, then comments, so a `#` inside a string cannot truncate the line.
_PY_STR = re.compile(r'(?s)""".*?"""|\'\'\'.*?\'\'\'|"[^"\n]*"|\'[^\'\n]*\'')
_PY_COMMENT = re.compile(r"#[^\n]*")


def code_only(text: str) -> str:
    """Source with string literals and comments blanked — what a call-shaped regex may read."""
    return _PY_COMMENT.sub(" ", _PY_STR.sub(" ", text))


def declared(path: pathlib.Path, text: str, facts: dict[str, dict[str, bool]] | None = None) -> bool:
    """True when the script DECLARES a selftest — a `-SelfTest` parameter, or `def selftest(`.

    `facts` is the batched PowerShell answer; without it one process is spawned for this file.
    """
    if path.suffix.lower() == ".ps1":
        f = (facts or ps_facts([path])).get(str(path))
        if f is None:
            raise PowerShellUnavailable(f"no PowerShell answer for {path}")
        return f["declared"]
    return bool(_PY_DEF.search(text))


def runs_selftest(ci: str, name: str) -> bool:
    """True when a `run:` value invokes THIS script's selftest.

    CASE FOLLOWS THE LANGUAGE, and getting that backwards would manufacture false green.
    PowerShell does not care, so `-selftest` runs the same cases and the match is insensitive.
    Python's branch is `"--selftest" in argv`, a case-SENSITIVE string compare: a step written
    `--SelfTest` falls through to main mode. Matching that insensitively would report the
    selftest as run by a step that never reaches it.
    """
    if name.lower().endswith(".ps1"):
        return bool(re.search(rf"(?<![\w.-]){re.escape(name)}\s+-SelfTest\b", ci, re.I))
    return bool(re.search(rf"(?<![\w.-]){re.escape(name)}\s+--selftest\b", ci))


def flag_reaches_selftest(path: pathlib.Path, text: str,
                          facts: dict[str, dict[str, bool]] | None = None) -> bool:
    """True when passing the flag to this script ACTUALLY runs its selftest.

    The question is not "is there a branch" but "does the flag arrive somewhere that runs the
    cases", and those differ in both directions:

      `hooks/heredoc_rules.py` has NO `--selftest` branch and its selftest runs anyway, because
      `__main__` calls `selftest()` unconditionally and ignores argv. A rule that demanded the
      branch would have told the next reader to undo the one correct thing about that step —
      whose `name:` already says `--selftest` while its `run:` does not.

      `hooks/memory_write_gate.py` has `def selftest()` and no argv handling at all, so
      `--selftest` exits 0 having run nothing. That is the shape this predicate exists to catch.

    PowerShell has the identical defect: `[switch]$SelfTest` declared in `param()` and never
    branched on runs the normal path and passes forever. All seven branch on it today, so the
    rule costs nothing now — which is the only moment it can be added without an argument.
    """
    if path.suffix.lower() == ".ps1":
        f = (facts or ps_facts([path])).get(str(path))
        if f is None:
            raise PowerShellUnavailable(f"no PowerShell answer for {path}")
        return f["reaches"]
    if _PY_FLAG.search(_PY_COMMENT.sub(" ", text)):
        return True
    m = re.search(r"^if __name__", text, re.M)
    return bool(m and re.search(r"(?<![\w.])selftest\s*\(", code_only(text[m.end():])))


def close_forward(direct: set[str], edges: dict[str, set[str]]) -> set[str]:
    """Everything proven, starting from what CI RUNS and following "my selftest calls yours".

    SEEDED FROM `direct` ALONE. Folding waived in here — which an earlier cut did, and
    the docstring above it already said otherwise — would let a waiver propagate: a caller
    declared unrunnable on a runner never executes, so its callees are proven by nothing and
    would still be printed as covered "through a caller's selftest". Latent while waived
    is empty, and silently wrong on the first entry anyone adds.

    The loop repeats because a chain can be longer than one hop. Nothing is two deep today; a
    rule that only handles the depth it was written against is the next silent gap.
    """
    covered = set(direct)
    changed = True
    while changed:
        changed = False
        for caller, callees in edges.items():
            if caller in covered:
                for c in callees - covered:
                    covered.add(c)
                    changed = True
    return covered


def selftest_body(text: str) -> str:
    """The source of `selftest()` alone, up to the next top-level `def`/`if __name__`.

    THE SPAN IS THE POINT. A caller that runs a sibling's selftest from `main()` proves nothing
    when CI passes `--selftest`, so a call found anywhere in the file is not evidence. Only a
    call inside the function CI actually enters counts.
    """
    m = _PY_DEF.search(text)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^(?:async def |def |class |if __name__)", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def chained_modules(text: str) -> set[str]:
    """Module names whose `selftest()` this file calls FROM ITS OWN selftest.

    Both import spellings the repo actually uses, because each hides the call differently:
      `import memory_write_gate`            -> `memory_write_gate.selftest()`
      `import memory_index_gen as gen`      -> `gen.selftest()`
      `from heredoc_rules import selftest as heredoc_selftest` -> `heredoc_selftest()`
    The third is the one a dotted-call regex alone would miss, and it is the chain that proves
    RULE 3 of the PreToolUse guard.
    """
    body = code_only(selftest_body(text))
    if not body:
        return set()
    out: set[str] = set()
    for mod, alias in re.findall(r"^import\s+([\w.]+)(?:\s+as\s+(\w+))?", text, re.M):
        leaf = mod.split(".")[-1]
        if re.search(rf"(?<![\w.]){re.escape(alias or leaf)}\.selftest\s*\(", body):
            out.add(leaf)
    for mod, alias in re.findall(
            r"^from\s+([\w.]+)\s+import\s+selftest(?:\s+as\s+(\w+))?", text, re.M):
        if re.search(rf"(?<![\w.]){re.escape(alias or 'selftest')}\s*\(", body):
            out.add(mod.split(".")[-1])
    return out


def ci_runs(ci: str) -> list[str]:
    """Everything CI actually EXECUTES, and nothing it merely says.

    THE SIBLING'S FIRST CUT SEARCHED THE WHOLE FILE AND PASSED FOR THE WRONG REASON, proven by
    mutation: deleting the `run:` line left the step's own `name:`, which quotes the same command
    for the reader, and the linter went on reporting OK. A detector that matches prose ABOUT a
    command cannot tell a step from a comment about a step — the same defect it exists to find,
    one level up. Every `name:` in this repo's workflow quotes its command that way, so the trap
    is loaded here too.

    The haystack is built from `run:` values only, including block scalars (`run: |`).

    AND A SHELL COMMENT INSIDE `run: |` IS NOT A COMMAND EITHER — the same defect one layer
    down, found by mutation after the YAML layer was fixed. A block-scalar body is shell, and
    `.github/workflows/ci.yml` already puts five `#` lines inside one today, so the trap is
    loaded: a step disabled the quick way (`# python3 hooks/memory_neighbors.py --selftest`)
    read as CI running it. Commenting a line out is how anyone actually disables one of these
    steps, so this is the likelier hole of the two.

    Not handled, and stated rather than assumed: a step carrying `if:` still contributes its
    `run:` value, so a selftest step that is always skipped counts as coverage. No selftest step
    is conditional today; a skipped step IS live in this workflow (`Note coverage gap`), so the
    shape is one edit away rather than hypothetical.
    """
    out: list[str] = []
    lines = ci.splitlines()
    i = 0
    block = ("|", "|-", "|+", ">", ">-", ">+")
    while i < len(lines):
        # `- run:` (a step with no `name:` before it) is a run too: indent = the `run` key's column
        m = re.match(r"^(\s*(?:-\s+)?)run:\s*(.*)$", lines[i])
        if not m:
            i += 1
            continue
        indent, rest = len(m.group(1)), m.group(2).strip()
        i += 1
        if rest and rest not in block:
            out.append(rest)
            continue
        while i < len(lines):
            line = lines[i]
            if line.strip() and (len(line) - len(line.lstrip())) <= indent:
                break
            if not line.lstrip().startswith("#"):
                out.append(line.strip())
            i += 1
    # A SHELL LINE CONTINUATION IS ONE COMMAND: `ci-selftests-run \` + `--selftest` on the next line
    # was judged as two lines, and the first read as a main-mode run (review of #289, round 2).
    joined: list[str] = []
    for ln in out:
        if joined and joined[-1].endswith("\\"):
            joined[-1] = joined[-1][:-1].rstrip() + " " + ln
        else:
            joined.append(ln)
    return joined


#: A step runs THIS kit when its `uses:` is the kit action: `./` inside the kit's own repo, or
#: `<owner>/ci-kit@<ref>` (also `.../ci-kit/<path>@<ref>`) anywhere else. Another action's
#: `with: {tool: ...}` (an installer's tool name, a linter's args) executes nothing of ours.
_KIT_USES = re.compile(r"^(?:\./?|[\w.-]+/ci-kit(?:/[^@\s]*)?@\S+)$")


def ci_tool_steps(ci: str) -> list[str]:
    """A ci-kit action step EXECUTES `<tool> <args>` (`with: {tool: X, args: Y}`). Read from PARSED
    YAML, step by step: the text scan this replaced walked out of its own step and took a sibling
    step's `args:`, read a block-scalar `args: >-` as its first line, counted a `tool:` key under
    `env:`, and missed a flow mapping (review of ci-kit#289, findings 2-5). Needs PyYAML (the
    `workflow` extra); without it, or on a file that is not YAML, this is CannotLook."""
    try:
        import yaml  # noqa: PLC0415 -- the `workflow` extra; only this reader needs it
    except ImportError as e:
        raise CannotLook("PyYAML is not installed (ci-kit[workflow]) -- kit action steps cannot be read") from e
    try:
        doc = yaml.safe_load(ci)
    except yaml.YAMLError as e:
        raise CannotLook(f"a workflow is not YAML: {str(e).splitlines()[0]}") from e
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    out: list[str] = []
    for job in (jobs or {}).values() if isinstance(jobs, dict) else ():
        for step in (job.get("steps") or []) if isinstance(job, dict) else ():
            if not isinstance(step, dict) or not _KIT_USES.match(str(step.get("uses", "")).strip()):
                continue
            w = step.get("with")
            if isinstance(w, dict) and isinstance(w.get("tool"), str):
                args = " ".join(str(w.get("args") or "").split())
                out.append(f"{w['tool'].strip()} {args}".strip())
    return out


def tracked(root: pathlib.Path) -> list[pathlib.Path]:
    """INDEX FROM git ls-files, NEVER A WALK. A walk sees untracked local files CI will never
    have, so it reports findings nobody else can reproduce — and this repo keeps worktrees under
    `.claude/`, which a walk would descend into and double-count.

    The whole index, not `scripts/` — the first cut passed a `scripts` pathspec to git, and two
    of the three unwired python selftests live in `hooks/`. A scoped index is a second way to be
    blind while printing OK.
    """
    return [p for p in tracked_all(root) if p.suffix in (".ps1", ".py") and p.is_file()]


def gate_runs(line: str, gate_names: tuple[str, ...]) -> bool:
    """True when `line` runs a gate name AS THE COMMAND, in main mode: first word, or after
    `python[3] [-m]`, `uv run`, `uvx [--opts]`, optionally path-prefixed. A word inside an `echo`
    or a comment is not a run (review of ci-kit#289, finding 7)."""
    if re.search(r"(?<!\S)--selftest(?!\S)", line):
        return False
    lead = r"^(?:(?:uv\s+run|uvx)(?:\s+--?\S+(?:\s+(?!-)\S+)?)*?\s+)?(?:python3?(?:\.\d+)?\s+(?:-[A-Za-z]+\s+)*)?(?:\S*/)?"
    return any(re.match(lead + re.escape(g) + r"(?:\s|$)", line.strip()) for g in gate_names)


def check(root: pathlib.Path, workflows: list[pathlib.Path], waivers: dict[str, str],
          gate_names: tuple[str, ...] = GATE_NAMES) -> int:
    missing = [w for w in workflows if not w.is_file()]
    if not workflows or missing:
        print(f"ci-selftests-run: no workflow at {', '.join(map(str, missing)) or root / '.github/workflows'}"
              " -- cannot look", file=sys.stderr)
        return 2
    run_lines: list[str] = []
    for w in workflows:
        text = w.read_text(encoding="utf-8", errors="replace")
        run_lines += ci_runs(text) + ci_tool_steps(text)
    ci = "\n".join(run_lines)

    src = {p: p.read_text(encoding="utf-8", errors="replace") for p in tracked(root)}
    # ONE PowerShell process answers for every .ps1. A host without PowerShell, or a script it
    # cannot parse, is "did not look" (2) -- never a verdict over files nothing read.
    try:
        facts = ps_facts([p for p in src if p.suffix.lower() == ".ps1"])
    except PowerShellUnavailable as e:
        print(f"ci-selftests-run: {e} -- the .ps1 half was NOT checked", file=sys.stderr)
        return 2
    scripts = {p: t for p, t in src.items() if declared(p, t, facts)}
    findings: list[str] = []

    direct = {p.name for p in scripts if runs_selftest(ci, p.name)}

    # INDIRECT COVERAGE. Edges are "my selftest calls yours", so a callee is proven exactly when
    # its caller is. IDENTITY IS THE BASENAME, here and in `runs_selftest`: a job that checks out a
    # SECOND repo into the workspace would otherwise let `../other/x.py --selftest` credit this one.
    stem = {p.stem: p.name for p in scripts if p.suffix == ".py"}
    edges = {p.name: {stem[m] for m in chained_modules(t) if m in stem}
             for p, t in scripts.items() if p.suffix == ".py"}
    covered = close_forward(direct, edges) | set(waivers)
    indirect = covered - direct - set(waivers)

    for path, text in sorted(scripts.items()):
        rel = path.relative_to(root).as_posix()
        flag = "-SelfTest" if path.suffix.lower() == ".ps1" else "--selftest"
        if path.name not in covered:
            findings.append(f"  {rel} declares {flag} and no CI step runs it")
        # THE REMEDY, CHECKED. A step that passes the flag to a script that never branches on it
        # runs the normal mode and passes forever.
        elif path.name in direct and not flag_reaches_selftest(path, text, facts):
            findings.append(f"  {rel} is wired with {flag} but nothing branches on it -- "
                            f"that step runs its normal mode and can never fail")

    # A STALE WAIVER IS ALSO A FINDING: the ack that never expires.
    names = {p.name for p in src}
    for name, why in waivers.items():
        if name not in names:
            findings.append(f"  the waiver file names {name}, which is not a tracked script")
        elif runs_selftest(ci, name):
            findings.append(f"  the waiver file waives {name}, but CI runs its selftest -- drop the waiver ({why})")

    # AND THE GATE CHECKS THAT CI RUNS THE GATE, in MAIN mode: an adjacent `--selftest` step names
    # the gate too, and a gate satisfied by its own unit tests is the shape it exists to find.
    if not any(gate_runs(ln, gate_names) for ln in run_lines):
        findings.append(f"  no CI step runs this gate in MAIN mode ({' / '.join(gate_names)} without --selftest)"
                        " -- a --selftest-only step proves its regexes and checks nothing about the workflow")

    if not scripts:
        print("ci-selftests-run: NO script declares a selftest -- a blind run, not a clean one", file=sys.stderr)
        return 2
    # A BLIND RUN WEARS THE OTHER LANGUAGE'S FACE TOO: each language a repo HAS must turn up.
    for suffix, why in ((".ps1", "PowerShell"), (".py", "python")):
        has = any(p.suffix.lower() == suffix for p in src)
        if has and not any(p.suffix.lower() == suffix for p in scripts):
            print(f"ci-selftests-run: {why} files are tracked and NONE declares a selftest -- "
                  f"a blind run in that language rather than a clean one", file=sys.stderr)
            return 2

    if findings:
        print(f"ci-selftests-run: {len(findings)} finding(s) over {len(scripts)} script(s) with a selftest")
        print("\n".join(findings))
        return 1
    print(f"ci-selftests-run: OK -- {len(scripts)} script(s) declare a selftest, "
          f"{len(direct)} run directly, {len(indirect)} through a caller's selftest "
          f"({', '.join(sorted(indirect)) or 'none'}), {len(waivers)} waived")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ci-selftests-run", description=__doc__.splitlines()[1])
    ap.add_argument("--root", type=pathlib.Path, default=pathlib.Path.cwd(),
                    help="the checkout to read (default: cwd)")
    ap.add_argument("--workflow", type=pathlib.Path, action="append", default=None,
                    help="a workflow file, relative to --root (repeatable; default: every tracked .github/workflows/*.yml|yaml)")
    ap.add_argument("--waivers", type=pathlib.Path, default=None,
                    help='JSON {"script.py": "why CI cannot run its selftest"}, relative to --root')
    ap.add_argument("--gate-name", action="append", default=[],
                    help="another name a workflow line runs this gate by (a consumer wrapper)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        try:
            fails = selftest()
        except (PowerShellUnavailable, CannotLook) as e:
            print(f"ci-selftests-run: {e}", file=sys.stderr)
            return 2
        for f in fails:
            print(f"FAIL {f}")
        print(f"ci-selftests-run selftest: {'FAIL' if fails else 'OK'} ({len(fails)} failed)")
        return 1 if fails else 0
    root = a.root.resolve()
    try:
        if a.workflow:
            workflows = [root / w for w in a.workflow]
        else:
            workflows = sorted(p for p in tracked_all(root)
                               if p.parent == root / ".github" / "workflows" and p.suffix in (".yml", ".yaml"))
        waivers = load_waivers(root / a.waivers if a.waivers else None)
    except CannotLook as e:
        print(f"ci-selftests-run: {e}", file=sys.stderr)
        return 2
    try:
        return check(root, workflows, waivers, GATE_NAMES + tuple(a.gate_name))
    except CannotLook as e:
        print(f"ci-selftests-run: {e}", file=sys.stderr)
        return 2


def tracked_all(root: pathlib.Path) -> list[pathlib.Path]:
    out = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=off", "ls-files"],
                         capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        raise CannotLook(f"git ls-files failed in {root} -- cannot enumerate workflows")
    return [root / p for p in out.stdout.splitlines()]


def selftest() -> list[str]:
    """The cases live in selftests_run_selftest (one function per concern)."""
    from ci_kit.selftests_run_selftest import selftest as cases  # noqa: PLC0415 -- it imports this module
    return cases()


if __name__ == "__main__":
    sys.exit(main())
