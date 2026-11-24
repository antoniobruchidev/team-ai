"""DeviceStore and PairCodes: the records behind device approval (spec Part 4)."""

import asyncio
import json
import stat

from app.devices import DeviceStore, PairCodes


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def _store(tmp_path, clock=None):
    return DeviceStore(tmp_path / "devices.json", clock=clock or Clock())


def test_a_new_device_is_pending_and_known_again_by_its_id(tmp_path):
    store = _store(tmp_path)
    device, status = store.seen(None, "PhoneBrowser/1.0", "owner@example.com")
    assert status == "pending" and len(device) >= 24
    assert store.seen(device, "PhoneBrowser/1.0", "owner@example.com") == (device, "pending")
    [row] = store.list()
    assert row["id"] == device and row["status"] == "pending"
    assert row["user_agent"] == "PhoneBrowser/1.0" and row["tailscale_login"] == "owner@example.com"
    assert set(row) >= {"id", "name", "status", "first_seen", "last_seen", "user_agent", "tailscale_login",
                        "returned_after_silence"}


def test_an_unknown_id_gets_a_fresh_one(tmp_path):
    store = _store(tmp_path)
    device, status = store.seen("made-up-by-the-client", "ua", None)
    assert status == "pending" and device != "made-up-by-the-client"


def test_allow_deny_and_forget_change_the_status(tmp_path):
    store = _store(tmp_path)
    device, _ = store.seen(None, "ua", None)
    store.allow(device, "Phone")
    assert store.seen(device, "ua", None) == (device, "allowed")
    assert store.list()[0]["name"] == "Phone"
    store.rename(device, "My phone")
    assert store.list()[0]["name"] == "My phone"
    store.deny(device)
    assert store.seen(device, "ua", None) == (device, "denied")
    store.forget(device)
    assert store.list() == []
    again, status = store.seen(device, "ua", None)
    assert again != device and status == "pending"


def test_unknown_ids_raise_key_error(tmp_path):
    store = _store(tmp_path)
    for call in (lambda: store.allow("nope", "x"), lambda: store.deny("nope"),
                 lambda: store.rename("nope", "x"), lambda: store.forget("nope")):
        try:
            call()
            raise AssertionError("expected KeyError")
        except KeyError:
            pass


def test_forget_and_deny_set_the_watch(tmp_path):
    async def go():
        store = _store(tmp_path)
        device, _ = store.seen(None, "ua", None)
        store.allow(device, "Phone")
        event = store.watch(device)
        assert not event.is_set()
        store.forget(device)
        assert event.is_set()
        other, _ = store.seen(None, "ua2", None)
        store.allow(other, "Tablet")
        watched = store.watch(other)
        store.deny(other)
        assert watched.is_set()

    asyncio.run(go())


def test_a_return_after_ten_minutes_of_silence_is_marked(tmp_path):
    clock = Clock()
    store = _store(tmp_path, clock)
    device, _ = store.seen(None, "ua", None)
    clock.now += 599
    store.seen(device, "ua", None)
    assert store.list()[0]["returned_after_silence"] is False
    clock.now += 601
    store.seen(device, "ua", None)
    assert store.list()[0]["returned_after_silence"] is True


def test_the_file_is_mode_600_and_survives_a_restart(tmp_path):
    store = _store(tmp_path)
    device, _ = store.seen(None, "ua", None)
    store.allow(device, "Phone")
    path = tmp_path / "devices.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text())
    again = _store(tmp_path)
    assert again.seen(device, "ua", None) == (device, "allowed")


def test_forget_others_keeps_one(tmp_path):
    store = _store(tmp_path)
    keep, _ = store.seen(None, "ua1", None)
    store.seen(None, "ua2", None)
    store.seen(None, "ua3", None)
    store.forget_others(keep)
    assert [r["id"] for r in store.list()] == [keep]
    store.forget_others(None)
    assert store.list() == []


def test_cookie_less_requests_never_share_an_id(tmp_path):
    store = _store(tmp_path)
    a, _ = store.seen(None, "ua", None, ip="192.0.2.10")
    b, _ = store.seen(None, "ua", None, ip="192.0.2.10")
    assert a != b and len(store.list()) == 2
    store.allow(a, "Phone")
    assert store.seen(b, "ua", None, ip="192.0.2.10") == (b, "pending")
    assert {r["ip"] for r in store.list()} == {"192.0.2.10"}


def test_one_notice_for_a_burst_from_one_client(tmp_path):
    clock = Clock()
    store = _store(tmp_path, clock)
    told = []
    store.on_waiting = told.append
    store.seen(None, "ua", None, ip="192.0.2.10")
    store.seen(None, "ua", None, ip="192.0.2.10")
    store.seen(None, "ua", None, ip="192.0.2.11")
    assert [r["ip"] for r in told] == ["192.0.2.10", "192.0.2.11"]
    clock.now += 11
    store.seen(None, "ua", None, ip="192.0.2.10")
    assert len(told) == 3


def test_waiting_callback_once_per_new_device(tmp_path):
    store = _store(tmp_path)
    seen = []
    store.on_waiting = seen.append
    device, _ = store.seen(None, "ua", None)
    store.seen(device, "ua", None)
    store.seen(None, "ua", None, quiet=True)
    assert [r["id"] for r in seen] == [device]


def test_pending_devices_are_capped(tmp_path):
    store = _store(tmp_path)
    for i in range(25):
        store.seen(None, f"ua{i}", None)
    assert len(store.list()) == 20


def test_pair_codes_work_once_and_expire():
    clock = Clock(500.0)
    codes = PairCodes(clock=clock)
    code = codes.mint()
    assert codes.redeem(code) is True
    assert codes.redeem(code) is False
    late = codes.mint()
    clock.now += 600.5
    assert codes.redeem(late) is False
    assert codes.redeem("") is False
    assert codes.redeem("nope") is False
    fresh = codes.mint()
    clock.now += 599
    assert codes.redeem(fresh) is True


def test_hand_edited_rows_without_id_status_or_last_seen_are_dropped(tmp_path):
    good = {"id": "good", "name": "Phone", "status": "allowed", "first_seen": 1.0, "last_seen": 2.0,
            "user_agent": "", "tailscale_login": None, "returned_after_silence": False, "ip": None}
    rows = [good, {"id": "a", "status": "allowed"}, {"id": "b", "last_seen": 1.0},
            {"status": "allowed", "last_seen": 1.0}, {"id": "c", "status": "maybe", "last_seen": 1.0},
            {"id": "d", "status": "allowed", "last_seen": "yesterday"}, "junk"]
    (tmp_path / "devices.json").write_text(json.dumps(rows))
    store = _store(tmp_path)
    assert [r["id"] for r in store.list()] == ["good"]
    assert store.seen("good", "", None) == ("good", "allowed")
    assert store.seen("a", "", None)[1] == "pending"  # unknown now: a fresh pending record
