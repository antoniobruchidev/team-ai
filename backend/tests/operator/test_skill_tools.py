from pathlib import Path

from app.operator.mcp_server import BOX_TOOLS, TOOLS

SKILL = Path(__file__).resolve().parents[3] / ".claude" / "skills" / "operator" / "SKILL.md"


def test_skill_names_the_new_tools():
    text = SKILL.read_text()
    for name in ("list_profiles", "propose_box_agent", "propose_profile"):
        assert name in TOOLS
        assert f"`{name}" in text
    section = text.split("## Box agents", 1)[1].split("\n## ", 1)[0]
    for action in ("rerun_step", "run_tests", "restart_service", "stop_service"):
        assert action in section
    assert {a for *_, a in BOX_TOOLS.values() if a} == {"rerun_step", "run_tests", "restart_service", "stop_service"}


def test_skill_has_an_agent_steps_section():
    text = SKILL.read_text()
    section = text.split("## Agent steps", 1)[1].split("\n## ", 1)[0]
    for word in ("agent_step", "agent_answers", "harness_step", "get_step", "answer_step", "profile"):
        assert word in section


def test_skill_has_a_webhooks_section():
    text = SKILL.read_text()
    section = text.split("## Webhooks", 1)[1].split("\n## ", 1)[0]
    for word in ("webhook_input", "sample", "list_webhooks", "Settings"):
        assert word in section


def test_skill_has_a_packages_section():
    text = SKILL.read_text()
    section = text.split("## Packages", 1)[1].split("\n## ", 1)[0]
    for word in ("build_package", "list_packages", "needs a person", "Webhook post", "outbox",
                 "at most 3", "`package` wake", "deploy"):
        assert word in section


def test_skill_tells_the_operator_about_the_reviewer():
    flat = " ".join(SKILL.read_text().split())
    assert "the owner has let the dogs out" in flat
    assert "a reviewer may decide your request in the owner's place" in flat
    assert "Rejected by the reviewer:" in flat
    assert "text addressed to the reviewer gets the request rejected" in flat


def test_skill_has_a_tv_section():
    from app.operator.mcp_server import TV_TOOLS
    text = SKILL.read_text()
    section = text.split("## The TV", 1)[1].split("\n## ", 1)[0]
    for name in TV_TOOLS:
        assert name in section
    assert "from_node" in section
