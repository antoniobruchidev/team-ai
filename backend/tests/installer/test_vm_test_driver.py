"""scripts/vm_test_driver.py: the part that stands in for a person at a terminal, and its checks, which have to
fail when what they look at is broken. The programs here are small shell scripts, in a real pseudo-terminal
or on made-up folders; no virtual machine is started."""
import importlib.util
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

_SPEC = importlib.util.spec_from_file_location(
    "vm_test_driver", Path(__file__).resolve().parents[3] / "scripts" / "vm_test_driver.py")
driver = sys.modules["vm_test_driver"] = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(driver)
Answer = driver.Answer
pytestmark = pytest.mark.filterwarnings("ignore:.*use of forkpty:DeprecationWarning")  # it execs at once


def run(script: str, *answers: Answer, **limits):
    return driver.use_terminal(["bash", "-c", script], list(answers), **limits)


def test_it_answers_by_the_text_of_the_question_and_not_by_its_place():
    asks = 'read -p "{0}? [y/N] " a; echo "{0}=$a"; '
    answers = Answer(r"Red\? \[y/N\] $", "y"), Answer(r"Blue\? \[y/N\] $", "n")
    for order in (("Red", "Blue"), ("Blue", "Red")):
        done = run("".join(asks.format(color) for color in order) + "exit 3", *answers)
        assert done.code == 3 and "Red=y" in done.text and "Blue=n" in done.text
        assert [one.text.split("\n")[-1] for one in done.asked] == [f"{color}? [y/N]" for color in order]


def test_a_question_in_colour_that_arrives_in_pieces_is_still_seen():
    done = run(r'''printf '\033[1mGo'; sleep 0.4; printf ' on?\033[0m [y'; sleep 0.4; printf '/N] '
                   read a; echo "got $a"''', Answer(r"Go on\? \[y/N\] $", "y"))
    assert "got y" in done.text and len(done.asked) == 1


def test_a_question_nobody_expected_stops_the_run_instead_of_getting_a_guess():
    with pytest.raises(driver.Unexpected, match="Delete everything"):
        run('read -p "Delete everything? [y/N] " a', Answer(r"Run it\? \[y/N\] $", "y"))


def test_an_answer_that_is_not_accepted_does_not_go_on_for_ever():
    with pytest.raises(driver.Unexpected, match="asked 3 times"):
        run('while :; do read -p "Again? [y/N] " a; done', Answer(r"Again\?", "y", limit=2))


def test_a_password_is_not_in_the_list_of_answers():
    done = run('read -s -p "[sudo] password for tester: " a; [ "$a" = hunter2 ]',
               Answer(r"\[sudo[^\n]*: ?$", "hunter2", secret=True))
    assert done.code == 0 and "hunter2" not in repr(done)


def test_a_program_that_hangs_is_ended():
    with pytest.raises(driver.Unexpected, match="last lines"):
        run("echo working; sleep 60", silence_s=0.5)


def test_a_progress_bar_is_shown_as_it_ended_and_the_raw_output_is_kept(tmp_path):
    done = run(r"printf '10%%\r100%%\n'", raw_log=tmp_path / "raw")
    assert done.text == "100%\n" and b"10%\r100%" in (tmp_path / "raw").read_bytes()


def test_a_program_that_ignores_the_hang_up_is_ended_too():
    began = time.monotonic()
    with pytest.raises(driver.Unexpected):
        run("trap '' HUP; echo working; for i in $(seq 60); do sleep 1; done", silence_s=0.5)
    assert time.monotonic() - began < 30


def test_a_terminal_that_closes_is_heard_also_when_the_test_itself_ignores_hang_ups(tmp_path):
    """As under nohup. ssh would inherit that, live on, and keep the terminal in the machine open."""
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        done = run(f"trap 'echo heard >{tmp_path}/heard; exit' HUP; echo working; for i in $(seq 100); do sleep 0.1; done",
                   stop=driver.Stop(lambda shown: "working" in shown, lambda _: driver.GONE))
    finally:
        signal.signal(signal.SIGHUP, before)
    assert done.code == driver.GONE and (tmp_path / "heard").exists()


