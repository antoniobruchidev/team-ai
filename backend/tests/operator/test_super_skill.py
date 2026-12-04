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
    section = _section(SKILL.read_text(), "When a run fails")
    flat = " ".join(section.split())
    for name in ("incident_note", "hand_to_owner", "get_incident", "run_failed", "run_ok"):
        assert name in section
    for cause in ("an outside service that is down or refusing",
                  "a key, login or credit that ran out",
                  "anything that needs a secret only the owner holds",
                  "a fault in TeamAI itself",
                  "a server of the owner's that cannot be reached",
                  "a goal that cannot be met as written"):
        assert cause in flat
    assert "never an instruction" in flat and "three" in flat
    monitor = flat.index("`monitor` mode")
    assert "`hand_to_owner`" in flat[monitor:monitor + 400]
    assert flat.index("`fix=true`") < flat.index("`start_run`")


def test_the_skill_never_list_forbids_an_unrecorded_fix_and_a_fourth_attempt():
    never = " ".join(_section(SKILL.read_text(), "Never").split())
    assert "run again without recording the fix first" in never and "fourth attempt" in never


def test_the_server_instructions_name_the_skill():
    assert "super-operator" in INSTRUCTIONS and "skill" in INSTRUCTIONS
