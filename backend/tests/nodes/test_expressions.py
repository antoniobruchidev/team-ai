import pytest

from app.nodes.base import NodeError
from app.nodes.expressions import check_expr, eval_expr


def test_allowed():
    assert eval_expr("score >= 8", {"score": 9}) is True
    assert eval_expr("value['a'] + 1", {"value": {"a": 1}}) == 2
    assert eval_expr("value.get('a', 0)", {"value": {}}) == 0
    assert eval_expr("len(value) > 2 and 'x' in value", {"value": "xyz"}) is True
    assert eval_expr("max(1, 2)", {}) == 2
    assert eval_expr("1 < 2 < 3", {}) is True
    assert eval_expr("not (3 // 2 == 1) or -2 + 7 % 4 == 1", {}) is True
    assert eval_expr("any([1, 0])", {}) is True
    assert eval_expr("[1, 2][0] + (3,)[0] + {'k': 4}['k']", {}) == 8
    assert eval_expr("'a' not in 'bcd'", {}) is True
    assert eval_expr("value[1:3]", {"value": "abcd"}) == "bc"


@pytest.mark.parametrize(
    "expr",
    [
        "9**9",
        "9**9**9**9",
        "().__class__",
        "value.upper()",
        "__import__('os')",
        "[x for x in value]",
        "lambda: 1",
        "'x' * 100001",
        "10**101",
        "f'{value}'",
        "(a := 1)",
        "[*value]",
        "value.get.__self__",
        "str.join('', [])",
        "{**value}",
        "value[::2]",
        "len(value)(1)",
        "1 if value else 2",
        "int('9' * 101)",
        "str(10**100 * 10**100)",
        "[0] * 100001",
        "'x' * 10**6",
        "(1, 2) * 100001",
    ],
)
def test_refused(expr):
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr(expr, {"value": {"a": 1}})


def test_product_past_cap_refused():
    expr = "*".join(["10000000000"] * 11)
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr(expr, {})
    assert eval_expr("*".join(["10000000000"] * 10), {}) == 10**100


def test_growth_checked_after_each_op():
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("a + a", {"a": "x" * 60000})
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("a + a", {"a": [0] * 60000})


def test_get_only_on_dicts():
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("value.get(0)", {"value": [1]})


def test_source_cap():
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("1 + " * 1000 + "1", {})
    assert eval_expr("1" + " " * 1990, {}) == 1


def test_unknown_name():
    with pytest.raises(NodeError) as e:
        eval_expr("nope > 1", {})
    assert str(e.value) == "expression error: unknown name nope"


def test_variables_cannot_shadow_functions_or_dunders():
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("__builtins__", {"__builtins__": {}})


def test_division_by_zero_is_expression_error():
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("1 / 0", {})


def test_check_expr():
    assert check_expr("score >= 8") is None
    assert check_expr("nope > 1") is None  # names are checked at run time
    assert check_expr("().__class__").startswith("expression error:")
    assert check_expr("1 +").startswith("expression error:")
    assert check_expr("9**9").startswith("expression error:")
    assert check_expr("1" * 2001).startswith("expression error:")


def test_deep_nesting_is_an_expression_error():
    for expr in ("-" * 1500 + "1", "(" * 900 + "1" + ")" * 900, "[" * 900 + "]" * 900):
        with pytest.raises(NodeError, match=r"^expression error:"):
            eval_expr(expr, {})


def test_string_format_refused():
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("'%1000000d' % 1", {})
