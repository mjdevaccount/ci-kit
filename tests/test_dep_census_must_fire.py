"""ci-dep-census must fire: a repo locking a bad version -> 1, an unlocked mention -> 1, a repo it
could not read (graph off or partial, a page cut short, a tree listing cut) -> 2 even beside findings,
ok/absent only -> 0; the graph's blind `requirements.lock` is read directly; the graph's dependency
pages are followed. `gh` is stubbed in-process with answers of the live GraphQL / REST shape."""
from __future__ import annotations

import json

import pytest

from ci_kit import dep_census as dc


def graph(*mans, more: bool = False, extra: int = 0) -> str:
    """The live GraphQL shape. `more`: manifest 0 has a second page (holding one dependency, so its
    count is one higher); `extra` adds to manifest 0's count without serving it."""
    nodes = []
    for i, (f, deps) in enumerate(mans):
        count = len(deps) + ((1 if more else 0) + extra if i == 0 else 0)
        nodes.append({"id": f"M{i}", "filename": f, "parseable": True, "exceedsMaxSize": False,
                      "dependenciesCount": count, "dependencies": {
                          "pageInfo": {"hasNextPage": more and i == 0, "endCursor": "C1"},
                          "nodes": [{"packageName": n, "packageManager": m, "requirements": r}
                                    for n, m, r in deps]}})
    return json.dumps({"data": {"repository": {"defaultBranchRef": {"name": "main", "target": {"oid": "c0ffee"}},
                                               "dependencyGraphManifests": {"pageInfo": {"hasNextPage": False},
                                                                            "nodes": nodes}}}})


def tree(*paths: str, truncated: bool = False) -> str:
    return json.dumps({"truncated": truncated, "tree": [{"path": p, "type": "blob"} for p in paths]})


PIP = "PIP"


def run(monkeypatch, capsys, per_repo: dict[str, dict[str, str]], *args: str) -> tuple[int, str]:
    def fake(argv):
        joined = " ".join(argv)
        repo = next((r for r in per_repo if f"repos/{r}/" in joined
                     or (f"owner={r.split('/')[0]}" in joined and f"name={r.split('/')[1]}" in joined)), None)
        if repo is None and "MORE" in str(per_repo.get("_more")) and "node(id" in joined:
            return per_repo["_more"]["MORE"]
        answers = per_repo.get(repo or "", {})
        for key, val in answers.items():
            if key in joined:
                if val.startswith("!"):
                    raise dc.Blind(val[1:])
                return val
        raise dc.Blind(f"no canned answer: {joined[:60]}")
    monkeypatch.setattr(dc, "gh", fake)
    rc = dc.main(list(args) + [f"--repo={r}" for r in per_repo if not r.startswith("_")])
    out = capsys.readouterr()
    return rc, out.out + out.err


OK = {"graphql": graph(("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")])), "git/trees": tree("uv.lock")}
BAD = {"graphql": graph(("uv.lock", [("opentelemetry_api", PIP, "= 1.46.0")])), "git/trees": tree("uv.lock")}


def test_bad_lock_fires_and_names_the_relock(monkeypatch, capsys) -> None:
    rc, out = run(monkeypatch, capsys, {"o/a": OK, "o/b": BAD}, "--package", "OpenTelemetry.API", "--bad", "1.46.0")
    assert rc == 1, out
    assert "BAD      o/b -- uv.lock=1.46.0 [graph]" in out and "OK       o/a" in out
    assert "next action: o/b: uv.lock locks OpenTelemetry.API 1.46.0: relock it" in out


def test_ok_and_absent_only_is_0(monkeypatch, capsys) -> None:
    none = {"graphql": graph(("package.json", [("left-pad", "NPM", "= 1.0.0")])), "git/trees": tree("package.json")}
    rc, out = run(monkeypatch, capsys, {"o/a": OK, "o/n": none}, "--package", "opentelemetry-api", "--bad", "1.46.0")
    assert rc == 0 and "1 ok, 1 absent" in out and "next action: none" in out, out