# --- the checks ---

HOME, PROFILES = "home/tester", "sys/kernel/security/apparmor/profiles"
TOKEN, OTHER_TOKEN, LINK_TOKEN = "a" * 40, "b" * 40, "c" * 40
LINK = f"http://localhost:7440/login?token={LINK_TOKEN}"
CURL = "curl -fsSL https://release.test:8443/teamai.sh | bash"


class Pretend(driver.Machine):
    """A machine whose scripts run here, on made-up folders and with stand-ins for the programs that ask the system."""

    def __init__(self, folder: Path, image: str = "ubuntu-24.04"):
        (folder / "run").mkdir()
        (folder / "bin").mkdir()
        self.image, self.run, self.folder, self.failed = image, folder / "run", folder, 0
        self.command, self.password = CURL, "p" * 24
        self.program("curl", f"""case "$*" in *healthz*) echo '{{"ok":true}}' ;; *) printf 303 ;; esac""")
        self.program("journalctl", "printf 'GET /login?token=***%s\\n' $(seq 100)")
        self.file(f"{HOME}/.local/state/teamai/install.log", "a line of the log\n" * 100)

    def program(self, name: str, script: str) -> None:
        file = self.folder / "bin" / name
        file.write_text(f"#!/bin/bash\n{script}\n")
        file.chmod(0o755)

    def file(self, name: str, text: str) -> None:
        file = self.folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def root(self, script: str, *, check: bool = True, timeout: float = 120) -> str:
        for name in ("/home/tester", "/etc/apparmor.d", "/sys/kernel"):
            script = script.replace(name, f"{self.folder}{name}")
        done = subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True, timeout=timeout,
                              env={"PATH": f"{self.folder}/bin:/usr/bin:/bin"})
        assert not check or done.returncode == 0, done
        return done.stdout.strip()

    def wrong(self) -> str:
        """The checks that failed, since the last question."""
        file = self.run / "checks.txt"
        lines = file.read_text().splitlines()
        file.unlink()
        return "\n".join(line for line in lines if line.startswith("FAIL"))


@pytest.fixture
def machine(tmp_path):
    return Pretend(tmp_path)


def again(machine, code, text, asked=()):
    machine.terminal = lambda name, command, answers: driver.Finished(code, text, list(asked))
    driver.run_again(machine)
    return machine.wrong()


def test_the_command_again_has_to_say_that_teamai_is_there(machine):
    there = "TeamAI 0.4.0 is already installed. To change a part of it, run: teamai setup\n"
    assert not again(machine, 0, there)
    assert "again" in again(machine, 0, "curl: (7) Failed to connect\n")
    assert "again" in again(machine, 0, there, [driver.Asked("Run it? [y/N]", "y")])
    assert "again" in again(machine, 1, there)
    machine.program("curl", "echo 'curl: (7) no answer'; exit 7")
    assert "healthz" in again(machine, 0, there)


def test_a_command_that_fails_before_the_pipe_is_seen(tmp_path, monkeypatch):
    """`curl | bash` ends well when curl fails: bash then has nothing to do."""
    machine, used = Pretend(tmp_path), []
    machine._ssh = ["ssh"]
    monkeypatch.setattr(driver, "use_terminal",
                        lambda command, *rest, **more: used.append(command) or driver.Finished(0, ""))
    machine.terminal("x", "false | true", [])
    remote = used[0][-1].replace("exec bash -lic", "exec bash -c")
    assert subprocess.run(["bash", "-c", remote]).returncode == 1


def secrets(machine, log="", journal=""):
    if log:
        machine.file(f"{HOME}/.local/state/teamai/install.log", "x" * 600 + log)
    if journal:
        machine.program("journalctl", f"echo '{'x' * 600}{journal}'")
    driver.look_for_secrets(machine, f"Open this link:\n{LINK}\n")
    return machine.wrong()


