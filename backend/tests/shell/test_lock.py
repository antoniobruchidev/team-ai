"""The shell lock (spec Part 3, the lock): the password, unlocks and the failure limits."""

import json
import stat

import pytest

from app.shell import lock as lock_mod
from app.shell import password as password_cli
from app.shell.lock import (
    FAILURES_FILE, PASSWORD_FILE, CountersCorrupt, CountersUnwritable, HostLimit, Locked, LockedOut,
    NoPassword, ShellLock,
)

PW = "correct horse"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clocks():
    return Clock(), Clock(500.0)


@pytest.fixture
def lock(tmp_path, clocks):
    wall, mono = clocks
    lk = ShellLock(tmp_path, clock=wall, mono=mono)
    lk.set_password(PW)
    return lk


def _failures(tmp_path):
    return json.loads((tmp_path / FAILURES_FILE).read_text())


def test_password_is_a_scrypt_hash_mode_600(tmp_path, lock):
    f = tmp_path / PASSWORD_FILE
    assert lock.has_password()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    text = f.read_text()
    assert PW not in text and text.startswith("scrypt$16384$8$1$")
    assert len(bytes.fromhex(text.split("$")[4])) == 16  # the salt


def test_short_password_refused(tmp_path):
    lk = ShellLock(tmp_path)
    with pytest.raises(ValueError):
        lk.set_password("7chars!")
    assert not lk.has_password()


def test_right_password_unlocks_and_check_passes(lock):
    token = lock.unlock("dev-a", PW)
    assert token and lock.check("dev-a", token)
    assert not lock.check("dev-a", "nope")
    assert not lock.check("dev-b", token)  # an unlock is the device's own


def test_wrong_password_counts(tmp_path, lock):
    with pytest.raises(Locked):
        lock.unlock("dev-a", "wrong password")
    data = _failures(tmp_path)
    assert data["devices"] == {"dev-a": 1} and len(data["host"]) == 1
    assert stat.S_IMODE((tmp_path / FAILURES_FILE).stat().st_mode) == 0o600


def test_fifth_wrong_locks_the_device_out_even_with_the_right_password(lock):
    for _ in range(4):
        with pytest.raises(Locked) as exc:
            lock.unlock("dev-a", "wrong password")
        assert not isinstance(exc.value, LockedOut)
    with pytest.raises(LockedOut):
        lock.unlock("dev-a", "wrong password")
    with pytest.raises(LockedOut):
        lock.unlock("dev-a", PW)
    assert lock.unlock("dev-b", PW)  # another device is not locked out
    lock.clear_lockout("dev-a")
    assert lock.unlock("dev-a", PW)


def test_host_limit_holds_across_fresh_device_ids_and_ages_out(lock, clocks):
    wall, _ = clocks
    for i in range(21):
        with pytest.raises(Locked):
            lock.unlock(f"fresh-{i}", "wrong password")
    with pytest.raises(HostLimit):
        lock.unlock("fresh-22", PW)
    wall.t += 3601
    assert lock.unlock("fresh-22", PW)


def test_twenty_wrong_in_an_hour_is_still_under_the_limit(lock):
    for i in range(20):
        with pytest.raises(Locked):
            lock.unlock(f"fresh-{i}", "wrong password")
    assert lock.unlock("fresh-21", PW)


def test_counters_survive_a_new_lock(tmp_path, lock, clocks):
    for _ in range(5):
        with pytest.raises(Locked):
            lock.unlock("dev-a", "wrong password")
    again = ShellLock(tmp_path, clock=clocks[0], mono=clocks[1])
    with pytest.raises(LockedOut):
        again.unlock("dev-a", PW)


def test_corrupt_counters_refuse_every_unlock_until_deleted(tmp_path, lock):
    (tmp_path / FAILURES_FILE).write_text("{not json")
    with pytest.raises(CountersCorrupt):
        lock.unlock("dev-a", PW)
    (tmp_path / FAILURES_FILE).write_text(json.dumps({"devices": [], "host": "x"}))
    with pytest.raises(CountersCorrupt):
        lock.unlock("dev-a", PW)
    (tmp_path / FAILURES_FILE).unlink()
    assert lock.unlock("dev-a", PW)


def test_a_failure_that_cannot_be_written_refuses_before_any_guess_is_checked(lock, monkeypatch):
    def full_disk(path, text):
        raise OSError(28, "No space left on device")

    def never(stored, pw):
        raise AssertionError("the password was checked although the try could not be counted")

    monkeypatch.setattr(lock_mod, "_write_private", full_disk)
    monkeypatch.setattr(lock_mod, "_verify", never)
    for pw in (PW, "wrong password"):
        with pytest.raises(CountersUnwritable):
            lock.unlock("dev-a", pw)


def test_a_success_takes_back_only_its_own_host_entry(tmp_path, lock):
    for i in range(20):
        with pytest.raises(Locked):
            lock.unlock(f"fresh-{i}", "wrong password")
    for i in range(30):  # successes never count towards the host limit
        assert lock.unlock(f"good-{i}", PW)
    assert len(_failures(tmp_path)["host"]) == 20  # and never take the wrong tries back
    with pytest.raises(Locked):
        lock.unlock("fresh-21", "wrong password")
    with pytest.raises(HostLimit):
        lock.unlock("fresh-22", PW)