def test_requirements_lock_the_graph_cannot_see_is_read_directly(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("svc/requirements.in", [("opentelemetry-api", PIP, "< 1.47")])),
            "git/trees": tree("svc/requirements.in", "svc/requirements.lock"),
            "contents/svc/requirements.lock": "# header\nopentelemetry-api==1.46.0 \\\n    --hash=sha256:aa\n"}
    rc, out = run(monkeypatch, capsys, {"o/l": repo}, "--package", "opentelemetry-api", "--bad", "1.46.0")
    assert rc == 1 and "svc/requirements.lock=1.46.0 [lock-file]" in out, out
    assert "opentelemetry-api!=1.46.0" in out  # the lock-file relock advice, not uv lock


def test_unlocked_mention_is_floating(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("requirements.txt", [("opentelemetry-api", PIP, ">= 1.30")])),
            "git/trees": tree("requirements.txt")}
    rc, out = run(monkeypatch, capsys, {"o/f": repo}, "--package", "opentelemetry-api")
    assert rc == 1 and "FLOATING o/f -- unlocked in requirements.txt" in out, out


def test_range_beside_a_lock_is_the_lock_s_input_not_floating(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("pyproject.toml", [("opentelemetry-api", PIP, "< 1.47")]),
                             ("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")])),
            "git/trees": tree("pyproject.toml", "uv.lock"), "contents/pyproject.toml": "[project]\n"}
    rc, out = run(monkeypatch, capsys, {"o/x": repo}, "--package", "opentelemetry-api")
    assert rc == 0 and "OK       o/x -- uv.lock=1.45.2" in out, out


@pytest.mark.parametrize(("answers", "why"), [
    ({"graphql": "!HTTP 404: Not Found"}, "HTTP 404"),
    ({"graphql": graph(), "git/trees": tree("pyproject.toml")}, "graph is off"),
    ({"graphql": graph(("uv.lock", [])), "git/trees": tree("uv.lock", truncated=True)}, "truncated"),
    ({"graphql": json.dumps({"errors": [{"message": "rate limited"}]})}, "rate limited"),
    ({"graphql": "not json"}, "not JSON"),
])
def test_could_not_look_is_2_even_beside_a_finding(monkeypatch, capsys, answers, why) -> None:
    rc, out = run(monkeypatch, capsys, {"o/b": BAD, "o/z": answers}, "--package", "opentelemetry-api",
                  "--bad", "1.46.0")
    assert rc == 2 and "BLIND    o/z" in out and why in out and "BAD      o/b" in out, out


def test_dependency_pages_are_followed(monkeypatch, capsys) -> None:
    more = json.dumps({"data": {"node": {"dependencies": {"pageInfo": {"hasNextPage": False}, "nodes": [
        {"packageName": "opentelemetry-api", "packageManager": PIP, "requirements": "= 1.46.0"}]}}}})
    first = {"graphql": graph(("uv.lock", [("anyio", PIP, "= 4.0.0")]), more=True), "git/trees": tree("uv.lock")}
    rc, out = run(monkeypatch, capsys, {"o/p": first, "_more": {"MORE": more}}, "--package", "opentelemetry-api",
                  "--bad", "1.46.0")
    assert rc == 1 and "uv.lock=1.46.0" in out, out


def test_json_carries_verdict_rows_and_next_action(monkeypatch, capsys) -> None:
    rc, out = run(monkeypatch, capsys, {"o/b": BAD}, "--package", "opentelemetry-api", "--bad", "1.46.0", "--json")
    doc = json.loads(out)
    assert rc == 1 and doc["verdict"] == "finding" and doc["repos"][0]["verdict"] == "bad"
    assert doc["next_action"].startswith("o/b: uv.lock locks")


def test_no_repos_or_bad_repo_name_is_2(monkeypatch, capsys) -> None:
    assert dc.main(["--package", "x"]) == 2
    rc, out = run(monkeypatch, capsys, {"not-a-slug": {}}, "--package", "x")
    assert rc == 2 and "is not OWNER/NAME" in out, out


def test_selftest_passes_and_can_fail(monkeypatch) -> None:
    assert dc.selftest() == []
    monkeypatch.setattr(dc, "exact", lambda req: None)  # nothing reads as locked any more
    assert any("want ok" in f or "want bad" in f for f in dc.selftest())


