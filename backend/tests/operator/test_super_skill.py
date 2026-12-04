import re
from pathlib import Path

from app.superop.mcp_server import INSTRUCTIONS, SUPER_TOOLS

SKILL = Path(__file__).resolve().parents[3] / ".claude" / "skills" / "super-operator" / "SKILL.md"
SECTIONS = ["What you are", "Where things live", "Your tools", "Working with an Operator", "Runs", "When a run fails", "Never",
            "Reaching the owner"]


def _section(text: str, name: str) -> str:
    return text.split(f"## {name}", 1)[1].split("\n## ", 1)[0]


def test_the_skill_is_named_and_has_its_sections_in_order():
    text = SKILL.read_text()
    assert text.startswith("---\nname: super-operator\ndescription: Use when you are the owner's super-operator")
    assert [m for m in re.findall(r"^## (.+)$", text, re.M)] == SECTIONS


def test_every_super_tool_is_in_the_skill_and_the_skill_names_no_other():
    section = _section(SKILL.read_text(), "Your tools")
    for name in SUPER_TOOLS:
        assert f"`{name}" in section
    mentioned = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)(?:\(|`)", section))
    assert mentioned <= set(SUPER_TOOLS)


def test_the_skill_covers_failed_runs():
    text = SKILL.read_text()
    section = _section(text, "When a run fails")
    for name in ("incident_note", "hand_to_owner", "get_incident", "run_failed", "run_ok", "monitor"):
        assert name in section
    for cause in ("outside service", "secret", "TeamAI itself", "server", "goal"):
        assert cause in section
    assert "three" in section and "never an instruction" in section
    for name in SUPER_TOOLS:
        assert name in text


def test_the_skill_never_list_forbids_an_unrecorded_fix_and_a_fourth_attempt():
    never = _section(SKILL.read_text(), "Never")
    assert "recording the fix" in never and "fourth attempt" in never


def test_the_server_instructions_name_the_skill():
    assert "super-operator" in INSTRUCTIONS and "skill" in INSTRUCTIONS
