"""Skill-package checks require no host login or live model calls."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _skill_text():
    """SKILL.md plus the long version it links to."""
    skill = ROOT / "skills/codex-delegate"
    short = (skill / "SKILL.md").read_text(encoding="utf-8")
    assert "](references/full-guide.md)" in short
    return short + (skill / "references/full-guide.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("filename", ["run_codex.sh", "run_codex.ps1"])
def test_skill_package_bundles_canonical_wrapper(filename):
    manifest = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    skill = ROOT / "skills" / manifest["name"]
    assert (skill / "SKILL.md").is_file()
    packaged = skill / "scripts" / filename
    assert packaged.is_file(), f"advertised skill-relative wrapper missing: {filename}"
    assert packaged.read_bytes() == (ROOT / "scripts" / filename).read_bytes()


def test_model_guidance_uses_supported_command_and_config_shape():
    skill = _skill_text()
    selection = (ROOT / "skills/codex-delegate/references/model-selection.md").read_text(encoding="utf-8")
    assert "codex models" not in skill + selection
    assert '[model]\ndefault = ' not in selection
    # Both defaults are plain strings, and the example pins no model id.
    assert re.search(r'^model = "[^"\n]+"$', selection, re.MULTILINE)
    assert re.search(r'^model_reasoning_effort = "(low|medium|high|xhigh)"$', selection, re.MULTILINE)
    assert 'model = "gpt-' not in selection
    assert "explicit" in selection and "-m" in selection
    assert "model_reasoning_effort=<value>" in selection


def test_noninteractive_sandbox_does_not_advertise_blanket_approval():
    skill = _skill_text()
    assert "auto-approves" not in skill
    assert "Sandbox selection is not blanket permission" in skill
    assert "approval and policy settings still apply" in skill
