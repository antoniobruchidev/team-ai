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


import time


def _fast_refusal(expr, variables=None):
    start = time.monotonic()
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr(expr, variables or {})
    assert time.monotonic() - start < 1


@pytest.mark.parametrize(
    "expr",
    [
        "round(5, -10**9)",
        "round(5, ndigits=-100000000)",
        "round(1.5, 10**9)",
        "[[0]*100000]*100000",
        "str([[0]*1000]*1000)",
        "[[0]*1000, " * 120 + "0]" + "]" * 120,
        "[x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x, x]",
        "[x]*2",
        "[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]+[x]",
    ],
)
def test_resource_bombs_refused_fast(expr):
    _fast_refusal(expr, {"x": [0] * 2000})


def test_weight_sums_across_adds_and_slices():
    big = "[0]*60000"
    _fast_refusal(f"({big}) + ({big})")
    _fast_refusal(f"[{big}, {big}]")
    _fast_refusal(f"[({big})[:], ({big})[:]]")


def test_large_input_still_works():
    big = "x" * 1_000_000
    assert eval_expr("len(value) > 2", {"value": big}) is True
    assert eval_expr("len(value) > 2 and value[0] == 'x'", {"value": list(big)}) is True


def test_small_nesting_still_works():
    assert eval_expr("len([0]*10 + [1]) + len([[1, 2], [3]])", {}) == 13


def test_get_requires_exact_dict():
    from collections import OrderedDict

    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr("value.get('a')", {"value": OrderedDict(a=1)})


def test_check_expr_deep_nesting():
    for expr in ("-" * 1500 + "1", "(" * 90 + "1" + ")" * 90 + "+" + "-" * 200 + "1"):
        assert check_expr(expr).startswith("expression error:")
    assert "nested too deep" in check_expr("-" * 1000 + "1")
    assert check_expr("-" * 50 + "1") is None


@pytest.mark.parametrize(
    "expr",
    [
        "len(str(['a'*100000]*99999))",
        "str(('a'*100000,)*99999)",
        "str([x]*99999)",
        "[" + ", ".join(["x"] * 900) + "]",
        "str(['a'*1000]*99999)",
        "str([x, x, x])",
        "len([x, y]) + len([y] + [y] + [y])",
    ],
)
def test_strings_cannot_amplify_through_containers(expr):
    _fast_refusal(expr, {"x": "a" * 1_000_000, "y": ["b" * 60000]})


def test_strings_in_containers_within_cap_work():
    assert len(eval_expr("str(['abc']*3)", {})) == len("['abc', 'abc', 'abc']")
    assert eval_expr("len(['a'*1000]*50)", {}) == 50


def test_str_and_plus_on_large_input_string_work():
    big = "x" * 1_000_000
    assert len(eval_expr("str(value)", {"value": big})) == 1_000_000
    assert eval_expr("value + 'x'", {"value": "x" * 99_000}) == "x" * 99_001


def test_wide_integer_literals_refused():
    wide = "9" * 1960
    _fast_refusal(f"len(str([{wide}]*99999))")
    _fast_refusal("9" * 101)
    _fast_refusal("-" + "9" * 101)
    assert check_expr("9" * 101).startswith("expression error:")
    assert eval_expr("9" * 100, {}) == int("9" * 100)


def test_wide_input_ints_are_weighed_by_digits():
    _fast_refusal("str([x]*99999)", {"x": 10**1960})


def test_int_weight_decides_str_of_container():
    # each 10**99 weighs 110, so 1000 of them are over the cap and refused
    _fast_refusal("str([10**99]*1000)".replace("10**99", "9" * 99))
    assert len(eval_expr("str([" + "9" * 99 + "]*100)", {})) > 9900


@pytest.mark.parametrize("expr", ["str(['\\x00'*5000]*3)", "str(['\\\\'*6000]*20)", "str([\"'\"*9000]*20)"])
def test_escaped_characters_weigh_ten_each(expr):
    _fast_refusal(expr)


def test_escaped_strings_within_cap_work():
    assert len(eval_expr("str(['\\x00'*1000]*5)", {})) == 20020


def _refused_within(expr, variables, seconds):
    start = time.monotonic()
    with pytest.raises(NodeError, match=r"^expression error:"):
        eval_expr(expr, variables)
    assert time.monotonic() - start < seconds


@pytest.mark.parametrize(
    "expr",
    [
        "[" + ",".join(["v"] * 999) + "]",
        "(" + ",".join(["v"] * 999) + ")",
        "{" + ",".join(f"{i}:v" for i in range(300)) + "}",
        "(" + ",".join(["[w]"] * 499) + ")",
        "[" + ",".join(["v[1:]"] * 300) + "]",
    ],
    ids=["list", "tuple", "dict", "nested", "slices"],
)
@pytest.mark.parametrize("char", ["x", "\U0001F600"], ids=["ascii", "wide"])
def test_large_input_strings_are_not_rescanned_per_reference(expr, char):
    big = char * 10_000_000
    assert len(expr) <= 2000
    _refused_within(expr, {"v": big, "w": big[:99_998]}, 0.5)


def test_large_input_string_still_usable_after_weight_shortcut():
    big = "x" * 1_000_000
    assert len(eval_expr("str(value)", {"value": big})) == 1_000_000
    assert eval_expr("value + 'x'", {"value": "x" * 99_000}) == "x" * 99_001
    assert eval_expr("len([w, 1])", {"w": "y" * 99_000}) == 2


