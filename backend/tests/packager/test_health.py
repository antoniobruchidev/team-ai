"""PackageHealth: a deployed package's failures and silences become incidents, each waking the
workflow's Operator and messaging the owner once."""

import asyncio

import pytest

from app.packager.health import PackageHealth
from app.store.runs import RunStore

START = 1_000_000.0


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


class Wake:
    def __init__(self) -> None:
        self.sent: list[tuple] = []

    async def mode(self, slug: str) -> str:
        return "monitor"

    async def enqueue(self, slug, run_id, port, iteration, value, mode) -> int:
        self.sent.append((slug, run_id, port, iteration, value, mode))
        return len(self.sent)


class Notify:
    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []

    async def __call__(self, slug: str, text: str) -> None:
        self.said.append((slug, text))


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def wake():
    return Wake()


@pytest.fixture
def notify():
    return Notify()


@pytest.fixture
async def health(store, wake, notify, clock):
    await store.package_instance_add("box-1", "flow", 3, clock())
    return PackageHealth(store, wake, notify, clock, started_at=clock())


def _beat(last_ok_at=None, interval_s=300, slug="flow", version=3):
    return {"kind": "heartbeat", "id": "hb-1", "at": START, "package": {"slug": slug, "version": version},
            "interval_s": interval_s, "last_ok_at": last_ok_at}


def _failure(error="boom", node="fetch"):
    return {"kind": "failure", "id": "f-1", "at": START, "run_id": "r1", "node": node, "error": error}


async def test_a_failure_wakes_and_notifies_once_per_incident(health, store, wake, notify, clock):
    await health.failure("box-1", _failure("x" * 500))
    clock.now += 10
    await health.failure("box-1", _failure("again"))
    assert wake.sent == [("flow", "", "package", None,
                          {"instance": "box-1", "event": "failure", "run_id": "r1", "node": "fetch",
                           "error": "x" * 500}, "monitor")]
    assert notify.said == [("flow", "package box-1 (v3): fetch failed: " + "x" * 199 + "…")]
    row = await store.package_instance_get("box-1")
    assert row["state"] == "failing" and row["failures"] == 2 and row["incident_at"] == START


TRACEBACK = """python_code-8cc43e: Traceback (most recent call last):
  File "<string>", line 149, in <module>
    exec(compile(payload["code"], "<node code>", "exec"), ns)
  File "<node code>", line 2, in <module>
RuntimeError: Mark seen: deliberate failure

"""


async def test_the_bot_message_carries_a_tracebacks_last_line(health, notify, wake):
    await health.failure("box-1", _failure(TRACEBACK, node="python_code-8cc43e"))
    assert notify.said == [("flow", "package box-1 (v3): python_code-8cc43e failed: "
                                    "RuntimeError: Mark seen: deliberate failure")]
    assert wake.sent[0][4]["error"] == TRACEBACK  # the Operator still gets all of it


async def test_the_bot_message_puts_a_plain_error_on_one_line(health, notify):
    await health.failure("box-1", _failure("the service\n  answered 503"))
    assert notify.said == [("flow", "package box-1 (v3): fetch failed: the service answered 503")]


async def test_recovery_closes_the_incident_silently(health, store, wake, notify, clock):
    await health.failure("box-1", _failure())
    clock.now += 60
    await health.heartbeat("box-1", _beat(last_ok_at=START - 5))  # no good post since the failure
    assert (await store.package_instance_get("box-1"))["state"] == "failing"
    await health.heartbeat("box-1", _beat(last_ok_at=START + 30))
    assert (await store.package_instance_get("box-1"))["state"] == "ok"
    assert len(wake.sent) == 1 and len(notify.said) == 1
    await health.failure("box-1", _failure("second"))  # a new incident is told again
    assert len(wake.sent) == 2 and len(notify.said) == 2
    assert (await store.package_instance_get("box-1"))["failures"] == 1


