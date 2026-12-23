"""Preparing the computer, the systemd service and talking to TeamAI. Commands are FakeSystem's, the
computer's own files are under a temporary folder and TeamAI is a small local server."""
import os
import pwd
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.installer import cli, service
from app.installer.state import Paths, State, env_get, env_set
from app.installer.system import Declined, Result, StepFailed

from .fakes import FakeSystem, ServiceSystem

BACKEND = Path(__file__).resolve().parents[2]
USER = pwd.getpwuid(os.getuid()).pw_name
UNIT = """\
[Unit]
Description=TeamAI
After=network-online.target

[Service]
WorkingDirectory=/opt/teamai/app/backend
Environment=HARNESS_DATA_DIR=%h/.local/share/teamai
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/opt/teamai/app/backend/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 7440
Restart=on-failure
TimeoutStopSec=20

[Install]
WantedBy=default.target
"""


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class Computer(FakeSystem):
    """`sudo bash -s` leaves behind the files that the script would write, and ends with `code`."""

    def __init__(self, root: Path, answers, code: int = 0, writes=("teamai-bwrap", "teamai-delegate.conf")):
        super().__init__(answers, {"sudo bash -s": Result(code, "", "parser broke\n" if code else "")})
        self.root, self.writes = root, writes

    def run(self, argv, **kwargs):
        if argv == ["sudo", "bash", "-s"]:
            for name in self.writes:
                folder = "etc/systemd/system/user@.service.d" if name.endswith(".conf") else "etc/apparmor.d"
                (self.root / folder).mkdir(parents=True, exist_ok=True)
                (self.root / folder / name).write_text(service.DELEGATION if name.endswith(".conf") else "")
        elif argv[:3] == ["sudo", "loginctl", "enable-linger"]:
            (self.root / "var/lib/systemd/linger").mkdir(parents=True)
            (self.root / "var/lib/systemd/linger" / argv[3]).touch()
        return super().run(argv, **kwargs)


# --- the unit ---

def test_the_unit_for_the_real_paths():
    assert service.unit_text(Paths.default()) == UNIT


# --- files ---

def test_the_data_folder_and_the_settings_are_private(paths):
    service.prepare_files(paths)
    assert mode(paths.data) == 0o700
    assert (paths.app / ".env").read_text() == "OPENAI_API_KEY=\n"
    assert mode(paths.app / ".env") == 0o600
    assert mode(paths.app / "workflows") == 0o750


def test_the_settings_are_never_open_not_even_while_they_are_written(paths, monkeypatch):
    """At the first install, and when `teamai setup` changes them: the file that gets the name is closed before."""
    replace, seen = os.replace, []

    def look(source, target):
        seen.append((Path(target).name, mode(Path(source))))
        replace(source, target)
    monkeypatch.setattr(os, "replace", look)
    before = os.umask(0)
    try:
        service.prepare_files(paths)
        env_set(paths.app / ".env", {"HARNESS_OPERATOR_OS_USER": "harness-operator"})
    finally:
        os.umask(before)
    assert seen == [(".env", 0o600)] * 2 and mode(paths.app / ".env") == 0o600


def test_the_settings_are_there_and_closed_before_the_operators_user_is():
    names = [step.name for step in cli.STEPS]
    assert names[0] == "data folder and settings" and names.index("subscription") > 0


def test_parents_that_had_to_be_made_are_private_and_others_stay(paths, tmp_path):
    from dataclasses import replace
    (tmp_path / "home/.local").mkdir(mode=0o755)
    paths = replace(paths, data=tmp_path / "home/.local/share/teamai")
    service.prepare_files(paths)
    assert [mode(p) for p in (paths.data, paths.data.parent, paths.data.parent.parent)] == [0o700, 0o700, 0o755]


