"""Every setup-uv step downloads uv from GitHub Releases, never the Astral mirror (v1.70.0).

THE CASE: a consumer's pr-autoupdate pass 46349660068 (2026-11-30 03:52:58Z) hung 6 min in setup-uv
on `releases.astral.sh` until its request timeout, then the retry straight from GitHub took 26 s.
That pass advances the PR queue, so the merged head's successor waited. A composite action step
takes no `timeout-minutes`, so the hop is dropped everywhere ci-kit installs uv.
"""
from __future__ import annotations

import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILES = [ROOT / "action.yml", *sorted((ROOT / ".github" / "workflows").glob("*.yml"))]


def _steps(doc: dict) -> list[dict]:
    out = list(((doc.get("runs") or {}).get("steps")) or [])
    for job in (doc.get("jobs") or {}).values():
        out += job.get("steps") or []
    return out


def faults(docs: dict[str, dict]) -> list[str]:
    out = []
    for name, doc in docs.items():
        for s in _steps(doc):
            if str(s.get("uses", "")).startswith("astral-sh/setup-uv@") and \
                    str((s.get("with") or {}).get("download-from-astral-mirror")).lower() != "false":
                out.append(f"{name}: setup-uv downloads from the Astral mirror")
    return out


def _docs() -> dict[str, dict]:
    return {f.name: yaml.safe_load(f.read_text(encoding="utf-8")) for f in FILES}


def test_no_setup_uv_uses_the_mirror() -> None:
    docs = _docs()
    assert sum(str(s.get("uses", "")).startswith("astral-sh/setup-uv@") for d in docs.values() for s in _steps(d)) >= 7
    assert faults(docs) == []


def test_a_step_on_the_default_mirror_fires() -> None:
    docs = _docs()
    step = next(s for s in _steps(docs["action.yml"]) if str(s.get("uses", "")).startswith("astral-sh/setup-uv@"))
    step["with"].pop("download-from-astral-mirror")
    assert faults(docs) == ["action.yml: setup-uv downloads from the Astral mirror"]
