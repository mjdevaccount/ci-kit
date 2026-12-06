"""secret_wiring's selftest, one function per concern (ruff PLR0915 holds each under 50 statements).

`secret_wiring.selftest()` calls `run()`. Needs PyYAML (the `ghplane` extra).
"""
from __future__ import annotations

import json

import yaml

from ci_kit.ghplane.secret_wiring import Blind, evaluate, gather, needs

ld = yaml.safe_load

KIT = {"pr-autoupdate.yml": ld(
    "on:\n  workflow_call:\n    secrets:\n      token: {required: true}\n      ntfy-url: {required: false}\n"
    "jobs:\n  update: {runs-on: x, steps: [{run: 'echo ${{ secrets.token }} ${{ secrets.ntfy-url }} "
    "${{ secrets.INHERITED }}'}]}\n"),
    # a relock-uv callee: declared `required: false`, red BY NAME when a relock is needed.
    "relock-uv.yml": ld(
    "on:\n  workflow_call:\n    secrets:\n      PR_UPDATE_TOKEN: {required: false}\n      NOTE_URL: {required: false}\n"
    "jobs:\n  push:\n    runs-on: x\n    steps:\n      - run: |\n          [ \"$HAS\" = true ] || "
    "{ echo \"::error::PR_UPDATE_TOKEN is not set on $R\"; exit 1; }\n")}


def callee(owner: str, name: str, fname: str):
    return KIT.get(fname) if name in ("kit", "shared-ci") else None


def kinds(docs: dict, repo: set[str], env: dict | None = None) -> list[str]:
    return evaluate("o/r", needs("o/r", docs, callee), repo, env or {})["kinds"]


def _direct() -> list[str]:
    """A job's own secret reads: missing, held, optional through a callee, text, case, blind index."""
    f: list[str] = []
    # THE CASE: relock.yml pushes with PR_UPDATE_TOKEN, the repo holds none.
    relock = {"relock.yml": ld("on: {pull_request: {}}\njobs:\n  relock:\n    runs-on: x\n    steps:\n"
                               "      - uses: actions/checkout@v6\n        with: {token: '${{ secrets.PR_UPDATE_TOKEN }}'}\n")}
    got = kinds(relock, set())
    if len(got) != 1 or not got[0].startswith("secret-missing: PR_UPDATE_TOKEN needed by relock.yml/relock"):
        f.append(f"the relock job's missing PR_UPDATE_TOKEN was not reported: {got}")
    if kinds(relock, {"PR_UPDATE_TOKEN"}):
        f.append("a held PR_UPDATE_TOKEN was reported missing")
    # The callee's declaration decides: ntfy-url is optional (callers hold no NTFY_URL, on purpose).
    upd = {"pr-autoupdate.yml": ld(
        "on: {push: {branches: [main]}}\njobs:\n  update:\n    uses: o/kit/.github/workflows/pr-autoupdate.yml@v1\n"
        "    secrets: {token: '${{ secrets.PR_UPDATE_TOKEN }}', ntfy-url: '${{ secrets.NTFY_URL }}'}\n")}
    if kinds(upd, {"PR_UPDATE_TOKEN"}):
        f.append("an optional callee secret (ntfy-url <- NTFY_URL) was reported missing")
    if not any("PR_UPDATE_TOKEN" in k for k in kinds(upd, set())):
        f.append("a required callee secret (token <- PR_UPDATE_TOKEN) was not needed")
    # THE CASE through a callee: `required: false` is not optional when the callee's own error names
    # it (a relock callee). A declared secret no error names stays optional.
    fin = {"relock.yml": ld(
        "on: pull_request\njobs:\n  relock:\n    uses: o/shared-ci/.github/workflows/relock-uv.yml@v1\n"
        "    secrets: {PR_UPDATE_TOKEN: '${{ secrets.PR_UPDATE_TOKEN }}', NOTE_URL: '${{ secrets.NOTE_URL }}'}\n")}
    got = kinds(fin, set())
    if len(got) != 1 or not got[0].startswith("secret-missing: PR_UPDATE_TOKEN needed by relock.yml/relock"):
        f.append(f"a callee that is red BY NAME without PR_UPDATE_TOKEN did not need it (only): {got}")
    # `secrets.NAME` outside `${{ }}` is text (a step running scripts/secrets.py).
    if kinds({"p.yml": ld("on: push\njobs:\n  a: {runs-on: x, steps: [{run: 'python scripts/secrets.py'}]}\n")}, set()):
        f.append("a filename outside an expression was read as a secret")
    # Secret names are case-insensitive (gh lists them upper-cased).
    if kinds({"l.yml": ld("on: push\njobs:\n  a: {runs-on: x, steps: [{run: '${{ secrets.pr_update_token }}'}]}\n")},
             {"PR_UPDATE_TOKEN"}):
        f.append("a lower-case reference to a held secret was reported missing")
    # Presence tests on either side; an indexed read names its secret at run time: blind.
    if kinds({"c.yml": ld("on: push\njobs:\n  a: {runs-on: x, env: {H: \"${{ '' != secrets.PAT }}\"}, steps: [{run: echo}]}\n")}, set()):
        f.append("a reversed presence test ('' != secrets.X) was reported missing")
    try:
        needs("o/r", {"d.yml": ld("on: push\njobs:\n  a: {runs-on: x, steps: [{run: \"${{ secrets['X'] }}\"}]}\n")}, callee)
        f.append("an indexed secrets['X'] read was read as needing nothing")
    except Blind:
        pass
    return f


