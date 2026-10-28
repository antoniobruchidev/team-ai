import pytest
from pydantic import BaseModel, ValidationError

from app.nodes.base import NodeType, Port
from app.nodes.registry import Registry


class EchoConfig(BaseModel):
    prefix: str = ""


class Echo(NodeType):
    family = "test"
    name = "echo"
    title = "Echo"
    description = "Echoes text"
    inputs = [Port("text", "text")]
    outputs = [Port("text", "text", required=False, many=True)]
    Config = EchoConfig
    ui = {"color": "#fff"}

    async def run(self, ctx, inputs, config):
        return {"text": config.prefix + inputs["text"]}


class SwitchConfig(BaseModel):
    labels: list[str]


class Switch(NodeType):
    family = "test"
    name = "switch"
    title = "Switch"
    inputs = [Port("in", "any")]
    Config = SwitchConfig

    def ports(self, config):
        return list(self.inputs), [Port(label, "any") for label in config.labels]

    async def run(self, ctx, inputs, config):
        return {}


def test_register_and_export_includes_schema_and_ports():
    reg = Registry()
    reg.register(Echo())
    assert reg.get("echo").title == "Echo"
    [item] = reg.export()
    assert item["name"] == "echo"
    assert item["family"] == "test"
    assert item["title"] == "Echo"
    assert item["description"] == "Echoes text"
    assert item["inputs"] == [{"name": "text", "type": "text", "required": True, "many": False}]
    assert item["outputs"] == [{"name": "text", "type": "text", "required": False, "many": True}]
    assert item["config_schema"] == EchoConfig.model_json_schema()
    assert item["ui"] == {"color": "#fff"}


def test_duplicate_name_raises():
    reg = Registry()
    reg.register(Echo())
    with pytest.raises(ValueError):
        reg.register(Echo())


def test_get_missing_raises_keyerror():
    with pytest.raises(KeyError):
        Registry().get("nope")


def test_ports_for_uses_override():
    reg = Registry()
    reg.register(Switch())
    ins, outs = reg.ports_for("switch", {"labels": ["a", "b"]})
    assert [p.name for p in ins] == ["in"]
    assert [p.name for p in outs] == ["a", "b"]


def test_parse_config_validation_error():
    reg = Registry()
    reg.register(Switch())
    with pytest.raises(ValidationError):
        reg.parse_config("switch", {"labels": "not-a-list"})
    with pytest.raises(ValidationError):
        reg.ports_for("switch", {})


def test_export_reports_accepts_tools():
    from app.nodes.builtin import register_builtin

    reg = Registry()
    register_builtin(reg)
    rows = {r["name"]: r for r in reg.export()}
    assert rows["llm_call"]["accepts_tools"] is True
    assert rows["goal"]["accepts_tools"] is False
