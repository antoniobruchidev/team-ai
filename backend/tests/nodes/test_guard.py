import pytest
from pydantic import ValidationError

from app.nodes.base import Port
from app.nodes.builtin import guard
from app.nodes.builtin.guard import Guard, GuardConfig, GuardRule


class FakeCtx:
    goal = None

    def __init__(self):
        self.state: dict = {}
        self.events: list[tuple[str, dict]] = []
        self.stopped: str | None = None
        self.logs: list[tuple[str, str]] = []

    def run_state(self):
        return self.state

    async def event(self, type_, payload):
        self.events.append((type_, payload))

    def stop_run(self, reason):
        self.stopped = reason

    def log(self, msg, level="info"):
        self.logs.append((level, msg))


@pytest.fixture
def ctx():
    return FakeCtx()


def _at(monkeypatch, t):
    monkeypatch.setattr(guard, "clock", lambda: t)


async def test_rule_without_window_trips_and_stops(ctx):
    cfg = GuardConfig(inputs=["pnl"], rules=[GuardRule(expression="pnl <= -200", message="stop-loss")])
    assert await Guard().run(ctx, {"pnl": -250}, cfg) == {}
    [(kind, payload)] = ctx.events
    assert kind == "guard_tripped" and payload["rule"] == 0 and payload["message"] == "stop-loss"
    assert payload["expression"] == "pnl <= -200" and payload["values"] == {"pnl": -250}
    assert payload["count"] is None and payload["window_s"] is None
    assert ctx.stopped == "guard:stop-loss"


async def test_false_rule_does_nothing(ctx):
    cfg = GuardConfig(inputs=["pnl"], rules=[GuardRule(expression="pnl <= -200", message="x")])
    await Guard().run(ctx, {"pnl": 5}, cfg)
    assert ctx.events == [] and ctx.stopped is None


async def test_three_hits_within_the_window_trip(ctx, monkeypatch):
    cfg = GuardConfig(inputs=["trade_result"], rules=[GuardRule(
        expression="trade_result < 0", message="3 losses in an hour", count=3, window_s=3600)])
    for t in (0, 100, 200):
        _at(monkeypatch, t)
        await Guard().run(ctx, {"trade_result": -5}, cfg)
    assert [e[0] for e in ctx.events] == ["guard_tripped"]
    assert ctx.events[0][1]["count"] == 3 and ctx.events[0][1]["window_s"] == 3600


async def test_hits_outside_the_window_are_forgotten(ctx, monkeypatch):
    cfg = GuardConfig(inputs=["trade_result"], rules=[GuardRule(
        expression="trade_result < 0", message="m", count=3, window_s=3600)])
    for t in (0, 4000, 4100):
        _at(monkeypatch, t)
        await Guard().run(ctx, {"trade_result": -5}, cfg)
    assert ctx.events == [] and ctx.stopped is None


async def test_missing_input_neither_trips_nor_raises(ctx):
    cfg = GuardConfig(inputs=["pnl", "trade_result"],
                      rules=[GuardRule(expression="pnl <= -200", message="x")])
    for _ in range(2):
        await Guard().run(ctx, {"trade_result": -1}, cfg)
    assert ctx.events == [] and ctx.stopped is None
    [(level, msg)] = ctx.logs  # warned once per rule per run
    assert level == "warning" and msg.startswith("rule 0 not evaluated: ")


async def test_none_compared_with_a_number_does_not_trip(ctx):
    cfg = GuardConfig(inputs=["pnl"], rules=[GuardRule(expression="pnl <= -200", message="x")])
    assert await Guard().run(ctx, {"pnl": None}, cfg) == {}
    assert ctx.events == [] and len(ctx.logs) == 1


async def test_trips_once_per_run(ctx):
    cfg = GuardConfig(inputs=["pnl"], rules=[GuardRule(expression="pnl < 0", message="x")])
    await Guard().run(ctx, {"pnl": -1}, cfg)
    await Guard().run(ctx, {"pnl": -2}, cfg)
    assert len(ctx.events) == 1


async def test_long_string_values_are_cut(ctx):
    cfg = GuardConfig(rules=[GuardRule(expression="len(value) > 1", message="x")])
    await Guard().run(ctx, {"value": "a" * 600}, cfg)
    assert ctx.events[0][1]["values"]["value"] == "a" * 500 + "…"


def test_ports_are_optional_any_inputs_and_no_outputs():
    ins, outs = Guard().ports(GuardConfig(inputs=["a", "b"]))
    assert ins == [Port("a", "any", required=False), Port("b", "any", required=False)]
    assert outs == []


def test_bad_expression_is_a_config_error():
    with pytest.raises(ValidationError):
        GuardConfig(rules=[{"expression": "pnl <=", "message": "x"}])


def test_window_needs_count():
    with pytest.raises(ValidationError):
        GuardRule(expression="True", message="x", window_s=10)
    with pytest.raises(ValidationError):
        GuardRule(expression="True", message="x", count=2)
    with pytest.raises(ValidationError):
        GuardRule(expression="True", message="x", count=0, window_s=10)
    with pytest.raises(ValidationError):
        GuardRule(expression="True", message="x", count=1, window_s=0)


async def test_string_compared_with_a_number_does_not_trip(ctx):
    cfg = GuardConfig(inputs=["pnl"], rules=[GuardRule(expression="pnl <= -200", message="x")])
    assert await Guard().run(ctx, {"pnl": "abc"}, cfg) == {}
    assert ctx.events == [] and ctx.stopped is None
    [(level, msg)] = ctx.logs
    assert level == "warning" and msg.startswith("rule 0 not evaluated: ")
