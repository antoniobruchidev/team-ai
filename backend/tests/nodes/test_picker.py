import pytest

from app.nodes.base import NodeError
from app.nodes.builtin.picker import Picker
from tests.nodes.test_basic_nodes import make_ctx


async def test_emits_the_original_value_of_the_clicked_choice():
    node = Picker()
    choices = [
        {"value": {"id": "t1", "port": 8188}, "label": "ComfyUI", "details": "img:a"},
        {"value": 7, "label": "ComfyUI"},  # duplicate label, distinct value
    ]
    ctx = make_ctx(answer="1")
    out = await node.run(ctx, {"choices": choices}, node.Config())
    assert out == {"value": 7}
    _, schema = ctx.asked[0]
    assert schema["enum"] == ["0", "1"]
    assert [c["label"] for c in schema["x-choices"]] == ["ComfyUI", "ComfyUI"]
    assert "value" not in schema["x-choices"][0]


async def test_answer_outside_the_options_fails():
    node = Picker()
    with pytest.raises(NodeError):
        await node.run(make_ctx(answer="5"), {"choices": [{"value": 1, "label": "a"}]}, node.Config())


async def test_empty_list_fails_without_waiting():
    node = Picker()
    ctx = make_ctx()
    with pytest.raises(NodeError, match="empty"):
        await node.run(ctx, {"choices": []}, node.Config())
    assert ctx.asked == []


@pytest.mark.parametrize("bad", [None, "x", [1], [{"label": "a"}], [{"value": 1}], [{"value": 1, "label": " "}]])
async def test_malformed_choices_fail(bad):
    node = Picker()
    with pytest.raises(NodeError):
        await node.run(make_ctx(), {"choices": bad}, node.Config())