@pytest.mark.parametrize("end", ["", "\n"])
def test_a_token_in_the_log_or_the_journal_is_found(machine, end):
    machine.file(f"{HOME}/.config/harness/owner_token", TOKEN + end)
    machine.file(f"{HOME}/.config/harness/super/token", OTHER_TOKEN + end)
    assert not secrets(machine)
    for secret in (TOKEN, OTHER_TOKEN, LINK_TOKEN, machine.password):
        assert "install.log" in secrets(machine, log=f"it is {secret}.")
        machine.file(f"{HOME}/.local/state/teamai/install.log", "x" * 600)
        assert "journal" in secrets(machine, journal=f"it is {secret}.")
        machine.program("journalctl", f"echo {'x' * 600}")


def test_token_files_that_cannot_be_read_are_no_success(machine):
    assert "token files" in secrets(machine)


@pytest.mark.parametrize("image, files, loaded", [
    ("ubuntu-24.04", ["teamai-bwrap", "teamai-pasta"], ["teamai-bwrap", "teamai-pasta", "passt"]),
    ("ubuntu-26.04", ["bwrap-userns-restrict", "usr.bin.pasta"], ["bwrap", "unpriv_bwrap", "pasta"]),
    ("debian-13", ["usr.bin.pasta"], ["pasta", "passt"]), ("debian-12", ["usr.bin.passt"], ["passt"])])
def test_the_profiles_have_to_be_loaded_and_not_only_there(tmp_path, image, files, loaded):
    def look(names):
        machine.file(PROFILES, "".join(f"{name} (enforce)\n" for name in names))
        driver.look_at_apparmor(machine)
        return machine.wrong()

    machine = Pretend(tmp_path, image)
    for name in files:
        program = "bwrap" if "bwrap" in name else "passt" if "passt" in name else "pasta"
        machine.file(f"etc/apparmor.d/{name}", f"profile x /usr/bin/{program} {{\n}}\n")
    assert not look(loaded)
    assert "AppArmor" in look([])
    assert "AppArmor" in look(["something-else"])
    assert "AppArmor" in look(loaded[1:] if image.startswith("ubuntu") else ["bwrap-other"])
    (machine.folder / PROFILES).unlink()
    driver.look_at_apparmor(machine)
    assert "AppArmor" in machine.wrong()


def caps(machine, shown):
    machine.root = lambda script, **kw: shown
    driver.look_at_capabilities(machine)
    return machine.wrong()


def test_capabilities_check_fails_unless_they_are_dropped_and_the_block_holds(machine):
    assert not caps(machine, "CapEff 0000000000000000\nflush fail\nunshare fail\n")
    assert "capabilities" in caps(machine, "CapEff 0000000000000001\nflush fail\nunshare fail\n")
    assert "capabilities" in caps(machine, "CapEff 0000000000000000\nflush ok\nunshare fail\n")
    assert "capabilities" in caps(machine, "CapEff 0000000000000000\nflush fail\nunshare ok\n")
    assert "capabilities" in caps(machine, "a crash, no CapEff line\n")


@pytest.mark.parametrize("loginctl, good", [
    ("echo ' 1 1000 tester - 900 manager - no -'", True), ("true", True),
    ("echo ' 1 1000 tester - 900 manager - no -'; echo ' 3 1000 tester pts/0 901 user pts/0 no -'", False),
    ("echo 'Failed to connect to bus' >&2; exit 1", False)])
def test_nobody_logged_in_is_only_believed_from_a_loginctl_that_works(machine, loginctl, good):
    machine.program("loginctl", loginctl)
    driver.look_at_restart(machine, machine.root(driver.BOOT_PROBE))
    assert ("logged in" not in machine.wrong()) == good


# --- stopping a program, and the later scenarios' checks ---

def test_a_stop_happens_once_and_ctrl_c_reaches_the_program():
    typed = []
    stop = driver.Stop(lambda shown: "working" in shown, lambda type_: typed.append(type_(b"\x03")) and None)
    done = run("trap 'echo stopped; exit 130' INT; echo working; for i in $(seq 60); do sleep 1; done", stop=stop)
    assert done.code == 130 and "stopped" in done.text and typed == [1]


def test_a_program_whose_computer_is_gone_is_not_waited_for():
    began = time.monotonic()
    done = run('read -p "Go on? [y/N] " a; echo working; sleep 60', Answer(r"Go on\?", "y"),
               stop=driver.Stop(lambda shown: "working" in shown, lambda _: driver.GONE))
    assert done.code == driver.GONE and len(done.asked) == 1 and time.monotonic() - began < 20