def test_existing_settings_and_data_are_kept_and_closed(paths):
    (paths.app / ".env").write_text("OPENAI_API_KEY=mine\n")
    (paths.app / ".env").chmod(0o644)
    paths.data.mkdir(mode=0o755)
    (paths.data / "runs.sqlite").write_text("runs")
    service.prepare_files(paths)
    assert env_get(paths.app / ".env", "OPENAI_API_KEY") == "mine" and mode(paths.app / ".env") == 0o600
    assert (paths.data / "runs.sqlite").read_text() == "runs" and mode(paths.data) == 0o700


# --- the computer ---

def test_one_sudo_call_for_the_sandbox_and_one_for_lingering(paths, system_root):
    system, state = Computer(system_root, ["y", "y"]), State.load(paths)
    service.prepare_host(system, paths, state)
    assert system.calls == ["sudo bash -s", f"sudo loginctl enable-linger {USER}"]
    script = system.inputs[0]
    assert script in system.output.getvalue()  # what is shown is what runs
    assert "teamai-bwrap" in script and "teamai-delegate.conf" in script
    assert "\nID=ubuntu\nVERSION_ID=24.04\n" in script
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
    assert state.added_profiles == ["teamai-bwrap"] and state.added_delegation
    saved = State.load(paths)
    assert saved.added_profiles == ["teamai-bwrap"] and saved.added_delegation
    assert service.host_ready()


def test_debian_gets_no_apparmor_profile(paths, system_root):
    (system_root / "etc/os-release").write_text("ID=debian\nVERSION_ID=\"12\"\n")
    system, state = Computer(system_root, ["y", "y"], writes=("teamai-delegate.conf",)), State.load(paths)
    service.prepare_host(system, paths, state)
    assert "apparmor" not in system.inputs[0]
    assert state.added_profiles == [] and state.added_delegation
    assert service.host_ready()


def test_nothing_is_asked_when_everything_is_in_place(paths, system_root):
    service.prepare_host(Computer(system_root, ["y", "y"]), paths, State.load(paths))
    again = FakeSystem([])
    service.prepare_host(again, paths, State.load(paths))
    assert again.calls == []


def test_files_that_were_there_before_are_not_recorded_as_added(paths, system_root):
    (system_root / "etc/apparmor.d/teamai-bwrap").write_text("")
    system, state = Computer(system_root, ["y", "y"]), State.load(paths)
    service.prepare_host(system, paths, state)
    assert state.added_profiles == [] and state.added_delegation


def test_our_profile_beside_the_systems_own_is_run_again_and_forgotten(paths, system_root):
    service.prepare_host(Computer(system_root, ["y", "y"]), paths, State.load(paths))
    (system_root / "etc/apparmor.d/bwrap-userns-restrict").write_text(
        "profile bwrap /usr/bin/bwrap flags=(unconfined) {\n}\n")
    assert not service.host_ready()

    class Removes(FakeSystem):
        def run(self, argv, **kwargs):
            (system_root / "etc/apparmor.d/teamai-bwrap").unlink()
            return super().run(argv, **kwargs)

    system, state = Removes(["y"]), State.load(paths)
    service.prepare_host(system, paths, state)
    assert system.calls == ["sudo bash -s"]
    assert state.added_profiles == [] and state.added_delegation and service.host_ready()


def test_a_script_that_failed_half_way_is_recorded_and_runs_again(paths, system_root):
    system = Computer(system_root, ["y"], code=1, writes=("teamai-bwrap",))
    with pytest.raises(StepFailed, match="parser broke"):
        service.prepare_host(system, paths, State.load(paths))
    assert State.load(paths).added_profiles == ["teamai-bwrap"]
    assert not State.load(paths).added_delegation
    assert not service.host_ready()


def test_a_no_changes_and_records_nothing(paths, system_root):
    with pytest.raises(Declined):
        service.prepare_host(FakeSystem([""]), paths, State.load(paths))
    assert State.load(paths).added_profiles == [] and not State.load(paths).added_delegation


# --- start and stop ---

def recorded(paths, **values) -> State:
    state = State.load(paths)
    for key, value in values.items():
        setattr(state, key, value)
    state.save()
    return state


