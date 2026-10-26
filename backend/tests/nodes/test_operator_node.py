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