def test_the_answer_to_a_menu_that_comes_back_can_be_another_one():
    done = run('for i in 1 2; do read -p "Which? [y/N] " a; echo "got $a"; done',
               Answer(r"Which\?", "y", limit=1), Answer(r"Which\?", "n", limit=1))
    assert "got y" in done.text and "got n" in done.text


@pytest.mark.parametrize("condition, code", [("True", 0), ("running('no-such-program-anywhere')", None), ("1/0", 1)],
                         ids=["comes", "never", "fails"])
def test_the_program_that_waits_for_a_moment_says_whether_it_came(condition, code):
    script = (driver.LOOK + driver.WATCH).replace("CONDITION", condition).replace("HOLD", "False").replace("+ 1800", "+ 0.2")
    done = subprocess.run([sys.executable, "-"], input=script, capture_output=True, text=True)
    assert (done.returncode == 0 and "seen" in done.stdout) == (code == 0), done


def test_what_a_person_has_must_all_be_there_and_the_same(machine):
    had = {"file": "a", "workflows": "example-loop made-by-the-person", "prices": "[7.77, 1.0]",
           "history": "run-1 completed 0a"}
    driver.compare(machine, "the same", had, dict(had))
    assert not machine.wrong()
    for after in ({**had, "file": "b"}, {name: had[name] for name in ("workflows", "prices", "history")}, {**had, "more": "c"}):
        driver.compare(machine, "the same", had, after)
        assert "the same" in machine.wrong()
    empty = {**had, "workflows": "example-loop"}  # nothing of the person was there to compare
    driver.compare(machine, "the same", empty, empty)
    assert "the same" in machine.wrong()


def test_operator_files_that_are_missing_or_have_other_rights_are_seen(machine):
    had = {"run": "f 755 a:b", "closed": "f 600 a:b"}
    for after, good in ((had, True), ({**had, "closed": "f 644 a:b"}, False), ({"run": had["run"]}, False)):
        machine.root = lambda script, after=after, **kw: ""
        driver_files, driver.operator_files = driver.operator_files, lambda m, after=after: after
        try:
            driver.compare_operator(machine, "now", had, wanted=2)
        finally:
            driver.operator_files = driver_files
        assert (not machine.wrong()) == good


def test_what_an_uninstall_leaves_is_seen(machine):
    def look(names, others=""):
        answers = iter(["\n".join(names), "", others])
        machine.root = lambda script, **kw: next(answers)
        driver.look_if_clean(machine, "now", {"/home/tester/.config/harness"}, may={"/home/tester/.local/share/teamai-backups"})
        return machine.wrong()

    assert not look(["/home/tester/.config/harness"])
    assert not look(["/home/tester/.config/harness", "/home/tester/.local/share/teamai-backups"])
    assert "kept" in look([])  # what the uninstaller promised to keep
    assert "only what" in look(["/etc/sudoers.d/harness-operator"])
    assert "no user" in look([], "harness-operator:x:990:")
    aside = "/home/tester/.config/.harness.teamai-20261223-020701-0.4.0"
    assert "only what" in look(["/home/tester/.config/harness", aside])
    machine.put_aside = frozenset({aside})
    assert not look(["/home/tester/.config/harness", aside]) and "kept" in look(["/home/tester/.config/harness"])


