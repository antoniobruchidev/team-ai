import re
from pathlib import Path

from app.superop.mcp_server import INSTRUCTIONS, SUPER_TOOLS

SKILL = Path(__file__).resolve().parents[3] / ".claude" / "skills" / "super-operator" / "SKILL.md"
SECTIONS = ["What you are", "Where things live", "Your tools", "Working with an Operator", "Runs", "Never",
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


def test_the_skill_does_not_describe_what_does_not_exist_yet():
    text = SKILL.read_text().lower()
    for word in ("dogs out", "incident", "failed run"):
        assert word not in text


def test_the_server_instructions_name_the_skill():
    assert "super-operator" in INSTRUCTIONS and "skill" in INSTRUCTIONS
