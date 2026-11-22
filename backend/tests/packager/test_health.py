"""PackageHealth: a deployed package's failures and silences become incidents, each waking the
workflow's Operator and messaging the owner once."""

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
    assert notify.said == [("flow", "package box-1 (v3): fetch failed: " + "x" * 200)]
    row = await store.package_instance_get("box-1")
    assert row["state"] == "failing" and row["failures"] == 2 and row["incident_at"] == START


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
    with pytest.raises(ValueError, match="this heartbeat is from another package"):
        await health.heartbeat("box-1", _beat(version=4))
    with pytest.raises(ValueError, match="this heartbeat is from another package"):
        await health.heartbeat("box-1", _beat(slug="other"))
    assert (await store.package_instance_get("box-1"))["last_beat_at"] is None


async def test_only_the_newest_health_ids_are_kept_per_instance(store, monkeypatch):
    monkeypatch.setattr("app.store.runs.PACKAGE_HEALTH_IDS_KEEP", 2)
    for id in ("a", "b", "c"):
        assert await store.package_health_id_take("box-1", id) is True
    assert await store.package_health_id_take("box-2", "a") is True  # per instance
    assert await store.package_health_id_take("box-1", "c") is False
    assert await store.package_health_id_take("box-1", "a") is True  # forgotten: the oldest went first