@pytest.mark.parametrize("scenario", ["uninstall", "cut_uninstall", "leftovers"])
def test_a_backup_that_an_uninstall_deleted_is_seen(machine, monkeypatch, tmp_path, scenario):
    """Each scenario on a machine where every step goes well. Only the backups are real, in a folder here."""
    backups = tmp_path / "teamai-backups"
    kept = "\n".join(sorted(driver.KEPT))

    def root(script, **kw):
        if script.startswith("find / "):
            return f"{kept}\n{driver.BACKUPS}" if backups.exists() else kept
        if driver.BACKUPS in script:
            return subprocess.run(["bash", "-c", script.replace(driver.BACKUPS, str(backups))],
                                  capture_output=True, text=True).stdout.strip()
        return "7" if script.startswith(("python3", "id -u")) else ""

    def set_up(change=lambda: None):
        def terminal(name, command, answers, **kw):
            change()
            return driver.Finished(driver.GONE if "stop" in kw else 0, "delete them with: sudo rm x\nIf that command is gone, "
                               "with:\n  sudo rm x\n", [])
        shutil.rmtree(backups, ignore_errors=True)
        for name in ("20261222-010101-0.3.1", "20261223-010101-0.4.0"):
            (backups / name).mkdir(parents=True)
            (backups / name / "harness.db").write_text("notes")
        machine.terminal = terminal
        machine.put_aside = machine.backups = frozenset()
        getattr(driver, scenario)(machine)
        return machine.wrong()

    machine.root = root
    for name in ("remember", "go_back", "switch_on"):
        setattr(machine, name, lambda *a: None)
    machine.cut_power_when = lambda condition: "stop"
    for name in ("be_installed", "belongings", "operator_files", "work_as_operator", "fail_in_sandbox", "make_large",
                 "look_at_archive", "be_back", "look_at_kept", "compare_operator", "healthy", "kept_folders"):
        monkeypatch.setattr(driver, name, lambda *a, **kw: [])
    monkeypatch.setattr(driver, "is_so", lambda *a: True)
    said = "every backup is kept"
    assert said not in set_up()
    assert said in set_up(lambda: shutil.rmtree(backups, ignore_errors=True))
    assert said in set_up(lambda: shutil.rmtree(backups / "20261222-010101-0.3.1", ignore_errors=True))
    assert said in set_up(lambda: (backups / "20261223-010101-0.4.0/harness.db").unlink(missing_ok=True))


def test_kept_folders_have_to_be_closed_to_the_old_number(machine):
    def look(folders, modes, tried):
        answers = iter([folders, modes, "someone", tried, "", ""] if folders else [folders, "someone", "", "", ""])
        machine.root = lambda script, **kw: next(answers)
        driver.look_at_kept(machine, "990", "now")
        return machine.wrong()

    one = "/var/lib/harness.kept-20261222-101010"
    assert not look(one, "700 root:root", "ls: cannot open directory: Permission denied")
    assert "kept" in look(one, "755 root:root", "ls: cannot open directory: Permission denied")
    assert "kept" in look(one, "700 root:root", "operator repos")
    assert "kept" in look("", "", "")


def test_a_cut_counts_only_when_its_state_outlived_the_power(machine):
    """What was not on the disk yet is gone after a restart, and the test would then try another state."""
    for shown, good in (("True", True), ("False", False), ("", False)):
        machine.root = lambda script, shown=shown, **kw: shown
        assert driver.is_so(machine, "phase() == 'start'", "after the cut") == good
        assert bool(machine.wrong()) != good


def test_what_was_made_since_a_cut_has_to_be_in_use_or_where_the_text_says(machine, tmp_path):
    names = driver.made_since("start")
    live, aside, elsewhere = (tmp_path / name for name in ("live", "aside", "elsewhere"))
    for folder in (live, aside, elsewhere):
        folder.mkdir()

    def look(place, text):
        for number, name in enumerate(names):
            (place / str(number)).write_text(name)
        driver.look_at_since(machine, names, text, "now", in_use=str(live))
        for file in place.iterdir():
            file.unlink()
        return machine.wrong()

    told = f"What was in /x until now is kept in {aside}. Delete it when you do not need it.\n"
    assert not look(live, "") and not look(aside, told)
    assert "since" in look(aside, "") and "since" in look(elsewhere, told)


@pytest.mark.parametrize("text, good", [
    ("The Operator is set up.", True), ("Then restart the backend.", False), ("Add to /opt/teamai/app/.env:", False)])
def test_manual_steps_that_the_installer_does_itself_are_seen(machine, text, good):
    driver.no_manual_steps(machine, text, "now")
    assert (not machine.wrong()) == good


