"""Every setup-uv step pins ONE exact uv version under a `# renovate:` annotation (v1.73.2).

THE CASE: with no `version:` setup-uv resolves `latest`, which fetches its versions manifest from
raw.githubusercontent.com on every job BEFORE it looks in the tool cache. A self-hosted runner
with a persistent tool cache still went to the network each job, and a slow WAN hop failed jobs
with `fetch failed`. An exact version skips the manifest; a tool-cache hit skips the download.

Pinned is only half: a pin nobody bumps rots. So the annotation must sit directly above each pin,
the preset's annotation manager must read the file the pin lives in, and all pins agree (Renovate
moves one depName in one PR; two values would mean a step it cannot see).
"""
from __future__ import annotations

import json
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILES = [ROOT / "action.yml", *sorted((ROOT / ".github" / "workflows").glob("*.yml"))]
PRESET = ROOT / "renovate" / "default.json5"
ANNOTATION = "# renovate: datasource=github-releases depName=astral-sh/uv"
EXACT = re.compile(r"^\d+\.\d+\.\d+$")


def _steps(doc: dict) -> list[dict]:
    out = list(((doc.get("runs") or {}).get("steps")) or [])
    for job in (doc.get("jobs") or {}).values():
        out += job.get("steps") or []
    return out


def _uv_steps(doc: dict) -> list[dict]:
    return [s for s in _steps(doc) if str(s.get("uses", "")).startswith("astral-sh/setup-uv@")]


def faults(texts: dict[str, str]) -> list[str]:
    out, versions = [], set()
    for name, text in texts.items():
        steps = _uv_steps(yaml.safe_load(text))
        lines = text.splitlines()
        annotated = sum(1 for i, ln in enumerate(lines[:-1]) if ln.strip() == ANNOTATION
                        and lines[i + 1].strip().startswith("version:"))
        for s in steps:
            v = str((s.get("with") or {}).get("version", ""))
            if not EXACT.match(v):
                out.append(f"{name}: setup-uv has no exact uv version ({v!r})")
            versions.add(v)
        if annotated != len(steps):
            out.append(f"{name}: {len(steps)} setup-uv step(s), {annotated} annotated `version:` line(s)")
    if len(versions) > 1:
        out.append(f"setup-uv steps pin different uv versions: {sorted(versions)}")
    return out


def _texts() -> dict[str, str]:
    return {f.name: f.read_text(encoding="utf-8") for f in FILES}


def _annotation_manager_patterns() -> list[re.Pattern[str]]:
    text = PRESET.read_text(encoding="utf-8")
    block = text[text.index('description: "third-party version pinned under a'):]
    block = block[block.index("managerFilePatterns: ["):block.index("],")]
    return [re.compile(json.loads(lit).strip("/")) for lit in re.findall(r'"(?:[^"\\]|\\.)*"', block)]


def test_every_setup_uv_step_pins_one_annotated_exact_version() -> None:
    texts = _texts()
    assert sum(len(_uv_steps(yaml.safe_load(t))) for t in texts.values()) >= 7
    assert faults(texts) == []


def test_the_annotation_manager_reads_every_file_a_pin_lives_in() -> None:
    pats = _annotation_manager_patterns()
    assert len(pats) >= 3
    for f in FILES:
        if _uv_steps(yaml.safe_load(f.read_text(encoding="utf-8"))):
            rel = f.relative_to(ROOT).as_posix()
            assert any(p.search(rel) for p in pats), f"{rel}: no annotation managerFilePattern reads it"


def test_an_unpinned_step_fires() -> None:
    texts = _texts()
    texts["action.yml"] = texts["action.yml"].replace('version: "', 'not-version: "', 1)
    got = faults(texts)
    assert "action.yml: setup-uv has no exact uv version ('')" in got
    assert "action.yml: 1 setup-uv step(s), 0 annotated `version:` line(s)" in got


def test_a_range_or_latest_fires() -> None:
    texts = _texts()
    texts["action.yml"] = re.sub(r'version: "[0-9.]+"', 'version: "latest"', texts["action.yml"], count=1)
    assert "action.yml: setup-uv has no exact uv version ('latest')" in faults(texts)


def test_two_versions_fire() -> None:
    texts = _texts()
    texts["action.yml"] = re.sub(r'version: "[0-9.]+"', 'version: "0.0.1"', texts["action.yml"], count=1)
    assert any(f.startswith("setup-uv steps pin different uv versions") for f in faults(texts))


def test_a_preset_without_the_action_pattern_cannot_read_action_yml() -> None:
    pats = [p for p in _annotation_manager_patterns() if "action" not in p.pattern]
    assert not any(p.search("action.yml") for p in pats)
