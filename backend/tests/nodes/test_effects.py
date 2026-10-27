import pytest
from pydantic import ValidationError

from app.nodes.base import NodeType
from app.nodes.builtin import register_builtin
from app.nodes.builtin.python_code import PythonCode, PythonCodeConfig
from app.nodes.registry import Registry


def test_python_node_effect_defaults_to_read_and_is_a_setting():
    node = PythonCode()
    assert node.effect(PythonCodeConfig()) == "read"
    assert node.effect(PythonCodeConfig(effect="write")) == "write"
    with pytest.raises(ValidationError):
        PythonCodeConfig(effect="delete")
    registry = Registry()
    register_builtin(registry)
    assert registry.get("python_code").effect(registry.parse_config("python_code", {"effect": "write"})) == "write"
    assert "effect" in PythonCodeConfig.model_json_schema()["properties"]


def test_other_nodes_default_to_read():
    registry = Registry()
    register_builtin(registry)
    for node_type in registry.all():
        if not isinstance(node_type, PythonCode):
            assert NodeType.effect(node_type, node_type.Config.model_construct()) == "read"


def test_effect_is_part_of_the_approved_code_text():
    node = PythonCode()
    read = node.code_texts(PythonCodeConfig(code="x = 1"))
    write = node.code_texts(PythonCodeConfig(code="x = 1", effect="write"))
    assert read == ["effect:read\nx = 1"]
    assert write == ["effect:write\nx = 1"]