def test_ten_minutes_without_touch_ends_an_unlock(lock, clocks):
    _, mono = clocks
    token = lock.unlock("dev-a", PW)
    mono.t += 599
    lock.touch("dev-a", token)
    mono.t += 599
    assert lock.check("dev-a", token)  # check refreshes too
    mono.t += 601
    assert not lock.check("dev-a", token)
    mono.t += 1
    assert not lock.check("dev-a", token)  # ended, not merely stale


def test_set_password_ends_every_unlock(lock):
    a, b = lock.unlock("dev-a", PW), lock.unlock("dev-b", PW)
    lock.set_password("another password")
    assert not lock.check("dev-a", a) and not lock.check("dev-b", b)


def test_a_password_changed_by_another_process_ends_every_unlock(tmp_path, lock):
    token = lock.unlock("dev-a", PW)
    ShellLock(tmp_path).set_password("another password")  # the CLI, while the backend runs
    assert not lock.check("dev-a", token)


def test_end_and_clear_password(lock):
    token = lock.unlock("dev-a", PW)
    lock.end("dev-a")
    assert not lock.check("dev-a", token)
    token = lock.unlock("dev-a", PW)
    lock.clear_password()
    assert not lock.has_password() and not lock.check("dev-a", token)
    with pytest.raises(NoPassword):
        lock.unlock("dev-a", PW)


def test_no_password_refuses_and_does_not_count(tmp_path):
    lk = ShellLock(tmp_path)
    with pytest.raises(NoPassword):
        lk.unlock("dev-a", "whatever password")
    assert not (tmp_path / FAILURES_FILE).exists()


def test_success_resets_the_device_count(tmp_path, lock):
    for _ in range(4):
        with pytest.raises(Locked):
            lock.unlock("dev-a", "wrong password")
    lock.unlock("dev-a", PW)
    assert _failures(tmp_path)["devices"] == {}
    with pytest.raises(Locked) as exc:
        lock.unlock("dev-a", "wrong password")
    assert not isinstance(exc.value, LockedOut)


# python -m app.shell.password, driven with getpass patched.

def _cli(tmp_path, monkeypatch, answers, argv=()):
    it = iter(answers)
    monkeypatch.setattr(password_cli.getpass, "getpass", lambda prompt="": next(it))
    return password_cli.main(list(argv), tokens_dir=tmp_path)


def test_cli_sets_a_password(tmp_path, monkeypatch):
    assert _cli(tmp_path, monkeypatch, [PW, PW]) == 0
    assert ShellLock(tmp_path).unlock("dev-a", PW)


def test_cli_refuses_seven_characters(tmp_path, monkeypatch, capsys):
    assert _cli(tmp_path, monkeypatch, ["1234567", "1234567"]) != 0
    assert not (tmp_path / PASSWORD_FILE).exists()
    assert "8" in capsys.readouterr().err


def test_cli_refuses_a_mismatch(tmp_path, monkeypatch):
    assert _cli(tmp_path, monkeypatch, [PW, PW + "x"]) != 0
    assert not (tmp_path / PASSWORD_FILE).exists()


def test_cli_clear_removes_the_file(tmp_path, monkeypatch):
    _cli(tmp_path, monkeypatch, [PW, PW])
    assert _cli(tmp_path, monkeypatch, [], ["--clear"]) == 0
    assert not (tmp_path / PASSWORD_FILE).exists()


# Several tabs on one device (final review item 3).

def test_two_tabs_on_one_device_both_hold(lock):
    a, b = lock.unlock("dev-a", PW), lock.unlock("dev-a", PW)
    assert a != b and lock.check("dev-a", a) and lock.check("dev-a", b)


def test_ending_one_token_leaves_the_others(lock):
    a, b = lock.unlock("dev-a", PW), lock.unlock("dev-a", PW)
    lock.end("dev-a", a)
    assert not lock.check("dev-a", a) and lock.check("dev-a", b)
    lock.end("dev-a", "not a token")
    assert lock.check("dev-a", b)


def test_ending_the_device_ends_every_tab(lock):
    a, b = lock.unlock("dev-a", PW), lock.unlock("dev-a", PW)
    other = lock.unlock("dev-b", PW)
    lock.end("dev-a")
    assert not lock.check("dev-a", a) and not lock.check("dev-a", b) and lock.check("dev-b", other)


def test_the_sixth_unlock_drops_the_oldest(lock):
    assert lock_mod.MAX_UNLOCKS == 5
    tokens = [lock.unlock("dev-a", PW) for _ in range(6)]
    assert not lock.check("dev-a", tokens[0])
    assert all(lock.check("dev-a", t) for t in tokens[1:])


def test_an_idle_tab_ends_alone(lock, clocks):
    _, mono = clocks
    a = lock.unlock("dev-a", PW)
    mono.t += 400
    b = lock.unlock("dev-a", PW)
    mono.t += 300  # a idle 700 s, b 300 s
    assert not lock.check("dev-a", a) and lock.check("dev-a", b)
