#!/usr/bin/env python3
"""Is a repo's tree SHAPED for the MERGE_QUEUE=mergify switch? Both halves, read from its files.

WHY. A repository pins its own half with a test only when it has a test runner; many repositories
do not, and the half that matters is the one the SWITCH depends on. So the rule lives once, here,
and runs where it can fire:

  - merge_queue `cutover` reads these files from the repo's DEFAULT BRANCH (and the base its
    .mergify.yml `extends:`, from that repo's default branch) and refuses on any finding (a switch
    flipped onto a half-shaped repo is two queues racing, or no queue at all);
  - a reconciler re-reads them every run for each repo already on Mergify, so a later PR that
    unwires the switch is a `mergify-unshaped` finding (a blind read: that repo unqueried);
  - the repository holding the shared base runs `shape --root .` on its own tree in CI -- its
    .mergify.yml IS every extending repo's queue rule -- and the selftest re-breaks each rule.

THE SHARED BASE. Every other repo's .mergify.yml is `extends: <base repo>`. Mergify
merges the base in (docs.mergify.com/configuration/sharing): `merge_queue` / `defaults` key by key,
the repo's value winning; `queue_rules` / `pull_request_rules` / `priority_rules` BY NAME, the repo's
rules first and a same-named repo rule replacing the base's WHOLESALE; `shared` and `scopes` not at
all; one level only. `resolve` does the same, so the rules below judge what Mergify will run.

THE RULES (each one is a way the switch has failed or would fail):
  1. .mergify.yml queues only while the switch says so: queue_conditions require
     `check-success = merge queue owner` AND `-check-pending = merge queue owner` (a rollback's
     pending stamp beats a green job on the same head), on the default branch, never a draft.
  2. the repo's required checks gate the queue by BRANCH PROTECTION INJECTION, and only by it:
     `branch_protection_injection_mode` is `queue` (Mergify's default: protection's and rulesets'
     required checks join queue_conditions AND merge_conditions), the reference set is not empty
     (an unprotected branch would queue on nothing), and no condition names a check outside
     GENERIC_CHECKS -- a check named in a shared base gates every repo on one repo's job, and a
     named copy of protection is a second list to drift (copies kept equal only by tests). The reference is
     pr-autoupdate.yml's `required-checks` locally (it must
     equal protection -- a required-checks audit watches that), or branch protection itself when
     read from GitHub. `required-checks: auto` (ci-kit v1.113.0) has no local list: the reference
     is protection itself (AUTO_REF), which only the GitHub read (merge_queue) can see.
  3. ci.yml's `merge queue owner` job runs ONLY under the switch, on pull_request, with no rights.
  4. ci-kit's queue stands down under it: pr-autoupdate's `update`, merge-train's `train`, and a
     `queue admit` job, wherever the file/job exists.
  5. a review-gate.yml skips the model review only on the Mergify app's own draft: author AND prefix.
  6. every queued PR is tested on a DRAFT: max_checks_retries >= 1 (with max_parallel_checks 1, retries
     0 and a batch max of 1 Mergify would test IN PLACE, pushing to the PR's branch) and a TWO-STEP CI
     (merge_conditions non-empty and not equal to queue_conditions; single-step also opens Mergify's
     merge-without-a-draft path for a PR behind main by merges that "touched none of its scopes").
  7. `extends:` names a bare repo (Mergify looks it up in the same owner), that repo's config was
     read, it does not `extends:` again, and (merge_queue, from GitHub) it is at least as visible
     as the repo extending it -- a PRIVATE base cannot serve a PUBLIC repo.

  python -m ci_kit.ghplane.mergify_shape shape --root . [--base PATH]   # a checkout (CI); PATH = the base
  python -m ci_kit.ghplane.mergify_shape --selftest
Exit 0 shaped, 1 findings, 2 could not read.
"""
from __future__ import annotations

import pathlib
import re
import sys

