import pytest

from app.nodes.base import NodeError
from app.nodes.subprocess_runner import run_python


async def _run(code, *, on_spend, secrets=None):
    logs: list[str] = []
    try:
        out = await run_python(code, {}, ["out"], 10, on_log=logs.append, cancelled=lambda: False,
                               on_spend=on_spend, secrets=secrets)
    except NodeError as exc:
        out = exc
    return out, logs


async def test_spend_reported_as_it_arrives_even_before_a_crash():
    seen = []
    out, _ = await _run("spend('render-farm', 50)\nspend('render-farm', 2.5)\nraise RuntimeError('boom')",
                        on_spend=lambda s, q: seen.append((s, q)))
    assert isinstance(out, NodeError) and "boom" in str(out)
    assert seen == [("render-farm", 50), ("render-farm", 2.5)]


async def test_only_service_and_quantity_are_read():
    seen = []
    code = ("import json, sys\n"
            "sys.__stdout__.write('SPEND ' + json.dumps({'service': 'a', 'quantity': 1, 'cost': 99}) + '\\n')\n"
            "sys.__stdout__.flush()\nout = 1")
    out, _ = await _run(code, on_spend=lambda *a: seen.append(a))
    assert out == {"out": 1}
    assert seen == [("a", 1)]


async def test_malformed_spend_line_logged():
    seen = []
    code = ("import sys\n"
            "for line in ('SPEND not json', 'SPEND {\"quantity\": 1}', 'SPEND {\"service\": 5}', 'SPEND [1]'):\n"
            "    sys.__stdout__.write(line + '\\n')\n"
            "sys.__stdout__.flush()\nout = 1")
    out, logs = await _run(code, on_spend=lambda *a: seen.append(a))
    assert out == {"out": 1}
    assert seen == []
    assert logs == ["spend refused: malformed SPEND line"] * 4


async def test_service_name_masked_before_it_is_reported():
    seen = []
    out, _ = await _run("spend(secrets['K'] + '-x', 1)\nout = 1", on_spend=lambda *a: seen.append(a),
                        secrets={"K": "sekret-value"})
    assert seen == [("***-x", 1)]


async def test_no_spend_without_a_listener():
    out, _ = await _run("out = 'spend' in globals()", on_spend=None)
    assert out == {"out": False}


@pytest.mark.parametrize("value, expected", [("True", True), ("'5'", "5"), ("None", None)])
async def test_quantity_passed_through_unchecked(value, expected):
    seen = []
    await _run(f"spend('a', {value})\nout = 1", on_spend=lambda *a: seen.append(a))
    assert seen == [("a", expected)]


async def test_malformed_spend_line_goes_to_on_warn_when_given():
    logs, warns = [], []
    await run_python("import sys\nsys.__stdout__.write('SPEND nope\\n')\nsys.__stdout__.flush()\nout = 1",
                     {}, ["out"], 10, on_log=logs.append, cancelled=lambda: False,
                     on_spend=lambda *a: None, on_warn=warns.append)
    assert warns == ["spend refused: malformed SPEND line"] and logs == []
