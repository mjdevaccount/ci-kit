"""A compose image's PR label says what merging it DOES -- must fire.

One consumer's compose is shipped by a deploy reconciler, but WHICH services a merge recreates is
that consumer's deploy POLICY. The services it never recreates on its own (manual, or
absent = manual) were labelled `deploys-on-merge` (2026-11-14: langfuse stack, chainguard minio,
and through "compose images" caddy, crawl4ai, valkey) -- merged, they changed nothing on the host.
Their image names are pinned here from that POLICY (as of 2026-11-14); a service
that moves between recreate and manual there changes this list.

The effective labels are computed the way Renovate does it: every matching rule in order, a later
`labels` replacing an earlier one.
"""
from __future__ import annotations

import fnmatch
import pathlib

import json5
import pytest

PRESET = pathlib.Path(__file__).resolve().parent.parent / "renovate" / "default.json5"
# The consumer's compose, in both places it lives while its config repo folds into host-repo: the
# old repo's root, and the same file under host-repo's `stack/`. Every verdict below holds in both.
LAYOUTS = [("mjdevaccount/trade-infra", "docker-compose.yml"),
           ("mjdevaccount/edge-host", "stack/docker-compose.yml")]
# image -> the policy service(s) it runs: none of them may be recreated by a merge
HELD = {
    "langfuse/langfuse": "langfuse-web (unpolicied)",
    "langfuse/langfuse-worker": "langfuse-worker (unpolicied)",
    "clickhouse/clickhouse-server": "langfuse-clickhouse (manual, recreate_ok=False)",
    "redis": "langfuse-redis (unpolicied)",
    "cgr.dev/chainguard/minio": "langfuse-minio, langfuse-minio-ilm (unpolicied)",
    "caddy": "caddy (manual, recreate_ok=False)",
}
# a merge DOES recreate these (deploy POLICY recreate): the label must stay deploys-on-merge
# crawl4ai (2026-11-15) and valkey (2026-11-23) moved to drained `recreate` in that policy
# (host-repo scripts/infra_config.py), so a merge recreates them: they are no longer held.
RECREATED = ("grafana/loki", "prom/node-exporter", "searxng/searxng", "unclecode/crawl4ai", "valkey/valkey")


def _matches(rule: dict, dep: dict) -> bool:
    checks = {
        "matchRepositories": dep["repo"], "matchManagers": dep["manager"], "matchDatasources": "docker",
        "matchPackageNames": dep["name"], "matchUpdateTypes": dep["type"],
    }
    for key, value in checks.items():
        if key in rule and value not in rule[key]:
            return False
    # minimatch's `**` and fnmatch's `*` both cross `/`: the same verdict for these globs
    if "matchFileNames" in rule and not any(fnmatch.fnmatchcase(dep["file"], g) for g in rule["matchFileNames"]):
        return False
    checks["matchFileNames"] = dep["file"]
    unknown = [k for k in rule if k.startswith("match") and k not in checks]
    return not unknown  # a matcher this model does not read: treat the rule as not matching


def labels_for(name: str, update: str, repo: str = LAYOUTS[0][0], file: str = LAYOUTS[0][1]) -> list[str]:
    dep = {"repo": repo, "manager": "docker-compose", "name": name, "type": update, "file": file}
    out: list[str] = []
    for rule in json5.loads(PRESET.read_text(encoding="utf-8"))["packageRules"]:
        if _matches(rule, dep) and "labels" in rule:
            out = rule["labels"]
    return out


@pytest.mark.parametrize("layout", LAYOUTS, ids=[r for r, _ in LAYOUTS])
@pytest.mark.parametrize("update", ["patch", "minor", "digest"])
@pytest.mark.parametrize("image", sorted(HELD))
def test_a_service_no_merge_recreates_is_labelled_held_deploy_must_fire(image: str, update: str, layout) -> None:
    if image == "cgr.dev/chainguard/minio" and update != "digest":
        pytest.skip("minio is pinned `latest@digest`: digest is its only update")
    got = labels_for(image, update, *layout)
    assert "held-deploy" in got and "deploys-on-merge" not in got, f"{layout} {image} -> {HELD[image]}: {got}"


@pytest.mark.parametrize("layout", LAYOUTS, ids=[r for r, _ in LAYOUTS])
@pytest.mark.parametrize("image", RECREATED)
def test_a_service_a_merge_recreates_keeps_deploys_on_merge_must_not_fire(image: str, layout) -> None:
    assert labels_for(image, "minor", *layout) == ["deps", "deploys-on-merge"]


def test_the_folded_caddy_rule_is_scoped_to_stack() -> None:
    # A caddy compose OUTSIDE host-repo's stack/ is not the consumer's: no held-deploy from this rule.
    assert labels_for("caddy", "minor", "mjdevaccount/edge-host", "docker-compose.yml") == ["deps", "deploys-on-merge"]


def test_the_model_reads_every_matcher_the_caddy_rules_use() -> None:
    # A matcher _matches does not read makes it call the rule non-matching, and the held-deploy
    # verdicts above would then pass or fail for the wrong reason.
    rules = [r for r in json5.loads(PRESET.read_text(encoding="utf-8"))["packageRules"]
             if r.get("matchPackageNames") == ["caddy"] and "matchRepositories" in r]
    assert len(rules) == 4, rules
    known = {"matchRepositories", "matchManagers", "matchDatasources", "matchPackageNames",
             "matchUpdateTypes", "matchFileNames"}
    assert all(set(k for k in r if k.startswith("match")) <= known for r in rules)