# ---------------------------------------------------------------- reviewer findings, one test each
def test_a_manifest_the_graph_does_not_list_is_blind_even_beside_others(monkeypatch, capsys) -> None:
    # the graph lists a workflow-ish manifest and one uv.lock; a second service's lock is not in it
    repo = {"graphql": graph(("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")])),
            "git/trees": tree("uv.lock", "svc/uv.lock", "README.md")}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api")
    assert rc == 2 and "does not list svc/uv.lock" in out, out


def test_an_npm_manifest_does_not_blind_a_pypi_census(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")])),
            "git/trees": tree("uv.lock", "web/package.json")}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api")
    assert rc == 0 and "OK       o/p" in out, out


@pytest.mark.parametrize(("flag", "why"), [("exceedsMaxSize", "too large"), ("parseable", "unparseable")])
def test_a_manifest_the_graph_could_not_read_is_blind(monkeypatch, capsys, flag, why) -> None:
    doc = json.loads(graph(("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")])))
    node = doc["data"]["repository"]["dependencyGraphManifests"]["nodes"][0]
    node[flag] = flag == "exceedsMaxSize"
    rc, out = run(monkeypatch, capsys, {"o/p": {"graphql": json.dumps(doc), "git/trees": tree("uv.lock")}},
                  "--package", "opentelemetry-api")
    assert rc == 2 and why in out, out


def test_a_dependency_list_short_of_its_count_is_blind(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("uv.lock", [("anyio", PIP, "= 4.0.0")]), extra=1), "git/trees": tree("uv.lock")}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api")
    assert rc == 2 and "read 1 dependencies, the graph counts 2" in out, out


def test_a_next_page_with_no_cursor_is_blind_not_a_loop(monkeypatch, capsys) -> None:
    doc = json.loads(graph(("uv.lock", [("anyio", PIP, "= 4.0.0")]), more=True))
    doc["data"]["repository"]["dependencyGraphManifests"]["nodes"][0]["dependencies"]["pageInfo"]["endCursor"] = None
    rc, out = run(monkeypatch, capsys, {"o/p": {"graphql": json.dumps(doc), "git/trees": tree("uv.lock")}},
                  "--package", "opentelemetry-api")
    assert rc == 2 and "hasNextPage with no endCursor" in out, out


def test_an_empty_further_page_is_blind(monkeypatch, capsys) -> None:
    first = {"graphql": graph(("uv.lock", [("anyio", PIP, "= 4.0.0")]), more=True), "git/trees": tree("uv.lock")}
    rc, out = run(monkeypatch, capsys, {"o/p": first, "_more": {"MORE": json.dumps({"data": {"node": None}})}},
                  "--package", "opentelemetry-api")
    assert rc == 2 and "further dependency page came back empty" in out, out


def test_a_range_in_another_directory_is_floating_beside_an_ok_lock(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("a/uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")]),
                             ("b/requirements.txt", [("opentelemetry-api", PIP, ">= 1.30")])),
            "git/trees": tree("a/uv.lock", "b/requirements.txt")}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api", "--json")
    doc = json.loads(out)
    assert rc == 1 and doc["repos"][0]["verdict"] == "floating", out
    assert doc["repos"][0]["floating"] == ["b/requirements.txt"] and doc["repos"][0]["locks"][0]["file"] == "a/uv.lock"


def test_range_beside_its_lock_leaves_floating_empty(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("svc/requirements.in", [("opentelemetry-api", PIP, "< 1.47")]),
                             ("svc/requirements.txt", [("opentelemetry-api", PIP, "== 1.45.2")])),
            "git/trees": tree("svc/requirements.in", "svc/requirements.txt")}  # pip-tools: .in -> .txt
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api", "--json")
    doc = json.loads(out)
    assert rc == 0 and doc["repos"][0]["floating"] == [] and doc["repos"][0]["verdict"] == "ok", out


@pytest.mark.parametrize("bad", ["1.46", "v1.46.0", "1.46.0", " 1.46.0.0 "])
def test_bad_is_compared_as_a_version_not_a_string(monkeypatch, capsys, bad) -> None:
    rc, out = run(monkeypatch, capsys, {"o/b": BAD}, "--package", "opentelemetry-api", "--bad", bad)
    assert rc == 1 and "BAD      o/b" in out and f"(bad: {bad})" in out, out


def test_bad_does_not_match_a_neighbouring_version(monkeypatch, capsys) -> None:
    rc, out = run(monkeypatch, capsys, {"o/b": BAD}, "--package", "opentelemetry-api", "--bad", "1.4.6")
    assert rc == 0 and "OK       o/b" in out, out