def with_token(paths, teamai):
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "owner_token").write_text(teamai.token + "\n")


def older_unit(paths) -> str:
    """One of an earlier release of this installer."""
    return service.unit_text(paths).replace("TimeoutStopSec=20\n", "")


BY_HAND = "[Service]\nWorkingDirectory=/home/someone/team-ai/backend\nExecStart=/bin/true\n"


def put_in_place_of_ours(paths, kind="file") -> None:
    paths.unit.unlink(missing_ok=True)
    if kind == "file":
        paths.unit.write_text(BY_HAND)
    else:
        paths.unit.symlink_to("/dev/null" if kind == "masked" else "/nowhere/teamai.service")


@pytest.mark.parametrize("kind", ["file", "masked", "dangling"])
@pytest.mark.parametrize("act", [
    service.start, lambda sys, paths: service.start(sys, paths, keep_unit=True), service.stop,
    lambda sys, paths: service.restart_if_needed(sys, paths, State.load(paths))])
def test_a_unit_that_the_installer_did_not_write_is_left_alone(paths, teamai, act, kind):
    """The first stage stops at it. This is for one that came after that, and for `teamai setup`."""
    recorded(paths, restart_needed=True)
    with_token(paths, teamai)
    teamai.answers["/api/workflows"] = WORK
    put_in_place_of_ours(paths, kind)
    before, system = (paths.unit.lstat(), service._read(paths.unit)), ServiceSystem(running=True)
    with pytest.raises(StepFailed, match=str(paths.unit)):
        act(system, paths)
    assert (paths.unit.lstat(), service._read(paths.unit)) == before
    assert system.calls == [] and system.output.getvalue() == ""  # and nobody is asked to stop anything
    assert State.load(paths).restart_needed


def torn_units(paths) -> list[str]:
    """What a cut can leave of our unit when it was not written in one step: any beginning, or no text yet."""
    text = service.unit_text(paths)
    return ["", "\0" * len(text), *(text[:length] for length in range(1, len(text) - 1, 7))]


def test_a_unit_of_ours_that_a_cut_left_torn_is_written_again(paths, teamai):
    recorded(paths)
    with_token(paths, teamai)
    for text in torn_units(paths):
        for keep in (False, True):
            paths.unit.write_text(text)
            system = ServiceSystem()
            service.start(system, paths, keep_unit=keep)
            assert service.unit_is_current(paths), text
            assert "systemctl --user restart teamai" in system.calls


@pytest.mark.parametrize("record, text", [(False, ""), (False, "[Unit]\nDescription=TeamAI\n"),
                                          (True, "[Unit]\nDescription=Team tool\n"), (True, BY_HAND)])
def test_a_beginning_counts_as_ours_only_with_our_record_and_our_words(paths, teamai, record, text):
    with_token(paths, teamai)
    if record:
        recorded(paths)
    paths.unit.write_text(text)
    with pytest.raises(StepFailed, match=str(paths.unit)):
        service.start(ServiceSystem(), paths)
    assert paths.unit.read_text() == text


@pytest.mark.parametrize("act", [service.stop, service.remove])
def test_a_torn_unit_is_mended_before_systemd_has_to_use_it(paths, act):
    """systemd takes an empty unit for one that somebody switched off."""
    recorded(paths)
    paths.unit.write_text("")
    seen = []

    class Looks(ServiceSystem):
        def run(self, argv, **kwargs):
            seen.append((" ".join(argv[2:4]), service.unit_is_current(paths)))
            return super().run(argv, **kwargs)
    act(Looks(), paths)
    assert seen[0] == ("daemon-reload", True) and seen[1][1]


