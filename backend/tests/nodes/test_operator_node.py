import pytest

from app.nodes.base import NodeError, Port
from app.nodes.builtin import register_builtin
from app.nodes.builtin.operator import Operator, OperatorConfig
from app.nodes.registry import Registry


def test_ports_come_from_config():
    cfg = OperatorConfig(inputs=["a", "b"], outputs=["x"])
    ins, outs = Operator().ports(cfg)
    assert ins == [Port("a", "any", required=False), Port("b", "any", required=False)]
    assert outs == [Port("x", "any")]


def test_defaults():
    cfg = OperatorConfig()
    assert (cfg.inputs, cfg.outputs, cfg.wake_on_run_end) == ([], [], True)
    assert Operator().ports(cfg) == ([], [])


async def test_run_raises():
    with pytest.raises(NodeError, match="driven by the engine"):
        await Operator().run(None, {}, OperatorConfig())


def test_registry_export_contains_operator():
    reg = Registry()
    register_builtin(reg)
    item = next(i for i in reg.export() if i["name"] == "operator")
    assert item["family"] == "operator"
    assert item["title"] == "Operator"
    assert item["ui"] == {"color": "#e06c9f"}


def test_help_text_names_restart_behaviour():
    assert "Restarting the backend stops the operator; Start resumes it." in Operator.description


@pytest.mark.parametrize("name", ["guard", "telegram", "waiting_input", "run_end", "proposal", "ticket"])
def test_reserved_wake_port_names_are_rejected_as_inputs(name):
    with pytest.raises(ValueError, match="reserved"):
        OperatorConfig(inputs=["ok", name])


def test_graph_with_a_reserved_operator_input_has_an_invalid_config_issue():
    from app.engine.graph import Node, Workflow, validate

    reg = Registry()
    register_builtin(reg)
    wf = Workflow(name="W", slug="w", nodes=[Node(id="op", type="operator", config={"inputs": ["telegram"]})], edges=[])
    _, issues = validate(wf, reg)
    assert any(i.node_id == "op" and i.message.startswith("invalid config") for i in issues)


@pytest.mark.parametrize("kw", [
    {"escalation_interval_s": 0}, {"escalation_cap_s": 0}, {"escalation_interval_s": -5},
    {"escalation_interval_s": 600, "escalation_cap_s": 300},
])
def test_escalation_timing_is_validated(kw):
    with pytest.raises(ValueError):
        OperatorConfig(**kw)


def test_escalation_timing_defaults_and_equal_cap():
    cfg = OperatorConfig()
    assert (cfg.escalation_interval_s, cfg.escalation_cap_s) == (300, 1800)
    OperatorConfig(escalation_interval_s=60, escalation_cap_s=60)
