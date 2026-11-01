from types import SimpleNamespace

from app.nodes.builtin import register_builtin
from app.nodes.builtin.condition import Condition
from app.nodes.builtin.display import Display
from app.nodes.builtin.goal import Goal
from app.nodes.builtin.human_input import HumanInput
from app.nodes.builtin.loop import Loop
from app.nodes.builtin.text import Text
from app.nodes.registry import Registry

GOAL = {"objective": "write haiku", "criteria": [], "context": ""}


def make_ctx(iteration=1, answer="yes"):
    asked = []

    async def wait_input(prompt, schema):
        asked.append((prompt, schema))
        return answer

    return SimpleNamespace(
        goal=GOAL, iteration=iteration, log=lambda *a, **k: None,
        chunk=lambda t: None, wait_input=wait_input, asked=asked,
    )


async def test_goal_outputs_dict():
    node = Goal()
    cfg = node.Config(objective="o", criteria=["a"], context="c")
    out = await node.run(make_ctx(), {"result": None}, cfg)
    assert out == {"goal": {"objective": "o", "criteria": ["a"], "context": "c"}}


async def test_text_renders_goal():
    node = Text()
    out = await node.run(make_ctx(), {}, node.Config(text="Do: {{ goal.objective }}"))
    assert out == {"text": "Do: write haiku"}


async def test_condition_emits_only_true():
    node = Condition()
    out = await node.run(make_ctx(), {"value": 5}, node.Config(expression="value > 3"))
    assert out == {"true": 5}


async def test_condition_emits_only_false():
    node = Condition()
    out = await node.run(make_ctx(), {"value": 1}, node.Config(expression="value > 3"))
    assert out == {"false": 1}


async def test_loop_retries_then_done_by_until():
    node = Loop()
    cfg = node.Config(until="score >= 8")
    out = await node.run(
        make_ctx(1), {"value": "v", "score": 6, "critique": "meh"}, cfg
    )
    assert out == {"retry": "v", "feedback": "meh", "iteration": 1}
    out = await node.run(
        make_ctx(2), {"value": "v2", "score": 9, "critique": None}, cfg
    )
    assert out == {"done": "v2", "iteration": 2}


async def test_loop_retry_without_critique_gives_empty_feedback():
    node = Loop()
    out = await node.run(
        make_ctx(1), {"value": "v", "score": None, "critique": None}, node.Config()
    )
    assert out == {"retry": "v", "feedback": "", "iteration": 1}


async def test_loop_done_at_max():
    node = Loop()
    out = await node.run(
        make_ctx(3), {"value": "v", "score": 0, "critique": "x"}, node.Config(max=3)
    )
    assert out == {"done": "v", "iteration": 3}


async def test_human_input_awaits_ctx():
    node = HumanInput()
    ctx = make_ctx(answer="yes")
    cfg = node.Config(prompt="Approve {{ context }} for {{ goal.objective }}?", input_type="boolean")
    out = await node.run(ctx, {"context": "draft"}, cfg)
    assert out == {"value": "yes"}
    assert ctx.asked == [("Approve draft for write haiku?", {"type": "boolean"})]


async def test_human_input_schemas():
    node = HumanInput()
    for kind, schema in [("text", {"type": "string"}), ("json", {"type": "object"})]:
        ctx = make_ctx()
        await node.run(ctx, {"context": None}, node.Config(prompt="p", input_type=kind))
        assert ctx.asked[0][1] == schema


def test_register_builtin_registers_all_names():
    reg = Registry()
    register_builtin(reg)
    names = {item["name"] for item in reg.export()}
    assert {"goal", "text", "condition", "loop", "human_input"} <= names


async def test_loop_done_at_max_even_if_until_errors():
    node = Loop()
    out = await node.run(
        make_ctx(3), {"value": "v", "score": None, "critique": None},
        node.Config(until="score >= 8", max=3),
    )
    assert out == {"done": "v", "iteration": 3}


async def test_display_records_its_input_and_outputs_nothing():
    node = Display()
    assert await node.run(make_ctx(), {"markdown": "# hi"}, node.Config()) == {}


async def test_display_with_buttons_waits_for_a_click_and_emits_it():
    node = Display()
    ctx = make_ctx(answer="next")
    out = await node.run(ctx, {"markdown": "# s1"}, node.Config(buttons=["previous", "next"]))
    assert out == {"action": "next"}
    assert ctx.asked == [("# s1", {"type": "string", "enum": ["previous", "next"]})]


async def test_display_with_buttons_and_a_clip_still_waits_and_emits_the_click():
    node = Display()
    assert [(p.name, p.type, p.required) for p in node.inputs if p.name == "clip"] == [("clip", "json", False)]
    ctx = make_ctx(answer="next")
    clip = {"storage": "clips", "path": "017-a.mp4"}
    out = await node.run(ctx, {"markdown": "# s1", "clip": clip}, node.Config(buttons=["previous", "next"]))
    assert out == {"action": "next"}
    assert ctx.asked == [("# s1", {"type": "string", "enum": ["previous", "next"]})]