def test_an_answer_that_is_not_utf8_is_blind_not_a_crash(monkeypatch, capsys) -> None:
    class R:
        returncode, stdout, stderr = 0, b"\xff\xfe{", b""
    monkeypatch.setattr(dc.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(dc.Blind, match="not UTF-8"):
        dc.gh(["api", "x"])


def test_an_unexpected_exception_in_one_repo_is_that_repo_s_blind(monkeypatch, capsys) -> None:
    def boom(run, repo):
        raise KeyError("id")
    monkeypatch.setattr(dc, "manifests", boom)
    rc, out = run(monkeypatch, capsys, {"o/b": BAD, "o/c": OK}, "--package", "opentelemetry-api")
    assert rc == 2 and "BLIND    o/b -- KeyError" in out and "BLIND    o/c" in out, out


def test_actions_is_not_an_ecosystem(monkeypatch, capsys) -> None:
    with pytest.raises(SystemExit):
        dc.main(["--package", "actions/checkout", "--ecosystem", "actions", "--repo", "o/p"])


def test_reads_are_pinned_to_the_head_commit_and_paths_are_quoted() -> None:
    seen: list[str] = []
    def fake(argv):
        seen.append(" ".join(argv))
        if "graphql" in argv:
            return graph(("svc dir/requirements.in", [("opentelemetry-api", PIP, "< 1.47")]))
        if any("git/trees" in a for a in argv):
            return tree("svc dir/requirements.in", "svc dir/requirements.lock")
        return "opentelemetry-api==1.45.2\n"
    row = dc.census_repo(fake, "o/p", "opentelemetry-api", "pypi", set())
    assert row.verdict == "ok", row
    assert any("git/trees/c0ffee?recursive=1" in s for s in seen), seen
    assert any("contents/svc%20dir/requirements.lock?ref=c0ffee" in s for s in seen), seen


def test_lock_file_with_bom_and_spaced_equals_is_read() -> None:
    text = "\ufeffopentelemetry-api == 1.46.0 \\\n    --hash=sha256:aa\nother==1.0\n"
    assert dc.lock_file_versions(text, "opentelemetry_api") == ["1.46.0"]


def test_pyproject_extra_or_group_without_a_lock_is_floating(monkeypatch, capsys) -> None:
    pyproject = ('[project]\nname = "x"\ndependencies = []\n'
                 '[project.optional-dependencies]\notel = ["opentelemetry-api>=1.30"]\n')
    repo = {"graphql": graph(("pyproject.toml", [])), "git/trees": tree("pyproject.toml"),
            "contents/pyproject.toml": pyproject}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api")
    assert rc == 1 and "FLOATING o/p -- unlocked in pyproject.toml" in out, out
    group = '[dependency-groups]\ndev = ["opentelemetry_api", {include-group = "x"}]\n'
    locked = {"graphql": graph(("pyproject.toml", []), ("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")])),
              "git/trees": tree("pyproject.toml", "uv.lock"), "contents/pyproject.toml": group}
    rc, out = run(monkeypatch, capsys, {"o/q": locked}, "--package", "opentelemetry-api")
    assert rc == 0 and "OK       o/q" in out, out


def test_a_pyproject_that_does_not_parse_is_blind(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("pyproject.toml", [])), "git/trees": tree("pyproject.toml"),
            "contents/pyproject.toml": "[project\n"}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api")
    assert rc == 2 and "does not parse" in out, out


def test_repos_file_with_bom_and_comments(tmp_path, monkeypatch, capsys) -> None:
    f = tmp_path / "repos.txt"
    f.write_bytes("\ufeffo/b  # the bad one\n\n# comment\no/b\n".encode())
    assert dc.read_repos([], [str(f)]) == ["o/b"]