async def test_silence_after_three_intervals_then_back(health, store, wake, notify, clock):
    await health.heartbeat("box-1", _beat(interval_s=60))
    clock.now += 180
    await health.tick()
    assert wake.sent == [] and notify.said == []  # exactly three intervals: not yet
    clock.now += 1
    await health.tick()
    clock.now += 600
    await health.tick()  # already silent: not told twice
    assert [s[4] for s in wake.sent] == [{"instance": "box-1", "event": "silent"}]
    assert notify.said == [("flow", "package box-1 (v3) is silent: no heartbeat for 3 min")]
    assert (await store.package_instance_get("box-1"))["state"] == "silent"
    await health.heartbeat("box-1", _beat(interval_s=60))
    assert [s[4] for s in wake.sent][1:] == [{"instance": "box-1", "event": "back"}]
    assert notify.said[1:] == [("flow", "package box-1 (v3) is back")]
    assert (await store.package_instance_get("box-1"))["state"] == "ok"
    await health.heartbeat("box-1", _beat(interval_s=60))
    assert len(wake.sent) == 2 and len(notify.said) == 2


async def test_no_instance_is_silent_inside_the_start_grace(store, wake, notify, clock):
    await store.package_instance_add("box-1", "flow", 3, clock())
    await store.package_instance_update("box-1", last_beat_at=clock() - 3600, interval_s=60)
    health = PackageHealth(store, wake, notify, clock, started_at=clock())
    clock.now += 5
    await health.tick()
    assert wake.sent == [] and notify.said == []
    clock.now += 181  # three intervals since TeamAI started, with no beat
    await health.tick()
    assert notify.said == [("flow", "package box-1 (v3) is silent: no heartbeat for 63 min")]


async def test_a_heartbeat_from_another_package_is_refused(health, store):
    with pytest.raises(ValueError, match="this health post is from another package"):
        await health.heartbeat("box-1", _beat(version=4))
    with pytest.raises(ValueError, match="this health post is from another package"):
        await health.heartbeat("box-1", _beat(slug="other"))
    assert (await store.package_instance_get("box-1"))["last_beat_at"] is None


async def test_a_failure_from_another_package_is_refused(health, store, wake, notify):
    for package in ({"slug": "flow", "version": 4}, {"slug": "other", "version": 3}, "flow", None):
        with pytest.raises(ValueError, match="this health post is from another package"):
            await health.failure("box-1", {**_failure(), "package": package})
    row = await store.package_instance_get("box-1")
    assert row["state"] == "ok" and row["last_beat_at"] is None and wake.sent == [] and notify.said == []
    await health.failure("box-1", {**_failure(), "package": {"slug": "flow", "version": 3}})
    assert (await store.package_instance_get("box-1"))["state"] == "failing"


async def test_a_new_instance_is_not_silent_before_it_is_heard(health, store, wake, notify, clock):
    clock.now += 10 * 86400
    await health.tick()
    assert wake.sent == [] and notify.said == []
    assert (await store.package_instance_get("box-1"))["state"] == "ok"
    await health.heartbeat("box-1", _beat(interval_s=60))
    clock.now += 181
    await health.tick()
    assert notify.said == [("flow", "package box-1 (v3) is silent: no heartbeat for 3 min")]


async def test_only_the_newest_health_ids_are_kept_per_instance(store, monkeypatch):
    monkeypatch.setattr("app.store.runs.PACKAGE_HEALTH_IDS_KEEP", 2)
    for id in ("a", "b", "c"):
        assert await store.package_health_id_take("box-1", id) is True
    assert await store.package_health_id_take("box-2", "a") is True  # per instance
    assert await store.package_health_id_take("box-1", "c") is False
    assert await store.package_health_id_take("box-1", "a") is True  # forgotten: the oldest went first


async def _silence(health, clock, interval_s=60):
    clock.now += SILENT_AFTER(interval_s)
    await health.tick()


def SILENT_AFTER(interval_s):
    return 3 * interval_s + 1


async def test_a_failure_while_silent_is_the_only_notice(health, store, wake, notify, clock):
    await health.heartbeat("box-1", _beat(interval_s=60))
    await _silence(health, clock)
    assert [s[4]["event"] for s in wake.sent] == ["silent"]
    failed_at = clock() - 30  # the package's own time of the failure
    await health.failure("box-1", {**_failure(), "at": failed_at})
    row = await store.package_instance_get("box-1")
    assert row["state"] == "failing" and row["failures"] == 1 and row["incident_at"] == clock()
    assert row["incident_event_at"] == failed_at and row["last_beat_at"] == clock()
    await health.heartbeat("box-1", _beat(interval_s=60, last_ok_at=failed_at))  # no good run since
    assert [s[4]["event"] for s in wake.sent] == ["silent", "failure"]
    assert [t for _, t in notify.said][1:] == ["package box-1 (v3): fetch failed: boom"]
    assert (await store.package_instance_get("box-1"))["state"] == "failing"
    await health.heartbeat("box-1", _beat(interval_s=60, last_ok_at=failed_at + 1))
    assert (await store.package_instance_get("box-1"))["state"] == "ok"
    assert len(wake.sent) == 2 and len(notify.said) == 2


