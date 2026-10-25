import pytest

from app.nodes.base import NodeError
from app.nodes.expressions import eval_expr
from app.templating import render


def test_render_missing_var_is_empty():
    assert render("a{{ nope }}b", {}) == "ab"


def test_render_goal_fields():
    goal = {"objective": "ship it", "criteria": ["fast"]}
    assert render("{{ goal.objective }}: {{ goal.criteria[0] }}", {"goal": goal}) == "ship it: fast"


def test_render_syntax_error():
    with pytest.raises(NodeError, match="template error"):
        render("{{ unclosed", {})


def test_eval_expr_score_compare():
    assert eval_expr("score >= 8", {"score": 9}) is True
    assert eval_expr("score >= 8", {"score": 6}) is False


def test_eval_expr_has_no_import_builtin():
    """Proves __import__ is absent from builtins, not that the sandbox is escape-proof."""
    with pytest.raises(NodeError, match="expression error"):
        eval_expr("__import__('os')", {})


def test_eval_expr_variable_cannot_override_builtins_whitelist():
    with pytest.raises(NodeError, match="expression error"):
        eval_expr("__import__('os')", {"__builtins__": __builtins__})


def test_eval_expr_undefined_name():
    with pytest.raises(NodeError):
        eval_expr("nope + 1", {})


def test_render_runtime_error_is_node_error():
    with pytest.raises(NodeError, match="template error"):
        render("{{ 1 + 'a' }}", {})


def test_eval_expr_variables_visible_in_comprehension():
    assert eval_expr("any(x > score for x in value)", {"value": [1, 9], "score": 5}) is True