# PyYAML (the `ghplane` extra) is imported where it is used: merge_queue imports this module, and a
# reconciler imports merge_queue, so a top-level import would make a missing PyYAML an ImportError
# (exit 1 = "findings") in the hourly reconciler instead of a refused cutover.

OWNER = "merge queue owner"
SWITCH_OFF = "vars.MERGE_QUEUE != 'mergify'"
OWNER_IF = "github.event_name == 'pull_request' && vars.MERGE_QUEUE == 'mergify'"
DRAFT = "github.event.pull_request.user.login == 'mergify[bot]' && startsWith(github.head_ref, 'mergify/merge-queue/')"
FILES = (".mergify.yml", ".github/workflows/ci.yml", ".github/workflows/pr-autoupdate.yml",
         ".github/workflows/merge-train.yml", ".github/workflows/review-gate.yml")
#: the only checks a condition may NAME: the switch's own, and Renovate's stability hold (a commit
#: status Renovate posts on its own PRs, in no repo's protection). Everything else is injected.
GENERIC_CHECKS = frozenset({OWNER, "renovate/stability-days"})
#: Mergify's merge of an extended config (module doc): key-by-key sections, by-name rule sections.
MERGED_DICTS = ("defaults", "commands_restrictions", "merge_queue", "merge_protections_settings")
MERGED_RULES = ("pull_request_rules", "queue_rules", "priority_rules", "merge_protections")
_CHECK = re.compile(r"^\s*-?\s*(?:check|status)-[a-z-]+\s*(?:=|!=|~=)\s*(.+?)\s*$")


def _flat(x: object) -> str:
    s = " ".join(str(x or "").split())
    return s[3:-2].strip() if s.startswith("${{") and s.endswith("}}") else s


def named_checks(conds: object) -> list[str]:
    """Every check NAME a condition tree mentions (`check-success = X`, `-check-pending = X`,
    inside `and:` / `or:` / `not:` groups), in order."""
    if isinstance(conds, str):
        m = _CHECK.match(conds)
        return [m.group(1)] if m else []
    if isinstance(conds, dict):
        return [n for v in conds.values() for n in named_checks(v)]
    if isinstance(conds, list):
        return [n for c in conds for n in named_checks(c)]
    return []


def _gated(expr: object) -> bool:
    """Does SWITCH_OFF GATE the whole `if:`? It must be one of the `&&`-joined terms at the outer
    level, and no `||` may sit at that level (`off || A` and `(off && A) || B` run under the switch).
    Quoted text is blanked first, so a `(` or `||` inside a string literal cannot move the depth."""
    s = re.sub(r"'[^']*'", lambda m: "'" + "_" * (len(m.group(0)) - 2) + "'", _flat(expr))
    raw, depth, terms, start = _flat(expr), 0, [], 0
    for i, ch in enumerate(s):
        depth += (ch == "(") - (ch == ")")
        if depth == 0 and s.startswith("||", i):
            return False
        if depth == 0 and s.startswith("&&", i):
            terms.append(raw[start:i].strip())
            start = i + 2
    terms.append(raw[start:].strip())
    return SWITCH_OFF in terms


AUTO_REF = "<branch protection itself: required-checks auto, ci-kit reads it every run>"


def reference_checks(autoupdate_text: str | None) -> list[str]:
    """pr-autoupdate.yml's `required-checks` input (the queue's copy of protection), [] if none.
    `auto` = [AUTO_REF]: there is no copy, protection IS the reference (never the name 'auto')."""
    import yaml

    if not autoupdate_text:
        return []
    raw = ((yaml.safe_load(autoupdate_text) or {}).get("jobs", {}).get("update", {}).get("with") or {}).get("required-checks")
    if str(raw or "").strip().lower() == "auto":
        return [AUTO_REF]
    return [n.strip() for n in str(raw or "").replace(",", "\n").splitlines() if n.strip()]


def extends_of(mergify_text: str | None) -> str | None:
    """The repo a .mergify.yml `extends:`, None when it extends nothing (or does not parse)."""
    import yaml

    try:
        ext = (yaml.safe_load(mergify_text or "") or {}).get("extends")
    except (yaml.YAMLError, AttributeError):
        return None
    return str(ext) if ext else None