@pytest.mark.parametrize("last_ok_delta, after", [(0, "failing"), (1, "ok")])
async def test_back_from_a_silence_over_a_failure(health, store, wake, notify, clock, last_ok_delta, after):
    await health.failure("box-1", _failure())  # at START, the package's clock
    await store.package_instance_update("box-1", interval_s=60)
    await _silence(health, clock)
    assert (await store.package_instance_get("box-1"))["state"] == "silent"
    await health.heartbeat("box-1", _beat(interval_s=60, last_ok_at=START + last_ok_delta))
    assert (await store.package_instance_get("box-1"))["state"] == after
    assert [s[4]["event"] for s in wake.sent] == ["failure", "silent", "back"]
    assert notify.said[-1] == ("flow", "package box-1 (v3) is back")


async def test_node_and_run_id_are_one_bounded_line(health, wake, notify):
    await health.failure("box-1", {**_failure(), "node": "a\nb" + "n" * 300, "run_id": "r\r\n" + "x" * 300})
    value = wake.sent[0][4]
    assert value["node"] == ("a b" + "n" * 300)[:128] and value["run_id"] == ("r " + "x" * 300)[:128]
    assert "\n" not in notify.said[0][1].split(" failed: ")[0]


async def test_a_tick_racing_a_heartbeat_keeps_the_notices_in_order(health, store, wake, notify, clock):
    await health.heartbeat("box-1", _beat(interval_s=60))
    clock.now += SILENT_AFTER(60)
    await asyncio.gather(health.tick(), health.heartbeat("box-1", _beat(interval_s=60)))
    events = [s[4]["event"] for s in wake.sent]
    assert events in ([], ["silent", "back"])  # the beat first, or the silence then its end: never "back" first
    assert (await store.package_instance_get("box-1"))["state"] == "ok"
    assert len(notify.said) == len(events)


async def test_an_instance_table_without_incident_event_at_migrates(tmp_path, wake, notify, clock):
    import aiosqlite

    path = tmp_path / "old.sqlite"
    async with aiosqlite.connect(path) as db:  # the table as 15cbc38 made it
        await db.execute(
            "CREATE TABLE package_instances (name TEXT PRIMARY KEY, slug TEXT NOT NULL, version INTEGER NOT NULL,"
            " interval_s REAL NOT NULL, created_at REAL NOT NULL, last_beat_at REAL, last_ok_at REAL,"
            " state TEXT NOT NULL DEFAULT 'ok', incident_at REAL, failures INTEGER NOT NULL DEFAULT 0)")
        await db.execute("INSERT INTO package_instances (name, slug, version, interval_s, created_at)"
                         " VALUES ('box-1', 'flow', 3, 300, ?)", (START,))
        await db.commit()
    store = RunStore(path)
    await store.open()
    try:
        assert (await store.package_instance_get("box-1"))["incident_event_at"] is None
        health = PackageHealth(store, wake, notify, clock, started_at=clock())
        await health.failure("box-1", {**_failure(), "at": START - 7})
        row = await store.package_instance_get("box-1")
        assert row["state"] == "failing" and row["incident_event_at"] == START - 7
        assert len(notify.said) == 1
    finally:
        await store.close()


async def test_a_slow_notice_for_one_instance_does_not_hold_up_another(store, wake, clock):
    await store.package_instance_add("box-1", "flow", 3, clock())
    await store.package_instance_add("box-2", "flow", 3, clock())
    held = asyncio.Event()
    entered = asyncio.Event()

    async def notify(slug, text):
        if "box-1" in text:
            entered.set()
            await held.wait()  # a bot send that hangs

    health = PackageHealth(store, wake, notify, clock, started_at=clock())
    slow = asyncio.create_task(health.failure("box-1", _failure()))
    await asyncio.wait_for(entered.wait(), 1)
    await asyncio.wait_for(health.heartbeat("box-2", _beat()), 1)  # not behind box-1's lock
    assert (await store.package_instance_get("box-2"))["last_beat_at"] == clock()
    assert not slow.done()
    held.set()
    await slow