@pytest.mark.parametrize(
    "expr",
    [
        "[x]*5000",
        "[-1.2345678901234567e-308]*5000",
        "[x, x]*2500",
        "[None]*20001",
        "[True]*20001",
        "str(y)",
    ],
)
def test_floats_bools_and_none_weigh_their_text(expr):
    # floats weigh 25 (repr is at most 24 characters), bools and None weigh 5
    _fast_refusal(expr, {"x": -1.2345678901234567e-308, "y": [-1.2345678901234567e-308] * 5000})


def test_floats_within_cap_work():
    assert len(eval_expr("[x]*3000", {"x": 0.1})) == 3000
    assert eval_expr("len(str([x]*3000))", {"x": -1.2345678901234567e-308}) == 3000 * 26
    assert eval_expr("len([None]*19000)", {}) == 19000


# Work budget: input-linear operations repeated by the expression text.

_TEN_M = 10_000_000


@pytest.fixture(scope="module")
def big_lists():
    big = [0] * _TEN_M
    return {"L": big, "M": list(big), "value": big, "value2": list(big)}


def _work_refused_within(expr, variables, seconds):
    start = time.monotonic()
    with pytest.raises(NodeError, match=r"^expression error: too much work \(limit \d+ steps\)$"):
        eval_expr(expr, variables)
    assert time.monotonic() - start < seconds


@pytest.mark.parametrize(
    "expr",
    [
        " or ".join(["max(L)"] * 199),
        "<1>".join(["max(L)"] * 199),
        " or ".join(["9 in L"] * 199),
        "==".join(["L", "M"] * 333),
    ],
    ids=["max-or", "max-chain", "in-or", "eq-chain"],
)
def test_input_linear_operations_repeated_by_text_are_refused(expr, big_lists):
    assert len(expr) <= 2000
    used = {k: v for k, v in big_lists.items() if k in ("L", "M") and k in expr}  # the budget counts every input
    _work_refused_within(expr, used, 0.5)


def test_single_passes_over_a_large_input_still_run(big_lists):
    assert eval_expr("max(value) > 3", big_lists) is False
    assert eval_expr("max(value) == 0", big_lists) is True
    assert eval_expr("9 in value", big_lists) is False
    assert eval_expr("0 in value", big_lists) is True
    assert eval_expr("value == value2", big_lists) is True
    assert eval_expr("max(value) < 1 and min(value) < 5", big_lists) is True


def test_budget_floor_is_a_million_steps():
    s = {"s": "x" * 400_000}
    assert eval_expr("'y' in s or 'z' in s", s) is False  # 800,000 steps
    with pytest.raises(NodeError, match=r"too much work \(limit 1000000 steps\)"):
        eval_expr("'y' in s or 'z' in s or 'q' in s", s)


def _work_variables():
    n = 600_000
    return {
        "L": [0] * n,
        "Z": [1] * n,
        "s": "x" * n,
        "t": "x" * n,
        "n": "1" * 90 + " " * (n - 90),
        # nested: the top level is short, the work is in the elements
        "N": [[0] * 3000 for _ in range(200)],
        "P": [[0] * 3000 for _ in range(200)],
        "d": {i: [0] * 1000 for i in range(600)},
        "e": {i: [0] * 1000 for i in range(600)},
        "S": ["y" * 3000 for _ in range(200)],
        "T": ["y" * 3000 for _ in range(200)],
        "R": [[0] * 30 for _ in range(1000)],  # repr about 91,000 characters
    }


@pytest.mark.parametrize(
    "expr, names, reps",
    [
        ("any(L)", "L", 3),
        ("all(Z)", "Z", 3),
        ("min(L) > 1", "L", 3),
        ("str(s) == t", "st", 3),
        ("s < t", "st", 3),
        ("'q' in s", "s", 3),
        ("float(n) > 1", "n", 3),
        ("int(n) > 1", "n", 3),
        ("N == P", "NP", 3),
        ("[1, 2] in N", "N", 3),
        ("max(N) == 0", "N", 3),
        ("d == e", "de", 3),
        ("S == T", "ST", 3),
        ("'z' in S", "S", 3),
        ("str(R) == ''", "R", 120),
    ],
)
def test_every_input_linear_operation_is_charged(expr, names, reps):
    every = _work_variables()
    variables = {k: every[k] for k in names}
    once = eval_expr(expr, variables)  # one pass runs
    text = (" and " if once else " or ").join([expr] * reps)  # so every repetition runs
    assert len(text) <= 2000
    with pytest.raises(NodeError, match=r"too much work"):
        eval_expr(text, variables)


def test_dict_membership_is_not_charged_the_dict_size():
    d = {str(i): i for i in range(600_000)}
    expr = " and ".join(f"'{i}' in d" for i in range(100))
    assert eval_expr(expr, {"d": d}) is True
    assert eval_expr(" and ".join(["d['5'] == 5"] * 100), {"d": d}) is True


def test_nested_inputs_raise_the_budget_to_their_full_size():
    # top level 300,000 (budget 1M) but each record holds more: measured once, two passes fit
    records = [{"a": i, "b": [1, 2]} for i in range(300_000)]
    variables = {"value": records, "value2": [dict(r) for r in records]}
    assert eval_expr("value == value2", variables) is True
    with pytest.raises(NodeError, match=r"too much work"):
        eval_expr(" and ".join(["value == value2"] * 3), variables)


def test_self_referencing_input_is_refused_fast():
    loop = []
    loop.append(loop)
    _fast_refusal("loop == [1]", {"loop": loop})
    _fast_refusal("max(loop)", {"loop": loop})