VISIBILITY = {"public": 0, "internal": 1, "private": 2}


def visibility_finding(repo: str, base: str, ext: str) -> str | None:
    """Rule 7, the half only GitHub can answer: Mergify loads a base only if it is AT LEAST as
    visible as the repo extending it (a private repo may extend a public one, never the reverse)."""
    if repo not in VISIBILITY or base not in VISIBILITY:
        return f"rule 7: visibility unreadable (repo `{repo}`, base `{ext}` `{base}`): cannot tell Mergify will load the base"
    if VISIBILITY[base] > VISIBILITY[repo]:
        return f"rule 7: a {repo} repo cannot extend {base} `{ext}` -- Mergify refuses a base less visible than the repo"
    return None


def resolve(local: dict, base: dict) -> dict:
    """Pure. `local` with `base` merged in the way Mergify merges an `extends:` (module doc)."""
    out = {k: v for k, v in local.items() if k != "extends"}
    for key in MERGED_DICTS:
        if key in base or key in local:
            out[key] = {**(base.get(key) or {}), **(local.get(key) or {})}
    for key in MERGED_RULES:
        mine = list(local.get(key) or [])
        names = {r.get("name") for r in mine if isinstance(r, dict)}
        theirs = [r for r in base.get(key) or [] if not (isinstance(r, dict) and r.get("name") in names)]
        if mine or theirs:
            out[key] = mine + theirs
    return out


def findings(files: dict[str, str | None], required: list[str], branch: str = "main",
             base: str | None = None) -> list[str]:
    """Pure. Every way `files` (path -> text, None = absent) breaks THE RULES (module doc). `base`
    = the text of the .mergify.yml that `files`' .mergify.yml `extends:` (None = not read)."""
    import yaml

    out: list[str] = []
    if not required:
        return ["no reference required checks (protection unread, or pr-autoupdate.yml lists none): cannot judge rule 2"]
    try:
        loaded = {p: (yaml.safe_load(t) or {}) if t else None for p, t in files.items()}
        based = (yaml.safe_load(base) or {}) if base else None
    except yaml.YAMLError as exc:
        return [f"unparseable YAML: {str(exc)[:160]}"]
    mfy = loaded.get(".mergify.yml")
    if not mfy:
        return ["no .mergify.yml"]
    ext = mfy.get("extends")
    if ext:
        if not isinstance(ext, str) or "/" in ext:
            return [f"rule 7: `extends: {ext}` must be a bare repo name (Mergify looks it up in the same owner)"]
        if based is None:
            return [f"rule 7: `extends: {ext}` -- its .mergify.yml was not read, so the queue rule cannot be judged"]
        if based.get("extends"):
            out.append(f"rule 7: the base `{ext}` itself `extends: {based['extends']}` -- Mergify allows one level only")
        mfy = resolve(mfy, based)
    rules = mfy.get("queue_rules") or []
    if len(rules) != 1:
        out.append(f"rule 1: expected one queue rule, found {len(rules)}")
    rule = rules[0] if rules else {}
    qc, mc = rule.get("queue_conditions") or [], rule.get("merge_conditions") or []
    for need in (f"check-success = {OWNER}", f"-check-pending = {OWNER}", f"base = {branch}", "-draft"):
        if need not in qc:
            out.append(f"rule 1: queue_conditions miss `{need}`")
    mode = rule.get("branch_protection_injection_mode", ((mfy.get("defaults") or {}).get("queue_rule") or {}).get(
        "branch_protection_injection_mode", "queue"))
    if mode != "queue":
        out.append(f"rule 2: branch_protection_injection_mode is `{mode}` -- the required checks "
                   f"({', '.join(required)}) would not gate the queue")
    named = sorted({n for n in named_checks([qc, mc]) if n not in GENERIC_CHECKS})
    if named:
        out.append(f"rule 2: conditions name {', '.join(f'`{n}`' for n in named)} -- require it in branch "
                   f"protection instead (Mergify injects it; a shared base must not name one repo's checks)")
    if int(rule.get("max_checks_retries") or 0) < 1:
        out.append("rule 6: max_checks_retries must be >= 1 (0 lets Mergify test in place, pushing to PR branches)")
    if not mc or mc == qc:
        out.append("rule 6: merge_conditions must be non-empty and differ from queue_conditions (two-step CI)")
    jobs = (loaded.get(".github/workflows/ci.yml") or {}).get("jobs") or {}
    owner = [j for j in jobs.values() if isinstance(j, dict) and j.get("name") == OWNER]
    if len(owner) != 1:
        out.append(f"rule 3: ci.yml has {len(owner)} `{OWNER}` jobs, wants 1")
    elif _flat(owner[0].get("if")) != OWNER_IF or owner[0].get("permissions") != {}:
        out.append(f"rule 3: the owner job must be `if: {OWNER_IF}` with `permissions: {{}}`")
    for j in jobs.values():
        if isinstance(j, dict) and j.get("name") == "queue admit" and not _gated(j.get("if")):
            out.append(f"rule 4: ci.yml `queue admit` runs under the switch (no `{SWITCH_OFF}`)")
    for path, job in ((".github/workflows/pr-autoupdate.yml", "update"), (".github/workflows/merge-train.yml", "train")):
        wf = loaded.get(path)
        if wf is not None and not _gated(((wf.get("jobs") or {}).get(job) or {}).get("if")):
            out.append(f"rule 4: {path} job `{job}` runs under the switch (no `{SWITCH_OFF}`)")
    rg = loaded.get(".github/workflows/review-gate.yml")
    if rg is not None and _flat(((rg.get("jobs") or {}).get("review") or {}).get("if")) != f"!({DRAFT})":
        out.append("rule 5: review-gate.yml `review` must skip ONLY the Mergify app's own draft (author AND prefix)")
    return out


