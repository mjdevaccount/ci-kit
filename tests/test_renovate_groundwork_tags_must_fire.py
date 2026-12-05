"""The groundwork package-tag managers in renovate/default.json5 read the shapes they exist for, only
those, and resolve a tag to the version Renovate compares.

groundwork releases each package by its own tag, `<package>-vX.Y.Z`. A pin on one (a CI line's
`groundwork@host-kit-v0.2.0`, host-kit.toml's `pin`) that no manager reads is a pin nobody bumps,
and nothing red says so. This reads the patterns OUT OF the preset (no copy to drift), turns RE2's
`(?<name>` into Python's `(?P<name>`, renders the `{{{pkg}}}` extractVersion template, and drives
each both ways.
"""

from __future__ import annotations

import json
import pathlib
import re

from test_renovate_floating_digest import _resolve

PRESET = pathlib.Path(__file__).resolve().parent.parent / "renovate" / "default.json5"
TEXT = PRESET.read_text(encoding="utf-8")


def _string_on(marker: str, key: str) -> str:
    """The one JSON string literal on the preset line holding `marker` (after `key:` when given)."""
    lines = [ln for ln in TEXT.splitlines() if marker in ln]
    assert len(lines) == 1, f"expected ONE preset line holding {marker!r}, found {len(lines)}"
    literal = lines[0].strip().rstrip(",")
    if key:
        literal = literal.split(f"{key}:", 1)[1].strip().rstrip(",")
    literal = literal.strip("[] ")
    return json.loads(literal)


def _py(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern.replace("(?<", "(?P<"))


URL = _py(_string_on("mjdevaccount/groundwork(?:", ""))
PIN = _py(_string_on("pin\\\\s*=", "matchStrings"))
URL_EXTRACT = _string_on('"^{{{pkg}}}-v(?<version>', "extractVersionTemplate")
PIN_EXTRACT = _string_on('"^host-kit-v(?<version>', "extractVersionTemplate")


def _all(p: re.Pattern[str], text: str) -> list[dict[str, str]]:
    return [{k: v for k, v in m.groupdict().items() if v is not None} for m in p.finditer(text)]


def test_a_ci_line_pinning_a_groundwork_package_is_read_per_package() -> None:
    line = (
        '        run: uvx --from "git+https://github.com/mjdevaccount/groundwork@host-kit-v0.2.0'
        '#subdirectory=packages/host-kit" host-kit vendor --check\n'
    )
    assert _all(URL, line) == [{"pkg": "host-kit", "currentValue": "0.2.0"}]
    two = "groundwork@platform-kit-v0.33.0 ... https://github.com/mjdevaccount/groundwork.git@learn-kit-v1.2.3 "
    assert _all(URL, "https://github.com/mjdevaccount/" + two) == [
        {"pkg": "platform-kit", "currentValue": "0.33.0"},
        {"pkg": "learn-kit", "currentValue": "1.2.3"},
    ]


def test_the_plain_kit_shape_and_a_prerelease_are_not_read() -> None:
    assert not _all(URL, "https://github.com/mjdevaccount/groundwork@v1.2.3 ")  # the @vX.Y.Z manager's
    assert not _all(URL, "https://github.com/mjdevaccount/ci-kit@host-kit-v0.2.0 ")  # another repo
    assert not _all(URL, "https://github.com/mjdevaccount/groundwork@host-kit-v0.2.0-rc1 ")


def test_the_extract_template_keeps_only_this_packages_tags() -> None:
    rendered = _py(URL_EXTRACT.replace("{{{pkg}}}", "host-kit"))
    assert rendered.match("host-kit-v0.2.0")["version"] == "0.2.0"
    for other in ("platform-kit-v0.33.0", "v0.2.0", "host-kit-v0.2.0-rc1", "xhost-kit-v1.0.0"):
        assert not rendered.match(other), other


def test_host_kit_toml_pin_is_read_and_only_the_top_level_pin() -> None:
    toml = '# host-kit renders these\npin = "0.2.0"\n\n[[vendor]]\ndest = "x"\nfiles = ["a"]\n'
    assert _all(PIN, toml) == [{"currentValue": "0.2.0"}]
    assert _all(PIN, 'pin = "0.1.0"\n') == [{"currentValue": "0.1.0"}]  # first line of the file
    assert not _all(PIN, '# pin = "0.2.0"\n')
    assert not _all(PIN, 'spin = "0.2.0"\n')
    assert _py(PIN_EXTRACT).match("host-kit-v0.2.0")["version"] == "0.2.0"
    assert not _py(PIN_EXTRACT).match("platform-kit-v0.2.0")


def test_both_host_kit_spots_share_one_dep_name_so_they_move_in_one_pr() -> None:
    blocks = TEXT.split("customManagers: [", 1)[1].split("packageRules:", 1)[0]
    url_block = blocks.split("groundwork package pinned by git URL tag", 1)[1].split("},", 1)[0]
    pin_block = blocks.split("host-kit pin in host-kit.toml", 1)[1].split("},", 1)[0]
    assert 'depNameTemplate: "groundwork/{{{pkg}}}"' in url_block
    assert 'depNameTemplate: "groundwork/host-kit"' in pin_block  # == the URL's for pkg host-kit
    for block in (url_block, pin_block):
        assert 'packageNameTemplate: "mjdevaccount/groundwork"' in block
        assert 'datasourceTemplate: "github-tags"' in block


def _block(title: str) -> str:
    managers = TEXT.split("customManagers: [", 1)[1].split("packageRules:", 1)[0]
    return managers.split(title, 1)[1].split("},", 1)[0]


def _file_patterns(block: str) -> list[re.Pattern[str]]:
    """The block's managerFilePatterns, each `/regex/` turned into a Python pattern."""
    after = block.split("managerFilePatterns:", 1)[1]
    raw = after[: re.search(r'"\s*,?\s*\]', after).end()]  # the list ends at a `]` after a quote, not `[^/]`'s
    return [_py(json.loads(s)[1:-1]) for s in re.findall(r'"(?:[^"\\]|\\.)*"', raw)]


def test_the_file_patterns_reach_the_files_that_carry_the_pins() -> None:
    url = _file_patterns(_block("groundwork package pinned by git URL tag"))
    for path in (".github/workflows/ci.yml", "scripts/install.sh", "Dockerfile"):
        assert any(p.search(path) for p in url), path
    assert not any(p.search(path) for p in url for path in ("uv.lock", "docs/x.md"))
    pin = _file_patterns(_block("host-kit pin in host-kit.toml"))
    assert any(p.search("host-kit.toml") for p in pin)
    assert any(p.search("sub/host-kit.toml") for p in pin)
    assert not any(p.search("xhost-kit.toml") or p.search("pyproject.toml") for p in pin)
    for title in ("groundwork package pinned by git URL tag", "host-kit pin in host-kit.toml"):
        assert 'versioningTemplate: "semver"' in _block(title), title


def test_host_kit_has_a_group_of_its_own_and_its_siblings_keep_theirs() -> None:
    def dep(name: str) -> dict[str, str]:
        return {
            "manager": "regex",
            "datasource": "github-tags",
            "updateType": "minor",
            "depName": name,
            "packageName": "mjdevaccount/groundwork",
            "sourceUrl": "https://github.com/mjdevaccount/groundwork",
        }

    # a red-until-re-rendered host-kit bump must not hold its siblings' bumps in one PR
    assert _resolve(dep("groundwork/host-kit"))["groupName"] == "groundwork host-kit"
    assert _resolve(dep("groundwork/platform-kit"))["groupName"] == "groundwork"
