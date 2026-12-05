"""THE QUEUE'S COPY OF PROTECTION, compared on every pass (v1.82.0).

`required-checks` is a HAND COPY of branch protection's required contexts: each caller's comment
says "keep them in step", and nothing kept them in step. The queue ignores a context it does not
list, so a PR it updates is judged without that check (a red one does not hold it) and can land
with it red. On 2026-11-30 three consumers had drifted at once, all the same way: a gate was added
to protection by an admin op, which has no PR to edit the copy in. scraper-repo's copy lacked
three contexts, host-repo's and observer-repo's two each. mcp's daily required-checks-audit named them
a day later. This module names drift on the first pass that reads a stale copy.

THE READ. `GET repos/{repo}/branches/{branch}` carries `protection.required_status_checks.contexts`
and needs only `contents: read`. `.../protection` needs Administration, which no run token holds,
and that is why the copy exists at all. Required checks from a RULESET are not in that summary, so
`GET repos/{repo}/rules/branches/{branch}` (also a plain read) adds its `required_status_checks`
rules. `queue/position` (pr_hold.CONTEXT) is the hold's ORDER status, never a check, so both sides
drop it (pr_hold's doc: keep it out of required-checks).

THE VERDICT. In step: one summary line. Drift: `::error::` + a summary line naming what is missing
and what is extra, and the pass ends red (1). The update itself still runs, the same as a refused
train-tests. Unread (gh failed, no protection summary in the answer): a `::warning::` saying
UNCHECKED. Never clean, but never red either: the pass exists to update PRs, and the daily audit
exits 2 on anything it could not read. `required-checks: ''` (every check) has no copy to drift.

`required-checks: auto` (v1.113.0) HAS NO COPY AT ALL. On 2026-12-04 a rollout added one required
context to protection across eight repos and edited none of their callers: every queue went red on
drift and armed PRs sat BEHIND for a day. A copy that a protection change cannot reach will drift
again, so `auto` reads the list from the base branch's protection on every run, through the SAME
two reads the drift check makes (`resolve`). There is nothing to compare, so no drift line. An
unread protection is NOT the warning it is for a copy: with no list the queue cannot judge a PR at
all, so the run exits 2 (did not look), never a silent fall back to "every check". An explicit list
keeps working exactly as before.
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable

from ci_kit.pr_hold import CONTEXT as QUEUE_CONTEXT
from ci_kit.pr_hold import default_branch
from ci_kit.pr_queue import check_names

AUTO = "auto"

Gh = Callable[..., subprocess.CompletedProcess[str]]


def _json(read: Gh, path: str) -> object:
    try:
        return json.loads(read("api", path).stdout or "null")
    except (subprocess.CalledProcessError, ValueError):
        return None


def protected_contexts(repo: str, branch: str, read: Gh) -> frozenset[str] | None:
    """The branch's required contexts, classic protection plus ruleset rules; None when unread."""
    body = _json(read, f"repos/{repo}/branches/{branch}")
    if not isinstance(body, dict) or not isinstance(body.get("protection"), dict):
        return None
    checks = body["protection"].get("required_status_checks") or {}
    contexts = checks.get("contexts") if isinstance(checks, dict) else None
    if not isinstance(contexts, list):
        return None
    got = {str(c) for c in contexts}
    # one page of 100: the default 30 could leave a required-checks rule on page 2 (a false "extra")
    rules = _json(read, f"repos/{repo}/rules/branches/{branch}?per_page=100")
    if not isinstance(rules, list):
        return None  # a ruleset's required check could be missing from the summary: unread, not clean
    for rule in rules:
        if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
            params = rule.get("parameters")
            if not isinstance(params, dict) or not isinstance(params.get("required_status_checks"), list):
                return None  # a malformed rule is unread, never a crash past relock=/heal= outputs
            for c in params["required_status_checks"]:
                if isinstance(c, dict) and c.get("context"):
                    got.add(str(c["context"]))
    return frozenset(got)


def drift(required: tuple[str, ...], protected: frozenset[str]) -> tuple[list[str], list[str]]:
    """(missing from the copy, extra in the copy), `queue/position` dropped from both. Pure."""
    want, have = set(protected) - {QUEUE_CONTEXT}, set(required) - {QUEUE_CONTEXT}
    return sorted(want - have), sorted(have - want)


def is_auto(raw: str | None) -> bool:
    """`required-checks: auto` (any case, any surrounding space). Pure."""
    return str(raw or "").strip().lower() == AUTO


def resolve(raw: str | None, repo: str, read: Gh, branch: str | None = None) -> tuple[tuple[str, ...], str, bool]:
    """(check names, summary line, unread). An explicit list (or '') is parsed, nothing is read and
    the line is ''. `auto` reads `branch` (default: the repo's default branch) and returns its
    required contexts, sorted, `queue/position` dropped. unread=True: protection could not be read,
    the line names it, and the caller exits 2 -- never a silent fall back to '' (every check)."""
    if not is_auto(raw):
        return check_names(raw), "", False
    branch = branch or default_branch(repo, read)
    protected = protected_contexts(repo, branch, read) if branch else None
    if protected is None:
        why = (f"required-checks: auto could not read repos/{repo}/branches/{branch or '<default>'} "
               "(contents: read) or its rules, so the queue has no required checks to judge by")
        print(f"::error title=required-checks::{why}")
        return (), why, True
    names = tuple(sorted(protected - {QUEUE_CONTEXT}))
    if not names:
        print(f"::warning title=required-checks::required-checks: auto read {branch}'s protection and it "
              "requires no checks: the queue judges every check on the head, as with ''")
    return names, f"required-checks: auto, {len(names)} read from {branch}'s protection {list(names)}", False


def check(repo: str, required: tuple[str, ...], read: Gh) -> tuple[str, bool]:
    """(summary line, red). ('', False) when there is no copy: `required-checks: ''`."""
    if not required:
        return "", False
    branch = default_branch(repo, read)
    protected = protected_contexts(repo, branch, read) if branch else None
    if protected is None:
        print("::warning title=pr-autoupdate::required-checks vs branch protection UNCHECKED: "
              f"could not read repos/{repo}/branches/{branch or '<default>'} (contents: read) or its rules")
        return "required-checks vs protection: UNCHECKED (the branch's protection summary was not readable)", False
    missing, extra = drift(required, protected)
    if not missing and not extra:
        return f"required-checks: in step with {branch}'s protection ({len(set(required) - {QUEUE_CONTEXT})} checks)", False
    why = (f"required-checks DRIFTED from {branch}'s protection: missing {missing}, extra {extra}. "
           "The queue ignores a required check it does not list; set `required-checks` to exactly the "
           "required contexts (queue/position excepted)")
    print(f"::error title=pr-autoupdate::{why}")
    return why, True