def test_the_unit_is_written_in_one_step(paths, teamai, monkeypatch):
    """A cut or a full disk leaves the old one whole."""
    recorded(paths)
    with_token(paths, teamai)
    paths.unit.write_text(older_unit(paths))
    before, replaced = paths.unit.read_text(), []

    def full(fd):
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", full)
        with pytest.raises(StepFailed, match="No space left"):
            service.start(ServiceSystem(), paths)
    assert paths.unit.read_text() == before and list(paths.unit.parent.glob(".teamai.service*")) == []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda old, new: (replaced.append(str(new)), real(old, new)))
    service.start(ServiceSystem(), paths)
    assert str(paths.unit) in replaced and service.unit_is_current(paths)


def test_remove_takes_our_unit(paths):
    recorded(paths)
    paths.unit.write_text(older_unit(paths))
    system = ServiceSystem(running=True)
    assert service.remove(system, paths) == ""
    assert not paths.unit.exists() and system.calls == [
        "systemctl --user disable --now teamai", "systemctl --user daemon-reload",
        "systemctl --user reset-failed teamai*"]


@pytest.mark.parametrize("kind", ["file", "masked", "dangling"])
def test_remove_leaves_a_unit_of_the_person_and_says_so(paths, kind):
    recorded(paths)
    put_in_place_of_ours(paths, kind)
    before, system = paths.unit.lstat(), ServiceSystem(running=True)
    assert str(paths.unit) in service.remove(system, paths)
    assert paths.unit.lstat() == before
    assert not [call for call in system.calls if "disable" in call or "stop" in call or "teamai*" in call]


def test_remove_ends_our_own_teamai_that_still_runs_under_a_unit_of_the_person(paths, system_root):
    """The file was replaced, and systemd still runs what the old one said."""
    recorded(paths)
    put_in_place_of_ours(paths)
    process = system_root / f"proc/{ServiceSystem.PID}"
    process.mkdir(parents=True)
    (process / "cwd").symlink_to(paths.app / "backend")
    system = ServiceSystem(running=True)
    assert str(paths.unit) in service.remove(system, paths)
    assert "systemctl --user stop teamai" in system.calls and paths.unit.read_text() == BY_HAND


@pytest.mark.parametrize("ours", [True, False])
def test_its_live_work_is_asked_about_first(paths, teamai, system_root, ours):
    with_token(paths, teamai)
    recorded(paths)
    put_in_place_of_ours(paths)
    process = system_root / f"proc/{ServiceSystem.PID}"
    process.mkdir(parents=True)
    (process / "cwd").symlink_to(paths.app / "backend" if ours else "/home/someone/team-ai/backend")
    teamai.answers["/api/workflows"] = WORK
    system = ServiceSystem([""], running=True)
    assert service.agree_to_stop(system, paths) is not ours
    assert ("Leaflets" in system.output.getvalue()) is ours


def test_start_writes_the_unit_and_restarts(paths, teamai):
    recorded(paths)
    with_token(paths, teamai)
    system = ServiceSystem()
    service.start(system, paths)
    assert paths.unit.read_text() == service.unit_text(paths)
    assert system.calls == ["systemctl --user daemon-reload", "systemctl --user enable teamai",
                            "systemctl --user restart teamai"]
    assert [r[1] for r in teamai.requests]== ["/healthz", "/api/sandbox"]


@pytest.mark.parametrize("change, verb", [
    (lambda paths, teamai: None, "start"),
    (lambda paths, teamai: paths.unit.write_text(older_unit(paths)), "restart"),
    (lambda paths, teamai: recorded(paths, version="0.3.9"), "restart"),
    # It looks at the sandbox only when it starts, so a repaired one needs that.
    (lambda paths, teamai: teamai.sandbox.update(available=False, reason="no bwrap"), "restart"),
])
def test_start_restarts_only_for_a_reason(paths, teamai, change, verb):
    recorded(paths, version="0.4.0")
    with_token(paths, teamai)
    service.start(ServiceSystem(), paths)
    change(paths, teamai)
    system = ServiceSystem(running=True)
    service.start(system, paths)
    assert system.calls[-1] == f"systemctl --user {verb} teamai"


