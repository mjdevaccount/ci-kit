"""Secret wiring -- a workflow that needs a repository secret the repository does not hold.

WHY THIS EXISTS. A missing secret is an empty string at run time, so nothing says it is missing:
the first sign is a red run on whichever PR happens to need that job (a relock job pushing with a
token the repository never held sat red on a dependency-bump PR; two more repositories lacked the
same token). This is the census that found them -- every repository's default-branch workflows
read against `gh secret list` -- kept as a daily check.

THE RULE -- reject the bad shape only:
  needed      a `secrets.NAME` inside a `${{ }}` expression of a job in a workflow GitHub can
              trigger on its own (a file whose ONLY trigger is workflow_call reads its CALLER's
              names, so it needs nothing). GITHUB_TOKEN is always present. Outside an expression
              it is text (a step running `scripts/secrets.py`).
  callee      a value mapped into a reusable workflow is needed when the CALLEE's contract says
              unset is red: `required: true`, OR an `::error::` line in the callee naming that
              secret ("UNCONFIGURED IS RED, by name"). `required: false` alone does NOT make it
              optional: a relock workflow declares its push token `required: false` (a lock that
              already matches needs no push) and exits 1 naming it when a relock is needed. What
              stays optional is a declared secret no error names (ci-kit's `ntfy-url`, which many
              callers map from a secret they do not hold, on purpose). Read from the callee, never
              a list of names here.
  presence    a name read ONLY inside a presence test (`secrets.X != ''`) is not needed -- the
              "is it set" idiom.
  inherit     `secrets: inherit` passes the caller's secrets under their own names: the callee's
              needed declared names (as above) plus every name it reads without declaring.
  present     repository secrets, plus the secrets of the environment the job names. An
              environment secret reaches only a job that names it.
  callee      resolved from the callee repository's DEFAULT branch when its owner is one of the
              audited owners (`owners`, default: the owners of the audited slugs): the declaration
              at HEAD, not at the caller's `@v1` tag -- they move together (a fix ships by moving
              v1). A callee outside those owners is read as requiring every mapped value.

Rows are audit rows (workflow "secret-wiring"), one per repository that needs any secret:
  secret-missing: NAME (file/job, ...)   needed and absent -- the next run that reaches it is red.
  unqueried       the workflow tree, a workflow's YAML, the secret list or an environment's secret
                  list could not be read: UNCHECKED, never clean.
Names only: `gh secret list` returns names and dates, never values.

KNOWN GAP: a callee secret declared `required: false` that the callee reads as a value with NO
`::error::` naming it (e.g. straight into actions/checkout's `token:`) reads as optional. A
callee's own nested `uses:` is not followed.

Libraries checked: actionlint knows only secrets named in its own config, not what a repository
holds; zizmor audits secret USE (inherit, excessive scope), not presence. Neither reads the
repository. PyYAML parses the workflows (the `ghplane` extra).
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable

WORKFLOW = "secret-wiring"
ALWAYS = frozenset({"GITHUB_TOKEN"})
_REF = re.compile(r"secrets\.([A-Za-z_][A-Za-z0-9_-]*)")  # a callee's names may hold '-'
_EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.S)
_USES = re.compile(r"^([\w.-]+)/([\w.-]+)/\.github/workflows/([\w.-]+\.ya?ml)@\S+$")
TREE_QUERY = ('query($o:String!,$n:String!){repository(owner:$o,name:$n){object(expression:'
         '"HEAD:.github/workflows"){... on Tree{entries{name object{... on Blob{text}}}}}}}')

Run = Callable[..., "tuple[int, str]"]


class Blind(Exception):
    """Something this check must read could not be read: the row is unqueried, never clean."""


def triggers(doc: dict) -> dict:
    # YAML 1.1 reads a bare `on:` key as boolean True.
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return {str(x): None for x in on}
    return on if isinstance(on, dict) else {}


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def declared(doc: dict) -> dict[str, bool]:
    """A reusable workflow's declared secrets -> needed: `required: true`, or an `::error::` line
    in the workflow names it (unset is red by its author's own word)."""
    wc = triggers(doc).get("workflow_call")
    sec = wc.get("secrets") if isinstance(wc, dict) else None
    if not isinstance(sec, dict):
        return {}
    errors = [ln for s in _strings(doc.get("jobs")) for ln in s.splitlines() if "::error::" in ln]
    # Names are UPPER-cased throughout: GitHub secret names are case-insensitive.
    return {str(k).upper(): bool(isinstance(v, dict) and v.get("required") is True)
            or any(re.search(rf"(?<![\w-]){re.escape(str(k))}(?![\w-])", ln, re.I) for ln in errors)
            for k, v in sec.items()}


def _refs(node) -> list[str]:
    """Names (UPPER) read for their VALUE inside `${{ }}`: a presence test (`secrets.X != ''`,
    either side) only asks whether X is set. An indexed `secrets[...]` names its secret at run
    time, so nothing can say what it needs: Blind, never 'needs nothing'."""
    text = "\n".join(e for s in _strings(node) for e in _EXPR.findall(s))
    if re.search(r"secrets\s*\[", text):
        raise Blind(f"an indexed secrets[...] read: {text.strip()[:80]}")
    valued = set()
    for n in {x.upper() for x in _REF.findall(text)}:
        name = re.escape(n)
        uses = len(re.findall(rf"secrets\.{name}(?![\w-])", text, re.I))
        tests = len(re.findall(rf"secrets\.{name}\s*[!=]=\s*''|''\s*[!=]=\s*secrets\.{name}(?![\w-])", text, re.I))
        if uses > tests:
            valued.add(n)
    return sorted(valued - ALWAYS)


def needs(slug: str, docs: dict[str, dict], callee: Callable[[str, str, str], dict | None]) -> list[tuple[str, str, str | None]]:
    """(secret, 'file/job', environment) for every secret a self-triggering workflow needs."""
    out: list[tuple[str, str, str | None]] = []
    owner, name = slug.split("/")
    for fname, doc in sorted(docs.items()):
        trig = triggers(doc)
        if set(trig) <= {"workflow_call"}:
            continue  # reads its caller's names; the caller is checked instead
        own = set(declared(doc))  # a mixed-trigger file's own declared names are not repo secrets
        top = [n for n in _refs({k: doc.get(k) for k in ("env", "defaults")}) if n not in own]
        out += [(n, f"{fname}", None) for n in top]
        for jid, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            where = f"{fname}/{jid}"
            uses = job.get("uses")
            if isinstance(uses, str):
                if uses.startswith("./"):
                    target = callee(owner, name, uses.rsplit("/", 1)[-1])
                else:
                    m = _USES.match(uses)
                    target = callee(m.group(1), m.group(2), m.group(3)) if m else None
                decl = declared(target) if target is not None else None
                sec = job.get("secrets")
                if sec == "inherit":
                    if decl is None:
                        raise Blind(f"{where}: `secrets: inherit` into {uses}, whose declaration is unreadable")
                    undeclared = [n for n in _refs(target.get("jobs")) if n not in decl]
                    out += [(k, where, None) for k, req in decl.items() if req and k not in ALWAYS]
                    out += [(n, where, None) for n in undeclared]
                elif isinstance(sec, dict):
                    for key, val in sec.items():
                        if decl is not None and not decl.get(str(key).upper(), False):
                            continue  # declared, and nothing in the callee says unset is red
                        out += [(n, where, None) for n in _refs(val) if n not in own]
                continue
            env = job.get("environment")
            env = env.get("name") if isinstance(env, dict) else env
            out += [(n, where, str(env) if env else None) for n in _refs(job) if n not in own]
    return out


def evaluate(slug: str, needed: list[tuple[str, str, str | None]] | None,
             repo_secrets: set[str] | None, env_secrets: dict[str, set[str]] | None,
             error: str | None = None) -> dict:
    """One repo -> one ci-schedule-audit row. Pure: every fetch happens in `gather`."""
    row: dict = {"repo": slug, "workflow": WORKFLOW, "state": "active", "kinds": [],
                 "streak": None, "streak_is_floor": False, "last_run_at": None,
                 "last_success_at": None, "last_conclusion": None, "overdue_h": None,
                 "evidence": {}}
    if needed is None or repo_secrets is None or env_secrets is None:
        row["kinds"].append("unqueried")
        row["evidence"] = {"error": error or "a workflow or secret list could not be read"}
        return row
    missing: dict[str, list[str]] = {}
    for secret, where, env in needed:
        if env is None:
            have = repo_secrets
        elif "${{" in env:  # an expression: whichever environment it names, any of them
            have = repo_secrets.union(*env_secrets.values())
        else:  # a named environment that does not exist holds nothing
            have = repo_secrets | env_secrets.get(env, set())
        if secret not in have:  # both sides upper-case: _refs/declared, and gh lists them so
            missing.setdefault(secret, []).append(where)
    for secret, wheres in sorted(missing.items()):
        row["kinds"].append(f"secret-missing: {secret} needed by {', '.join(sorted(set(wheres)))} and "
                            f"not set - its next run is red; gh secret set {secret} -R {slug}")
    row["evidence"] = {"needed": sorted({s for s, _, _ in needed}), "repo_secrets": sorted(repo_secrets),
                       "environments": sorted(env_secrets)}
    return row


def read_json(run: Run, cmd: list[str]):
    rc, out = run(cmd)
    if rc != 0:
        raise Blind(f"{' '.join(cmd[:4])}: rc {rc}: {out.strip()[:160]}")
    try:
        return json.loads(out)
    except ValueError as e:
        raise Blind(f"{' '.join(cmd[:4])}: unparseable answer") from e


def workflow_tree(run: Run, owner: str, name: str) -> dict[str, dict]:
    """Every workflow on the default branch, parsed. A missing .github/workflows is {}."""
    import yaml  # lazy: a missing PyYAML blinds THESE rows, never the rest of the audit

    got = read_json(run, ["gh", "api", "graphql", "-f", f"query={TREE_QUERY}", "-F", f"o={owner}", "-F", f"n={name}"])
    repo = (got.get("data") or {}).get("repository")
    if repo is None:
        raise Blind(f"{owner}/{name}: repository not readable ({got.get('errors')})")
    docs: dict[str, dict] = {}
    for e in (repo.get("object") or {}).get("entries") or []:
        fname = str(e.get("name", ""))
        if not fname.endswith((".yml", ".yaml")):
            continue
        text = (e.get("object") or {}).get("text")
        if text is None:
            raise Blind(f"{owner}/{name}/{fname}: blob text not returned (binary or too large)")
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as err:
            raise Blind(f"{owner}/{name}/{fname}: YAML does not parse: {err}") from err
        docs[fname] = doc if isinstance(doc, dict) else {}
    return docs


def gather(run: Run, slugs: list[str], owners: set[str] | None = None) -> list[dict]:
    """One row per slug that needs a secret. `owners`: whose reusable workflows are read as
    callees (default: the owners of `slugs`); a callee elsewhere needs every mapped value."""
    mine = {o.lower() for o in (owners if owners is not None else {s.split("/")[0] for s in slugs})}
    trees: dict[str, dict[str, dict] | None] = {}

    def tree(owner: str, name: str) -> dict[str, dict] | None:
        key = f"{owner}/{name}".lower()
        if key not in trees:
            try:
                trees[key] = workflow_tree(run, owner, name)
            except Blind:
                trees[key] = None
        return trees[key]

    def callee(owner: str, name: str, fname: str) -> dict | None:
        if owner.lower() not in mine:
            return None  # outside the audited owners: every mapped value is needed
        t = tree(owner, name)
        if t is None:  # an owned callee we FAILED to read is blindness, never "unknown callee"
            raise Blind(f"callee {owner}/{name}/{fname}: its workflow tree could not be read")
        return t.get(fname)

    rows = []
    for slug in slugs:
        owner, name = slug.split("/")
        try:
            docs = workflow_tree(run, owner, name)
            trees[slug.lower()] = docs
            needed = needs(slug, docs, callee)
            if not needed:
                continue  # needs no secret: nothing to be missing
            repo_secrets = {str(x["name"]) for x in read_json(run, ["gh", "secret", "list", "-R", slug, "--json", "name"])}
            envs = read_json(run, ["gh", "api", f"repos/{slug}/environments", "--jq", "[.environments[].name]"])
            env_secrets = {str(e): {str(x["name"]) for x in read_json(
                run, ["gh", "secret", "list", "-R", slug, "--env", str(e), "--json", "name"])} for e in envs or []}
            rows.append(evaluate(slug, needed, repo_secrets, env_secrets))
        except (Blind, KeyError, TypeError, AttributeError, ImportError) as e:
            rows.append(evaluate(slug, None, None, None, f"{type(e).__name__}: {e}"))
    return rows


def selftest() -> list[str]:
    """Every rule above (ci_kit/ghplane/secret_wiring_selftest.py)."""
    from ci_kit.ghplane import secret_wiring_selftest

    return secret_wiring_selftest.run()


if __name__ == "__main__":
    import sys
    fails = selftest()
    print("\n".join(fails) or "secret_wiring selftest OK")
    sys.exit(1 if fails else 0)