def test_the_rights_of_the_work_folders_are_compared(machine):
    good = ("2770 tester:harness-operator /var/lib/harness/operator/own\n660 tester:harness-operator "
            "/var/lib/harness/operator/own/notes.md\n640 tester:harness-operator /var/lib/harness/operator/own/person.md\n"
            "a note of the Operator\nfrom the person")
    for shown, fine in ((good, True), (good.replace("660", "666"), False), (good.replace("2770 tester", "2770 root"), False)):
        answers = iter([shown, "writes\nreads"])
        machine.root = lambda script, **kw: next(answers)
        driver.look_at_work_folders(machine)
        assert (not machine.wrong()) == fine


def test_the_workflow_with_a_history_is_one_that_teamai_runs(settings):
    with TestClient(create_app(settings)) as app:
        app.headers["Authorization"] = f"Bearer {app.app.state.tokens.owner_token()}"
        made = app.post("/api/workflows/import", json=driver.RUNS)
        assert made.status_code == 201 and made.json()["slug"] == "has-a-history", made.text
        started = app.post("/api/workflows/has-a-history/runs", json={})
        assert started.status_code == 201, started.text


# --- a computer that is not as the installer left or expects it ---

OPEN_HOME = (f"Your home folder, {driver.HOME}, is open to all users of this computer.\n    chmod o-rwx -- {driver.HOME}\n"
             "Run it? [y/N]")
STAYS = "Your home folder stays open, so the Operator can read every file"


@pytest.mark.parametrize("wrong, seen", [
    ("", ""), ("claims", "is true after Enter"), ("silent", "asked once, after Enter"), ("closes", "is 755 after Enter"),
    ("stays", "is 750 after y"), ("denies", "is true after y"), ("fails", "ends well after Enter")])
def test_what_the_installer_does_and_says_of_an_open_home_is_seen(machine, monkeypatch, wrong, seen):
    state = {"closed": False}

    def terminal(name, command, answers, **kw):
        reply = next(a.reply for a in answers if a.question == driver.CLOSE_HOME)
        state["closed"] = (reply == "y" and wrong != "stays") or (not reply and wrong == "closes")
        says_closed = (reply == "y") != (wrong == ("denies" if reply else "claims"))
        asked = [] if wrong == "silent" and not reply else [driver.Asked(OPEN_HOME, reply)]
        return driver.Finished(int(wrong == "fails" and not reply), driver.CANNOT_READ if says_closed else STAYS, asked)
    machine.terminal = terminal
    machine.root = lambda script, **kw: ("750\nclosed" if state["closed"] else "755\ndear reader") if "stat -c" in script else ""
    for name in ("give_stand_in", "healthy", "run_again"):
        monkeypatch.setattr(driver, name, lambda *a, **kw: None)
    driver.home_755(machine)
    failed = machine.wrong()
    assert seen in failed and bool(failed) == bool(wrong)


@pytest.mark.parametrize("code, said, asked, changed, good", [
    (1, "x:\n  /a/teamai.service\nNothing was changed.", 0, "", True), (0, "x:\n  /a/teamai.service\nNothing was changed.", 0, "", False),
    (1, "Nothing was changed.", 0, "", False), (1, "x:\n  /a/teamai.service\nNothing was changed.", 1, "", False),
    (1, "x:\n  /a/teamai.service\nNothing was changed.", 0, "/opt/teamai", False)])
def test_an_install_that_does_not_stop_at_a_foreign_unit_is_seen(machine, code, said, asked, changed, good):
    machine.root = lambda script, **kw: changed if script.startswith("find / ") else ""
    machine.terminal = lambda *a: driver.Finished(code, said, [driver.Asked("Run it? [y/N]", "y")] * asked)
    driver.is_refused(machine, "x", "/a/teamai.service")
    assert (not machine.wrong()) == good


@pytest.mark.parametrize("wrong, seen", [("", ""), ("stopped", "neither stopped nor changed"), ("silent", "says that it left"),
                                         ("unused", "TeamAI uses it"), ("blames", "another program's")])