def test_the_first_start_makes_the_owner_token_and_hides_it(paths, teamai):
    recorded(paths)
    system = ServiceSystem()
    with pytest.raises(StepFailed):  # the stand-in has another token
        service.start(system, paths)
    token = (paths.config / "owner_token").read_text()
    assert len(token) == 64 and mode(paths.config / "owner_token") == 0o600
    system.say(token)
    assert token not in system.log.read_text()


def test_not_healthy_shows_the_end_of_the_journal_without_tokens(paths, monkeypatch):
    monkeypatch.setattr(service, "START_TIMEOUT_S", 0.05)
    recorded(paths)
    (paths.config / "operators").mkdir()
    (paths.config / "owner_token").write_text("owner-secret\n")
    (paths.config / "operators/flow").write_text("operator-secret")
    lines = [f"line {n}." for n in range(30)] + ["GET /login?token=other-secret&pair=pair-secret HTTP/1.1",
                                                      "Main process exited, code=exited",
                                                      "owner-secret operator-secret"]
    system = ServiceSystem(results={"journalctl": Result(0, "\n".join(lines) + "\n", "")})
    with pytest.raises(StepFailed) as failed:
        service.start(system, paths)
    text = str(failed.value)
    assert system.calls[-2].startswith("journalctl --user -u teamai")
    assert system.calls[-1] == "systemctl --user stop teamai"
    assert "line 13." in text and "line 12." not in text and "secret" not in text
    assert "code=exited" in text


class Starts(ServiceSystem):
    """After a start the service is as `after` says."""

    def __init__(self, **after):
        super().__init__(results={"journalctl": Result(0, "it broke\n", "")})
        self.after = after

    def started(self):
        super().started()
        vars(self).update(self.after)


def test_a_teamai_that_answers_without_our_service_is_not_enough(paths, teamai):
    recorded(paths)
    with_token(paths, teamai)
    with pytest.raises(StepFailed):
        service.start(FakeSystem(), paths)
    assert teamai.requests == []


@pytest.mark.parametrize("after", [
    {"active": "activating", "pid": 0, "listeners": [77]},
    {"active": "failed", "pid": 0, "listeners": [77]},
    {"active": "activating", "pid": 0, "listeners": []},
])
def test_a_service_that_ended_stops_the_wait_at_once(paths, teamai, after):
    recorded(paths)
    with_token(paths, teamai)
    system = Starts(**after)
    began = time.monotonic()
    with pytest.raises(StepFailed, match="it broke"):
        service.start(system, paths)
    assert time.monotonic() - began < 2
    assert system.calls[-1] == "systemctl --user stop teamai"  # or systemd goes on restarting it
    assert teamai.requests == []


def test_a_service_that_was_restarted_between_two_looks_stops_the_wait(paths, teamai):
    recorded(paths)

    class Crashes(Starts):
        def asked(self):
            if self.active == "active":
                self.restarts += 1

    system = Crashes(listeners=[])
    with pytest.raises(StepFailed, match="it broke"):
        service.start(system, paths)
    assert system.calls[-1] == "systemctl --user stop teamai" and system.restarts < 5


@pytest.mark.parametrize("other", [77, None])
def test_another_program_that_took_the_port_meanwhile(paths, teamai, other):
    recorded(paths)
    with_token(paths, teamai)
    system = Starts(listeners=[other])
    with pytest.raises(StepFailed, match="Port 7440"):
        service.start(system, paths)
    assert system.calls[-1] == "systemctl --user stop teamai" and teamai.requests == []


@pytest.mark.parametrize("other", [77, None])
@pytest.mark.parametrize("active", ["inactive", "failed", "activating"])
def test_a_port_that_is_taken_before_the_start(paths, teamai, other, active):
    recorded(paths)
    system = ServiceSystem()
    system.active, system.listeners = active, [other]
    with pytest.raises(StepFailed, match="Port 7440.*Stop it"):
        service.start(system, paths)
    # One that systemd keeps restarting is stopped; nothing is started or written.
    assert system.calls == (["systemctl --user stop teamai"] if active == "activating" else [])
    assert teamai.requests == [] and not paths.unit.exists() and not (paths.config / "owner_token").exists()


