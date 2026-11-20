from tests.operator.test_escalation import clock, esc, events, run_store, tg, wf_store  # noqa: F401 - fixtures


async def test_budget_buttons_and_text(esc, tg):
    await esc.open("flow", "Budget reached", "r1", kind="budget", ref=7, interval_s=3600)
    sent = tg.sent[0]
    assert sent["buttons"] == [("Keep running", "bud:a:7"), ("Stop run", "bud:r:7")]
    assert sent["text"].endswith("I will message again every hour until you tap Keep running or Stop run.")


async def test_budget_reminder_prefix(esc, tg, clock):
    await esc.open("flow", "Budget reached", "r1", kind="budget", ref=7, interval_s=3600)
    clock.t += 3600
    await esc.tick()
    assert tg.sent[1]["text"].endswith(
        "Reminder 2: I will message again every hour until you tap Keep running or Stop run.")


async def test_budget_interval_fixed(esc, tg, run_store, clock):
    id = await esc.open("flow", "Budget reached", "r1", kind="budget", ref=7, interval_s=3600)
    clock.t += 3600
    await esc.tick()
    assert len(tg.sent) == 2
    row = await run_store.esc_get(id)
    assert row["interval_s"] == 3600 and row["cap_s"] == 3600


async def test_budget_callback_routes(esc):
    calls = []

    async def decide(kind, ref, approved, page=None):
        calls.append((kind, ref, approved))
        return True

    esc.on_decision = decide
    assert await esc.on_callback("bud:r:7") == "Stopping the run"
    assert await esc.on_callback("bud:a:7") == "Keeping it running"
    assert calls == [("budget", 7, False), ("budget", 7, True)]

    async def decided(kind, ref, approved, page=None):
        return False

    esc.on_decision = decided
    assert await esc.on_callback("bud:r:7") == "Already decided"