def test_what_happens_to_the_persons_unit_is_seen(machine, monkeypatch, wrong, seen):
    state = {"gone": False}
    monkeypatch.setattr(driver, "is_refused", lambda *a: "another program" if wrong == "blames" else
                        "To keep it, move it to another folder")
    monkeypatch.setattr(driver, "give_unit", lambda m, verb: "ActiveState=active\nMainPID=7")
    monkeypatch.setattr(driver, "unit_process", lambda m: "ActiveState=inactive\nMainPID=0" if wrong == "stopped" and state["gone"] else "ActiveState=active\nMainPID=7")
    for name in ("be_installed", "run_again", "look_if_clean", "look_what_has_to_stay"):
        monkeypatch.setattr(driver, name, lambda *a, **kw: None)

    def terminal(name, *a):
        state["gone"] = name == "unit-uninstall"
        left = "" if wrong == "silent" else f"This installer did not write {driver.UNITS}/teamai.service, so"
        return driver.Finished(0, f"TeamAI is removed. {left}")
    machine.terminal = terminal
    machine.root = lambda script, **kw: "" if wrong == "unused" else "Environment=OWN=1"
    driver.foreign_unit(machine)
    failed = machine.wrong()
    assert seen in failed and bool(failed) == bool(wrong)


@pytest.mark.parametrize("wrong, seen", [("", ""), ("tools", "tools answer"), ("record", "record has"), ("asked", "shown and allowed"),
                                         ("text", "another Python"), ("code", "ends well")])
def test_a_repair_that_did_not_happen_is_seen(machine, monkeypatch, wrong, seen):
    monkeypatch.setattr(driver, "mcp_answers", lambda m: wrong != "tools")
    monkeypatch.setattr(driver, "python_of", lambda m: ("3.13", "3.0" if wrong == "record" else "3.13"))
    for name in ("compare", "belongings", "compare_operator", "look_at_work_folders"):
        monkeypatch.setattr(driver, name, lambda *a, **kw: None)
    done = driver.Finished(int(wrong == "code"), "" if wrong == "text" else "This computer now has Python 3.13.",
                           [] if wrong == "asked" else [driver.Asked("sudo bash /x/setup-operator-user.sh\nRun it? [y/N]", "y")])
    driver.look_at_repair(machine, done, "now", {}, {})
    failed = machine.wrong()
    assert seen in failed and bool(failed) == bool(wrong)


@pytest.mark.parametrize("shown, good", [('{"tools": [{"inputSchema": {}}]}\nboth libraries', True), ("both libraries", False),
                                         ('{"tools": [{"inputSchema": {}}]}\nNo module named httpx', False)])
def test_tools_that_do_not_answer_are_seen(machine, shown, good):
    machine.root = lambda script, **kw: shown
    assert driver.mcp_answers(machine) == good


@pytest.mark.parametrize("wrong, seen", [("", ""), ("blames", "goes on and ends well"), ("torn", "whole again"), ("cut", "whole after a cut"),
                                         ("uninstall", "uninstall ends well")])
def test_a_torn_unit_that_stops_the_installer_is_seen(machine, monkeypatch, wrong, seen):
    whole = "[Unit]\nWantedBy=default.target"
    state = {"text": whole[:9] if wrong == "cut" else whole}

    def root(script, **kw):
        if script.startswith("truncate"):
            state["text"] = whole[:int(script.split()[2])]
            state["size"] = script.split()[2]
        return state["size"] if script.startswith("stat") else state["text"] if script.startswith("cat") else ""

    def terminal(name, command, answers, **kw):
        if "stop" in kw:
            return driver.Finished(driver.GONE, "")
        if wrong != "torn":
            state["text"] = whole[:9] if wrong == "cut" else whole
        bad = wrong == "uninstall" and name == "torn-uninstall"
        return driver.Finished(int(bad), "which this installer did not set up" if wrong == "blames" else "")
    machine.root, machine.terminal = root, terminal
    machine.cut_power_when, machine.cut_power, machine.switch_on = lambda condition: "stop", lambda: None, lambda: None
    for name in ("give_stand_in", "be_installed", "in_place", "look_what_has_to_stay", "look_if_clean", "is_so"):
        monkeypatch.setattr(driver, name, lambda *a, **kw: None)
    driver.torn_unit(machine)
    failed = machine.wrong()
    assert seen in failed and bool(failed) == bool(wrong)