# ---------------------------------------------------------------- second review, one test each
@pytest.mark.parametrize(("other", "why"), [
    ("uv.lock", "uv lock never reads requirements.txt"),
    ("requirements-dev.lock", "a dev lock does not pin the production install"),
])
def test_a_lock_clears_only_its_own_input(monkeypatch, capsys, other, why) -> None:
    graph_lock = other == "uv.lock"
    mans = [("requirements.txt", [("opentelemetry-api", PIP, ">= 1.30")])]
    if graph_lock:
        mans.append(("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")]))
    else:
        mans.append(("requirements-dev.in", []))
    paths = [m[0] for m in mans] + ([] if graph_lock else [other])
    repo = {"graphql": graph(*mans), "git/trees": tree(*paths),
            f"contents/{other}": "opentelemetry-api==1.45.2\n"}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api")
    assert rc == 1 and "FLOATING o/p" in out and "unlocked in requirements.txt" in out, (why, out)


@pytest.mark.parametrize("path", ["setup.py", "Pipfile", "requirements.in", "svc/requirements-dev.in"])
def test_graph_off_with_only_older_manifests_is_blind(monkeypatch, capsys, path) -> None:
    rc, out = run(monkeypatch, capsys, {"o/p": {"graphql": graph(), "git/trees": tree(path)}},
                  "--package", "opentelemetry-api")
    assert rc == 2 and f"does not list {path}" in out, out


def test_a_graph_behind_head_is_blind_not_a_stale_ok(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")]),
                             ("pyproject.toml", [("opentelemetry-api", PIP, ">= 1.30")])),
            "git/trees": tree("pyproject.toml"), "contents/pyproject.toml": "[project]\n"}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api")
    assert rc == 2 and "lists uv.lock" in out and "behind head" in out, out
    assert "uv.lock=1.45.2" not in out  # a file gone from head is not a lock


def test_a_known_bad_lock_survives_a_blind_row_and_leads_the_next_action(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("uv.lock", [("opentelemetry-api", PIP, "= 1.46.0")])),
            "git/trees": tree("uv.lock", "svc/uv.lock")}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api", "--bad", "1.46.0")
    assert rc == 2 and "BLIND    o/p" in out and "does not list svc/uv.lock" in out and "uv.lock=1.46.0" in out, out
    assert "next action: o/p: uv.lock locks opentelemetry-api 1.46.0: relock" in out, out


def test_an_unreadable_off_graph_file_does_not_hide_the_others(monkeypatch, capsys) -> None:
    repo = {"graphql": graph(("a/requirements.in", []), ("b/requirements.in", [])),
            "git/trees": tree("a/requirements.in", "a/requirements.lock", "b/requirements.in", "b/requirements.lock"),
            "contents/a/requirements.lock": "!HTTP 502", "contents/b/requirements.lock": "opentelemetry-api==1.46.0\n"}
    rc, out = run(monkeypatch, capsys, {"o/p": repo}, "--package", "opentelemetry-api", "--bad", "1.46.0")
    assert rc == 2 and "a/requirements.lock: HTTP 502" in out and "b/requirements.lock=1.46.0" in out, out


def test_a_missing_dependencies_count_is_blind(monkeypatch, capsys) -> None:
    doc = json.loads(graph(("uv.lock", [("opentelemetry-api", PIP, "= 1.45.2")])))
    doc["data"]["repository"]["dependencyGraphManifests"]["nodes"][0]["dependenciesCount"] = None
    rc, out = run(monkeypatch, capsys, {"o/p": {"graphql": json.dumps(doc), "git/trees": tree("uv.lock")}},
                  "--package", "opentelemetry-api")
    assert rc == 2 and "no dependenciesCount" in out, out


@pytest.mark.parametrize(("a", "b"), [("1.46.0rc1", "1.46rc1"), ("1.46.0-RC.1", "1.46rc1"),
                                      ("1.46.0.alpha2", "1.46a2"), ("V2.0", "2")])
def test_pypi_versions_fold_as_pep440(a, b) -> None:
    assert dc.norm_version(a, "pypi") == dc.norm_version(b, "pypi")


def test_pypi_fold_keeps_different_versions_apart() -> None:
    assert dc.norm_version("1.46rc1", "pypi") != dc.norm_version("1.46", "pypi")
    assert dc.norm_version("1.4.6", "pypi") != dc.norm_version("1.46", "pypi")


def test_npm_bad_must_be_full_semver(monkeypatch, capsys) -> None:
    with pytest.raises(SystemExit) as e:
        dc.main(["--package", "left-pad", "--ecosystem", "npm", "--bad", "1.46", "--repo", "o/p"])
    assert e.value.code == 2