def _callees() -> list[str]:
    """Callees and environments: unreadable callee, workflow_call-only, presence tests, inherit."""
    f: list[str] = []
    # A callee nobody can read: every mapped value is needed (never silently optional).
    other = {"x.yml": ld("on: push\njobs:\n  a:\n    uses: someone/else/.github/workflows/w.yml@v1\n"
                         "    secrets: {k: '${{ secrets.NTFY_URL }}'}\n")}
    if not any("NTFY_URL" in k for k in kinds(other, set())):
        f.append("a value mapped into an unreadable callee was read as optional")
    # A workflow_call-only file reads its CALLER's names (declared, or inherited undeclared).
    if kinds(KIT, set()):
        f.append("a workflow_call-only file's own secret names were read as repository secrets")
    mixed = {"m.yml": ld("on:\n  workflow_dispatch: {}\n  workflow_call:\n    secrets: {tok: {required: true}}\n"
                         "jobs:\n  a: {runs-on: x, steps: [{run: 'x ${{ secrets.tok }} ${{ secrets.REAL }}'}]}\n")}
    got = kinds(mixed, set())
    if len(got) != 1 or "REAL" not in got[0]:
        f.append(f"a mixed-trigger file: declared name read as a repo secret, or REAL missed: {got}")
    # A presence test asks whether it is set; a value read needs it.
    probe = "on: push\njobs:\n  a:\n    runs-on: x\n    env: {HAS: \"${{ secrets.PAT != '' }}\"}\n    steps: [{run: '%s'}]\n"
    if kinds({"c.yml": ld(probe % "echo")}, set()):
        f.append("a presence-test-only secret was reported missing")
    if not kinds({"c.yml": ld(probe % "x ${{ secrets.PAT }}")}, set()):
        f.append("a presence-tested secret that is ALSO read for its value was not needed")
    # Environment secrets reach only a job that names the environment.
    env_job = ("on: {schedule: [{cron: '0 * * * *'}]}\njobs:\n  rot:\n    runs-on: x\n"
               "%s    steps: [{run: 'x ${{ secrets.CONFIG_API_KEY }}'}]\n")
    envs = {"main-only": {"CONFIG_API_KEY"}}
    if kinds({"r.yml": ld(env_job % "    environment: main-only\n")}, set(), envs):
        f.append("an environment secret did not reach the job naming that environment")
    if kinds({"r.yml": ld(env_job % "    environment: {name: main-only}\n")}, set(), envs):
        f.append("an environment named in mapping form was not read")
    if not kinds({"r.yml": ld(env_job % "")}, set(), envs):
        f.append("an environment secret reached a job that names no environment")
    if not kinds({"r.yml": ld(env_job % "    environment: other\n")}, set(), envs):
        f.append("a job in a nonexistent environment was given another environment's secrets")
    if kinds({"x.yml": ld("on: push\njobs:\n  a: {runs-on: x, steps: [{run: '${{ secrets.GITHUB_TOKEN }}'}]}\n")}, set()):
        f.append("GITHUB_TOKEN was reported missing")
    # `secrets: inherit`: the callee's needed declared names plus every name it reads undeclared
    # (a caller -> the kit's pr-autoupdate); its optional ntfy-url is not needed.
    inh = {"i.yml": ld("on: push\njobs:\n  a:\n    uses: o/kit/.github/workflows/pr-autoupdate.yml@v1\n    secrets: inherit\n")}
    got = [k.split(" needed")[0] for k in kinds(inh, set())]
    if got != ["secret-missing: INHERITED", "secret-missing: TOKEN"]:
        f.append(f"inherit did not need exactly the callee's needed + undeclared names: {got}")
    blind_inh = {"i.yml": ld("on: push\njobs:\n  a:\n    uses: someone/else/.github/workflows/w.yml@v1\n    secrets: inherit\n")}
    try:
        needs("o/r", blind_inh, callee)
        f.append("inherit into an unreadable callee was read as needing nothing")
    except Blind:
        pass
    # Blindness is never clean.
    if evaluate("o/r", None, None, None)["kinds"] != ["unqueried"]:
        f.append("an unread repo was not unqueried")

    return f