def read_root(root: pathlib.Path) -> dict[str, str | None]:
    return {p: (root / p).read_text(encoding="utf-8") if (root / p).exists() else None for p in FILES}


def selftest() -> list[str]:  # noqa: C901 -- one case table, read top to bottom
    import yaml

    fails: list[str] = []
    req = ["build", "gitleaks / scan"]
    qc = ["base = main", "-draft", f"check-success = {OWNER}", f"-check-pending = {OWNER}",
          "-check-pending = renovate/stability-days"]
    mfy = {"queue_rules": [{"name": "default", "max_checks_retries": 1, "queue_conditions": qc,
                            "merge_conditions": [f"check-success = {OWNER}"]}]}
    ci = {"jobs": {"owner": {"name": OWNER, "if": "${{ " + OWNER_IF + " }}", "permissions": {}}}}
    au = {"jobs": {"update": {"if": f"(a || b) && {SWITCH_OFF}", "with": {"required-checks": "build,gitleaks / scan"}}}}
    good = {".mergify.yml": yaml.safe_dump(mfy), ".github/workflows/ci.yml": yaml.safe_dump(ci),
            ".github/workflows/pr-autoupdate.yml": yaml.safe_dump(au),
            ".github/workflows/merge-train.yml": None, ".github/workflows/review-gate.yml": None}
    if findings(good, req):
        fails.append(f"a shaped tree has findings: {findings(good, req)}")
    if reference_checks(good[".github/workflows/pr-autoupdate.yml"]) != req:
        fails.append("pr-autoupdate's required-checks is the local reference set")
    if reference_checks(yaml.safe_dump({"jobs": {"update": {"with": {"required-checks": " Auto "}}}})) != [AUTO_REF]:
        fails.append("`required-checks: auto` must reference protection itself, never a check named auto")

    def broken(path: str, mutate) -> list[str]:
        doc = yaml.safe_load(good[path])
        mutate(doc)
        return findings({**good, path: yaml.safe_dump(doc)}, req)

    def rule(d: dict) -> dict:
        return d["queue_rules"][0]

    cases = {
        "owner success dropped": (".mergify.yml", lambda d: rule(d)["queue_conditions"].remove(f"check-success = {OWNER}")),
        "owner pending hold dropped": (".mergify.yml", lambda d: rule(d)["queue_conditions"].remove(f"-check-pending = {OWNER}")),
        "a check named in queue_conditions": (".mergify.yml", lambda d: rule(d)["queue_conditions"].append("check-success = build")),
        "a check named in merge_conditions": (".mergify.yml", lambda d: rule(d)["merge_conditions"].append("check-success = build")),
        "a check named inside an or-group": (".mergify.yml", lambda d: rule(d)["queue_conditions"].append(
            {"or": ["check-success = build", "check-skipped = build"]})),
        "a check named inside an anchored and-group": (".mergify.yml", lambda d: rule(d)["queue_conditions"].append(
            {"and": ["check-success = gitleaks / scan"]})),
        "injection off": (".mergify.yml", lambda d: rule(d).update({"branch_protection_injection_mode": "none"})),
        "injection merge-only": (".mergify.yml", lambda d: rule(d).update({"branch_protection_injection_mode": "merge"})),
        "injection off by defaults": (
            ".mergify.yml",
            lambda d: d.update({"defaults": {"queue_rule": {"branch_protection_injection_mode": "none"}}})),
        "retries 0 (in-place checks)": (".mergify.yml", lambda d: rule(d).update({"max_checks_retries": 0})),
        "merge_conditions empty (single-step)": (".mergify.yml", lambda d: rule(d).update({"merge_conditions": []})),
        "merge_conditions = queue_conditions (single-step)": (".mergify.yml", lambda d: rule(d).update({"merge_conditions": list(qc)})),
        "owner job runs without the switch": (
            ".github/workflows/ci.yml",
            lambda d: d["jobs"]["owner"].update({"if": "github.event_name == 'pull_request'"})),
        "owner job holds rights": (".github/workflows/ci.yml", lambda d: d["jobs"]["owner"].update({"permissions": {"contents": "write"}})),
        "updater does not stand down": (".github/workflows/pr-autoupdate.yml", lambda d: d["jobs"]["update"].update({"if": "a || b"})),
        "queue admit does not stand down": (
            ".github/workflows/ci.yml",
            lambda d: d["jobs"].update({"admit": {"name": "queue admit", "if": "true"}})),
        # precedence: the clause is THERE but does not gate (reviewer, 2026-12-01)
        "switch OR'd in": (
            ".github/workflows/pr-autoupdate.yml",
            lambda d: d["jobs"]["update"].update({"if": f"{SWITCH_OFF} || (a || b)"})),
        "outer parens dropped": (
            ".github/workflows/pr-autoupdate.yml",
            lambda d: d["jobs"]["update"].update({"if": f"{SWITCH_OFF} && a || b"})),
        "switch only inside a group": (
            ".github/workflows/pr-autoupdate.yml",
            lambda d: d["jobs"]["update"].update({"if": f"({SWITCH_OFF} && a) && b"})),
    }
    # ...and every gating form in use reads gated: an update clause mid-chain, train, admit; the plain one
    for expr in ("(a) && (b || c) && vars.MERGE_QUEUE != 'mergify' && (d || inputs.x == '')",
                 f"${{{{ !cancelled() && a == 'x' && {SWITCH_OFF} }}}}", f"{SWITCH_OFF} && (a || b == '(||)')"):
        if not _gated(expr):
            fails.append(f"a gating `if:` read as ungated: {expr}")
    for what, (path, mutate) in cases.items():
        if not broken(path, mutate):
            fails.append(f"{what}: not a finding")
    # rule 7 + resolve: a one-line stub judged through the base it extends, the way Mergify merges it
    stub = {**good, ".mergify.yml": "extends: shared-base\n"}
    if findings(stub, req, base=good[".mergify.yml"]):
        fails.append(f"a stub extending a shaped base has findings: {findings(stub, req, base=good['.mergify.yml'])}")
    for what, text, base in (
            ("stub with its base unread", "extends: shared-base\n", None),
            ("extends owner/repo", "extends: acme/shared-base\n", good[".mergify.yml"]),
            ("a base that extends again", "extends: shared-base\n", "extends: other\n" + good[".mergify.yml"]),
            # by NAME and WHOLESALE: a local `default` without the switch replaces the base's
            ("a local `default` rule overriding the base", "extends: shared-base\nqueue_rules:\n  - name: default\n"
             "    max_checks_retries: 1\n    queue_conditions: [base = main]\n    merge_conditions: [-draft]\n", good[".mergify.yml"]),
            ("a local defaults.queue_rule turning injection off", "extends: shared-base\ndefaults:\n  queue_rule:\n"
             "    branch_protection_injection_mode: none\n", good[".mergify.yml"])):
        if not findings({**good, ".mergify.yml": text}, req, base=base):
            fails.append(f"{what}: not a finding")
    merged = resolve({"extends": "b", "pull_request_rules": [{"name": "x", "v": 1}], "merge_queue": {"a": 1}},
                     {"pull_request_rules": [{"name": "x", "v": 2}, {"name": "y"}], "merge_queue": {"a": 2, "b": 3}})
    if merged != {"pull_request_rules": [{"name": "x", "v": 1}, {"name": "y"}], "merge_queue": {"a": 1, "b": 3}}:
        fails.append(f"resolve: local rules first, same name local wins, dict keys local wins -- got {merged}")
    if extends_of("extends: shared-base\n") != "shared-base" or extends_of(good[".mergify.yml"]) is not None:
        fails.append("extends_of reads the extended repo, None when there is none")
    for repo_vis, base_vis, finds in (("private", "private", False), ("private", "public", False),
                                      ("public", "private", True), ("internal", "private", True), ("private", "", True)):
        if bool(visibility_finding(repo_vis, base_vis, "shared-base")) != finds:
            fails.append(f"a {repo_vis} repo extending a {base_vis or 'unreadable'} base: finding={not finds}")
    for path, doc in ((".github/workflows/merge-train.yml", {"jobs": {"train": {"if": "github.event_name == 'schedule'"}}}),
                      (".github/workflows/review-gate.yml",
                       {"jobs": {"review": {"if": "${{ !(startsWith(github.head_ref, 'mergify/merge-queue/')) }}"}}})):
        if not findings({**good, path: yaml.safe_dump(doc)}, req):
            fails.append(f"{path} present and unshaped: not a finding")
    ok_rg = {"jobs": {"review": {"if": "${{ !(" + DRAFT + ") }}"}}}
    if findings({**good, ".github/workflows/review-gate.yml": yaml.safe_dump(ok_rg)}, req):
        fails.append("a review gate skipping on author AND prefix is shaped")
    if not findings(good, []) or not findings({**good, ".mergify.yml": None}, req):
        fails.append("no reference set / no .mergify.yml must be a finding, never clean")
    return fails


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        fails = selftest()
        for f in fails:
            print(f"FAIL {f}")
        print(f"mergify_shape selftest: {'FAIL' if fails else 'ok'} ({len(fails)} failure(s))")
        return 1 if fails else 0
    if argv[:1] != ["shape"] or "--root" not in argv:
        print(__doc__)
        return 2
    root = pathlib.Path(argv[argv.index("--root") + 1])
    try:
        files = read_root(root)
        base = pathlib.Path(argv[argv.index("--base") + 1]).read_text(encoding="utf-8") if "--base" in argv else None
    except OSError as exc:
        print(f"mergify_shape: could not read {root}: {exc}", file=sys.stderr)
        return 2
    got = findings(files, reference_checks(files[".github/workflows/pr-autoupdate.yml"]), base=base)
    for f in got:
        print(f"FINDING {f}")
    print(f"mergify_shape {root}: {'NOT shaped' if got else 'shaped'} ({len(got)} finding(s))")
    return 1 if got else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
