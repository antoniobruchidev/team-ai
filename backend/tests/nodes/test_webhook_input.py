from types import SimpleNamespace

from app.engine.boxes import GROUP_TYPE
from app.engine.graph import Node, Workflow
from app.nodes.builtin.webhook_input import WebhookInput, given_body, webhook_inputs

CTX = SimpleNamespace(goal={}, log=lambda *a, **k: None)


async def test_a_hand_run_outputs_the_sample():
    node = WebhookInput()
    out = await node.run(CTX, {}, node.Config(sample={"ip": "203.0.113.5"}))
    assert out == {"body": {"ip": "203.0.113.5"}}


async def test_the_default_sample_is_an_empty_object():
    node = WebhookInput()
    assert await node.run(CTX, {}, node.Config()) == {"body": {}}


async def test_given_body_outputs_the_body_not_the_sample():
    node = given_body({"a": 1})
    out = await node.run(CTX, {}, node.Config(sample={"ip": "203.0.113.5"}))
    assert out == {"body": {"a": 1}}
    assert node.name == "webhook_input"


def test_webhook_inputs_lists_top_level_nodes_only():
    inner = {"nodes": [{"id": "w2", "type": "webhook_input"}], "edges": []}
    wf = Workflow(name="W", slug="w", edges=[], nodes=[
        Node(id="w1", type="webhook_input"), Node(id="t", type="text", config={"text": "x"}),
        Node(id="g", type=GROUP_TYPE, config=inner)])
    assert webhook_inputs(wf) == ["w1"]