def test_a_slow_start_succeeds_and_says_that_it_goes_on(paths, teamai, monkeypatch):
    monkeypatch.setattr(service, "STILL_STARTING_S", 0.02)
    recorded(paths)
    with_token(paths, teamai)

    class Slow(Starts):
        def asked(self):
            if self.active == "active" and len(self.queries) > 40:
                self.listeners = [self.PID]

    system = Slow(listeners=[])
    service.start(system, paths)
    assert "still starting" in system.output.getvalue()
    assert not any("stop" in call for call in system.calls)


def test_the_port_cannot_be_looked_at(paths):
    recorded(paths)
    system = FakeSystem(results={"ss": Result(127, "", "No such file")})
    with pytest.raises(StepFailed, match="No such file"):
        service.start(system, paths)
    assert not any("start" in call for call in system.calls)


def test_a_service_that_systemd_refuses(paths):
    recorded(paths)
    system = FakeSystem(results={"systemctl --user enable": Result(1, "", "Unit is masked.\n")})
    with pytest.raises(StepFailed, match="Unit is masked"):
        service.start(system, paths)


def test_stop(paths):
    system = FakeSystem()
    service.stop(system, paths)
    assert system.calls == []  # there is no service yet
    recorded(paths)
    paths.unit.write_text(older_unit(paths))
    service.stop(system, paths)
    assert system.calls == ["systemctl --user stop teamai"]
    with pytest.raises(StepFailed, match="busy"):
        service.stop(FakeSystem(results={"systemctl": Result(1, "", "busy")}), paths)


# --- live work ---

WORK = [{"slug": "a", "name": "Leaflets", "run": "running", "operator": True},
        {"slug": "b", "name": "Quiet", "run": None, "operator": False}]


@pytest.mark.parametrize("answer, restarted", [("", False), ("n", False), ("y", True)])
def test_a_restart_names_live_work_and_asks(paths, teamai, answer, restarted):
    with_token(paths, teamai)
    paths.unit.write_text(service.unit_text(paths))
    state = recorded(paths, version="0.4.0", restart_needed=True)
    teamai.answers["/api/workflows"] = WORK
    system = ServiceSystem([answer], running=True)
    assert service.restart_if_needed(system, paths, state) is restarted
    shown = system.output.getvalue()
    assert "Leaflets" in shown and "Quiet" not in shown
    assert State.load(paths).restart_needed is not restarted
    assert ("systemctl --user stop teamai" in system.calls) is restarted
    assert restarted or "teamai setup" in shown


def test_nothing_live_asks_nothing(paths, teamai):
    with_token(paths, teamai)
    assert service.agree_to_stop(ServiceSystem([], running=True), paths)
    teamai.answers["/api/workflows"] = WORK
    assert service.agree_to_stop(ServiceSystem([]), paths)  # it is stopped


@pytest.mark.parametrize("answer", [None, {"odd": 1}, ["odd"]])
def test_a_teamai_that_does_not_tell_its_work_asks(paths, teamai, answer):
    with_token(paths, teamai)
    teamai.answers["/api/workflows"] = answer
    assert not service.agree_to_stop(ServiceSystem([""], running=True), paths)
    assert service.agree_to_stop(ServiceSystem(["y"], running=True), paths)


def test_start_can_leave_the_unit_as_it_is(paths, teamai):
    recorded(paths, version="0.4.0")
    with_token(paths, teamai)
    paths.unit.write_text(older_unit(paths))
    service.start(ServiceSystem(), paths, keep_unit=True)
    assert paths.unit.read_text() == older_unit(paths)
    paths.unit.unlink()
    service.start(ServiceSystem(), paths, keep_unit=True)
    assert paths.unit.read_text() == service.unit_text(paths)


# --- the sandbox ---

def test_a_working_sandbox_asks_nothing(paths, teamai):
    with_token(paths, teamai)
    state = recorded(paths, skipped=["sandbox", "voice"])
    service.check_sandbox(FakeSystem(), paths, state)
    assert state.skipped == ["voice"]