def _gather() -> list[str]:
    """gather over a faked gh: rows carried, every failed or unparseable read is unqueried."""
    f: list[str] = []
    def fake(answers: dict):
        def run(cmd, cwd=None):
            key = "graphql" if "graphql" in cmd else ("env-list" if "--env" in cmd else (
                "secrets" if cmd[1] == "secret" else "envs"))
            return answers.get(key, (1, "boom"))
        return run
    tree = json.dumps({"data": {"repository": {"object": {"entries": [
        {"name": "relock.yml", "object": {"text": "on: pull_request\njobs:\n  a: {runs-on: x, "
                                                  "steps: [{run: '${{ secrets.PR_UPDATE_TOKEN }}'}]}\n"}}]}}}})
    ok = {"graphql": (0, tree), "secrets": (0, "[]"), "envs": (0, "[]")}
    if [r["kinds"][0][:38] for r in gather(fake(ok), ["o/r"])] != ["secret-missing: PR_UPDATE_TOKEN needed"]:
        f.append("gather did not carry a missing secret to its row")
    for broken in ("graphql", "secrets", "envs"):
        if gather(fake({**ok, broken: (1, "HTTP 502")}), ["o/r"])[0]["kinds"] != ["unqueried"]:
            f.append(f"a failed {broken} read was not unqueried")
    if gather(fake({**ok, "graphql": (0, "not json")}), ["o/r"])[0]["kinds"] != ["unqueried"]:
        f.append("an unparseable workflow tree was not unqueried")
    if gather(fake({**ok, "graphql": (0, '{"data": {"repository": null}}')}), ["o/r"])[0]["kinds"] != ["unqueried"]:
        f.append("an unreadable repository was not unqueried")
    bad_yaml = tree.replace("on: pull_request", "on: [unclosed")
    if gather(fake({**ok, "graphql": (0, bad_yaml)}), ["o/r"])[0]["kinds"] != ["unqueried"]:
        f.append("a workflow whose YAML does not parse was not unqueried")
    # An OWNED callee whose tree read failed is blindness, not "unknown callee" -- read as
    # unknown, a 502 on the kit's repo would tell every caller to set the NTFY_URL it skips on purpose.
    caller = json.dumps({"data": {"repository": {"object": {"entries": [{"name": "pr-autoupdate.yml", "object": {"text":
        "on: push\njobs:\n  update:\n    uses: o/kit/.github/workflows/pr-autoupdate.yml@v1\n"
        "    secrets: {ntfy-url: '${{ secrets.NTFY_URL }}'}\n"}}]}}}})

    def by_repo(cmd, cwd=None):
        if "graphql" in cmd:
            return (1, "HTTP 502") if "n=kit" in cmd else (0, caller)
        return (0, "[]")
    got = gather(by_repo, ["o/app"])
    if [r["kinds"] for r in got] != [["unqueried"]]:
        f.append(f"an unreadable owned callee became findings, not unqueried: {[r['kinds'] for r in got]}")
    none = json.dumps({"data": {"repository": {"object": None}}})
    if gather(fake({**ok, "graphql": (0, none)}), ["o/r"]):
        f.append("a repo with no workflows got a row")
    return f


def run() -> list[str]:
    return _direct() + _callees() + _gather()
