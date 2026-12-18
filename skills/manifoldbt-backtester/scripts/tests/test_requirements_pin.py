"""The engine dependency must stay pinned to the audited release."""

from pathlib import Path

REQUIREMENTS = Path(__file__).resolve().parents[2] / "requirements.txt"
AUDITED_VERSION = "0.36.1"


def _requirement_lines():
    for raw in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            yield line


def test_manifoldbt_is_pinned_to_audited_release():
    lines = [line for line in _requirement_lines() if line.startswith("manifoldbt")]
    assert lines == [f"manifoldbt=={AUDITED_VERSION}"]


def test_skill_md_install_command_matches_pin():
    skill_md = REQUIREMENTS.parent / "SKILL.md"
    assert f"pip install manifoldbt=={AUDITED_VERSION}" in skill_md.read_text(encoding="utf-8")