@pytest.mark.parametrize("sandbox, reason", [
    ({"available": False, "network": False, "reason": "bwrap is missing", "network_reason": "bwrap is missing"},
     "bwrap is missing"),
    ({"available": True, "network": False, "reason": None, "network_reason": "pasta failed"}, "pasta failed"),
])
def test_a_broken_sandbox_shows_why_and_asks(paths, teamai, sandbox, reason):
    with_token(paths, teamai)
    teamai.sandbox = sandbox
    state = State.load(paths)
    with pytest.raises(StepFailed, match="(?s)Restart the computer.*setup-and-run.md"):
        service.check_sandbox(FakeSystem([""]), paths, state)
    assert state.skipped == []
    system = FakeSystem(["y", "y"])
    service.check_sandbox(system, paths, state)
    service.check_sandbox(system, paths, state)
    assert reason in system.output.getvalue() and state.skipped == ["sandbox"]


# --- talking to TeamAI ---

def test_owner_api_sends_the_token_and_the_body_past_any_proxy(paths, teamai, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    with_token(paths, teamai)
    teamai.answers["/api/x"] = {"id": 3}
    assert service.owner_api(paths, "POST", "/api/x", {"a": 1}) == {"id": 3}
    assert teamai.requests == [("POST", "/api/x", "owner-token-1", {"a": 1})]
    assert service.wait_healthy(0)


@pytest.mark.parametrize("token", [None, "", "wrong-token", "wrong\nto\u20acken"])
def test_owner_api_failures_do_not_hold_the_token(paths, teamai, token):
    paths.config.mkdir(parents=True)
    if token is not None:
        (paths.config / "owner_token").write_text(token)
    with pytest.raises(StepFailed) as failed:
        service.owner_api(paths, "GET", "/api/sandbox")
    assert "wrong" not in str(failed.value) and failed.value.__context__ is None


def test_owner_api_when_teamai_is_stopped(paths, teamai, monkeypatch):
    with_token(paths, teamai)
    monkeypatch.setattr(service, "BASE", "http://127.0.0.1:1")
    with pytest.raises(StepFailed, match="does not answer"):
        service.owner_api(paths, "GET", "/api/sandbox")
    assert not service.wait_healthy(0)


# --- the teamai command ---

def test_the_command_is_shown_and_installed_with_one_sudo_call(paths):
    system = FakeSystem(["y"])
    service.install_command(system, paths)
    source = paths.app / "teamai-command"
    assert system.calls == [f"sudo install -D -o root -g root -m 755 {source} {paths.command}"]
    assert service.command_text(paths) in system.output.getvalue()
    assert not source.exists()
    assert len(service.command_text(paths).splitlines()) == 5


@pytest.mark.parametrize("works", [True, False])
def test_the_command_runs_the_program_or_says_how_to_repair_it(paths, works):
    python = paths.app / "backend/.venv/bin/python"
    if works:
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\n[ "$1" = -c ] || echo "$PWD: $*"\n')
        python.chmod(0o755)
    done = subprocess.run(["sh", "-c", service.command_text(paths), "teamai", "status"],
                          capture_output=True, text=True)
    if works:
        assert (done.returncode, done.stdout) == (0, f"{paths.app}/backend: -m app.installer status\n")
    else:
        assert done.returncode == 1
        assert done.stderr.splitlines()[-1] == (
            "TeamAI does not work. To repair it, run: "
            "curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash")


def test_the_commands_need_only_the_standard_library():
    done = subprocess.run(
        [sys.executable, "-c", "import sys, app.installer.cli, app.installer.service\n"
         "print([m for m in ('yaml', 'httpx', 'dotenv', 'pydantic', 'fastapi') if m in sys.modules])"],
        cwd=BACKEND, capture_output=True, text=True, timeout=30)
    assert done.stdout == "[]\n", done.stderr
