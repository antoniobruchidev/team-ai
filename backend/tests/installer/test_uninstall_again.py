"""Installing again after an uninstall, above all one that was cut off, and uninstalling after that. Nothing that is
left of the Operator may be deleted then, whatever the record says. The computer is the one of test_uninstall.py."""
import io
import itertools
import os
import shutil
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest

from app.installer import cli, service, subscription, uninstall
from app.installer.state import State
from app.installer.system import Declined, Result, StepFailed

from .test_uninstall import (  # noqa: F401 (some are fixtures)
    _here, ALL, allow, archives, assert_removed, come_back, Computer, contents, etc, everything, kept,
    lib, moved, paths, ran, ready, record, run, standing, tree, USER, user_gone, write)
from .test_upgrade import PowerCut, moments  # noqa: F401 (a fixture)


@pytest.fixture
def setup(ready, monkeypatch):
    """Installs with the step of the Operator, as `teamai setup` also runs it. Its script, as the real one,
    cannot make a user whose group is there. Without this fixture the step is left out: the answer was Later."""
    record(ready, agents=["claude"], operator_python=subscription.python_version())

    def script(sys, argv):
        script.runs += 1
        if script.problem:
            raise script.problem
        sys.moment()
        if USER not in etc(ready, "passwd").read_text():
            assert USER not in etc(ready, "group").read_text() and State.load(ready).archived == ""
            assert not lib(ready, f"{USER}/.claude").exists()  # nor any sign-in of an earlier user
            new_user(ready)
        sys.moment()
        for name in (USER, "harness/repos", "harness/operator"):
            lib(ready, name).mkdir(parents=True, exist_ok=True)
        if script.late_problem:
            raise script.late_problem
        sys.moment()
    script.runs, script.problem, script.late_problem = 0, None, None
    monkeypatch.setattr(subscription, "_run_setup", script)

    def step(ctx):
        ctx.state.agents = ["claude"]
        subscription.operator_setup(ctx.sys, ctx.paths, ctx.state)

    def run_it(box, command="install") -> int:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(cli, "STEPS", [*cli.STEPS, cli.Step("subscription", lambda ctx: False, step)])
            return run(box, command)
    run_it.script = script
    return run_it


def new_user(paths) -> None:
    write(etc(paths, "passwd"), f"root:x:0:0::/root:/bin/sh\n{USER}:x:991:991::/var/lib/{USER}:/bin/bash\n")
    group_is(paths, service.account())


def group_is(paths, members: str | None) -> None:
    ours = "" if members is None else f"{USER}:x:{os.getgid()}:{members}\n"
    write(etc(paths, "group"), f"root:x:0:\n{ours}")


def asked(box) -> int:
    return box.shown.count("Allow these commands?")


def cut_after_the_user(paths, number=0):
    with pytest.raises(PowerCut):
        run(Computer(paths, cut=number, late=True))


def later(paths) -> None:
    """Installs again, and leaves the subscription for later."""
    if not paths.app.exists():
        come_back(paths)
    box = Computer(paths, ())
    assert run(box, "install") == 0, box.shown
    assert ran(box, "sudo") == []
    record(paths, version="0.5.0")


def somewhere(paths, text: str) -> bool:
    """In a file of the Operator, wherever it is now, or in an archive."""
    return (any(path.read_text() == text for path in lib(paths).rglob("*") if path.is_file())
            or any(text in contents(archive).values() for archive in archives(paths, "*.tar*")))


def place(paths, name: str) -> Path:
    """Of something in the archive."""
    return lib(paths, f"{USER}/{name}" if name.startswith(".c") else f"harness/{name}")


def assert_whole(paths, held) -> None:
    for name, text in held.items():
        assert text is None or place(paths, name).read_text() == text, name
    for folder in ("harness", USER):
        assert not [path for path in lib(paths, folder).rglob("*") if path.is_file() and path.read_bytes() == b"LOGIN"]
    assert archives(paths) == [] and len(archives(paths, "*.tar.restored")) == 1


@pytest.fixture
def again(ready, tmp_path):
    """`again.keep()` notes how everything is; `again()` puts it back like that."""
    pattern, parts = tmp_path / "kept", ("home", "opt", "system")

    def put_back():
        for name in parts:
            shutil.rmtree(tmp_path / name, ignore_errors=True)
            shutil.copytree(pattern / name, tmp_path / name, symlinks=True)
        write(ready.command, service.command_text(ready))

    def keep():
        for name in parts:
            shutil.copytree(tmp_path / name, pattern / name, symlinks=True)
    put_back.keep = keep
    return put_back


def is_cut(moments, box, act) -> bool:
    moments[:] = [box]
    try:
        act(box)
        return False
    except PowerCut:
        return True
    finally:
        moments.clear()


@pytest.mark.parametrize("way", ["install", "setup"])
def test_the_archive_of_an_uninstall_that_was_given_up_is_never_restored(ready, setup, way):
    assert run(Computer(ready, results={"sudo userdel": Result(8, "", "busy")})) == 1
    assert len(archives(ready)) == 1 and State.load(ready).setup_pending  # its sudo rule is gone
    (lib(ready, "harness/repos/tool/main.py")).write_text("newer")
    shutil.rmtree(lib(ready, "harness/operator/flow"))
    box = Computer(ready, answers=())
    assert (run(box, "install") if way == "install" else setup(box)) == 0, box.shown
    assert archives(ready) == [] and len(archives(ready, "*.superseded")) == 1
    assert str(archives(ready, "*.superseded")[0]) in box.shown
    assert State.load(ready).archived == "" and not lib(ready, "harness/operator/flow").exists()


@pytest.mark.parametrize("way", ["setup", "uninstall"])
@pytest.mark.parametrize("cut", [0, 8])
def test_what_was_edited_after_a_reinstall_is_never_deleted(ready, setup, way, cut):
    """An uninstall is cut, TeamAI is installed again without the Operator, and used."""
    cut_after_the_user(ready, cut)
    later(ready)
    state = State.load(ready)
    assert state.archived == "" and state.to_restore == [archives(ready)[0].name]
    write(lib(ready, "harness/operator/flow/memory/MEMORY.md"), "edited")
    before = standing(ready)
    if way == "setup":
        box = Computer(ready, ["subscription", "y", "y", "nothing"])
        assert setup(box, "setup") == 0, box.shown
        assert lib(ready, "harness/operator/flow/memory/MEMORY.md").read_text() == "notes"
        assert "sign-ins" in box.shown
        assert all(str(folder.parent) in box.shown for folder in kept(ready))
    else:
        box = Computer(ready, running=False)
        assert run(box) == 0, box.shown
        assert_removed(ready)
    assert moved(ready) == before and ran(box, "sudo rm -rf") == []


@pytest.mark.parametrize("way", ["setup", "uninstall"])
@pytest.mark.parametrize("removed", [True, False])
def test_the_script_run_by_hand_in_between(ready, setup, way, removed):
    """After a reinstall. The person had to remove the group first. That Operator works, and its user may be removed
    by hand again."""
    cut_after_the_user(ready, 8)
    later(ready)
    new_user(ready)
    for name in (USER, "harness/repos", "harness/operator"):
        lib(ready, name).mkdir(parents=True, exist_ok=True)
    write(lib(ready, "harness/repos/tool/main.py"), "edited")
    if removed:
        user_gone(ready)
    before = standing(ready)
    box = Computer(ready, ["y", "y"] if way == "setup" else ALL, running=way == "setup")
    assert (setup(box) if way == "setup" else run(box)) == 0, box.shown
    if removed:
        assert moved(ready) == before
        assert ran(box, "sudo rm -rf") == []
    assert somewhere(ready, "edited") and somewhere(ready, "code")


@pytest.mark.parametrize("way", ["setup", "uninstall"])
def test_the_script_run_by_hand_before_any_command_of_teamai(ready, setup, way):
    cut_after_the_user(ready, 8)
    new_user(ready)
    write(lib(ready, "harness/repos/tool/main.py"), "edited")
    box = Computer(ready, () if way == "setup" else ALL, running=way == "setup")
    assert (setup(box) if way == "setup" else run(box)) == 0, box.shown
    [earlier] = archives(ready, "*.superseded")
    assert str(earlier) in box.shown and somewhere(ready, "edited")
    assert contents(earlier)["repos/tool/main.py"] == "code"


@pytest.mark.parametrize("then", ["setup", "later, setup", "later, uninstall"])
def test_an_install_after_a_cut_at_any_point_of_an_uninstall(ready, setup, again, moments, then):  # noqa: F811
    """`later`: the Operator's step comes only after TeamAI was used."""
    again.keep()
    number = half = 0
    while is_cut(moments, Computer(ready, cut=number), run):
        user = USER in etc(ready, "passwd").read_text()
        half += not user and lib(ready).exists() and not lib(ready, f"{USER}/.claude/projects/-opt/one.jsonl").exists()
        later(ready)
        assert State.load(ready).archived == ""
        notes = lib(ready, "harness/operator/flow/memory/MEMORY.md")
        edited = "later" in then and notes.exists()
        if edited:
            write(notes, "edited")
        left = {} if user else standing(ready)
        if "uninstall" in then:
            box = Computer(ready, running=False)
            assert run(box) == 0, box.shown
            assert_removed(ready)
        else:
            box = Computer(ready, ["y", "y"])
            assert setup(box) == 0, box.shown
            assert lib(ready, "harness/repos/tool/main.py").read_text() == "code"
            assert lib(ready, f"{USER}/.claude/projects/-opt/one.jsonl").read_text() == "talk"
            assert notes.read_text() == ("edited" if edited and user else "notes")
            assert lib(ready, f"{USER}/.claude/.credentials.json").exists() == user  # it stays with its user only
            state = State.load(ready)
            assert (state.to_restore, state.setup_pending) == ([], False) and archives(ready) == []
            assert len(archives(ready, "*.restored")) == (not user)
        assert moved(ready) == {name: held for name, held in left.items() if len(held) > 1}
        assert somewhere(ready, "code") and (not edited or somewhere(ready, "edited"))
        again()
        number += 1
    assert number > 60 and half > 10


@pytest.mark.parametrize("then", ["setup", "uninstall", "work, setup", "work, uninstall"])
def test_a_cut_at_any_point_of_the_install_after_it(ready, setup, again, moments, then):  # noqa: F811
    """`work`: what the new Operator made, before its user was removed by hand. No archive has that."""
    cut_after_the_user(ready, 8)
    again.keep()
    number = worked = 0
    while is_cut(moments, Computer(ready, ["y", "y"], cut=number), setup):
        work = "work" in then and USER in etc(ready, "passwd").read_text()
        if work:
            worked += 1
            write(lib(ready, "harness/repos/new/work.py"), "work")
            user_gone(ready)
            group_is(ready, None)
        if "uninstall" in then:
            box = Computer(ready, allow(ready), running=False)
            assert run(box) == 0, box.shown
            assert_removed(ready)
        else:
            box = Computer(ready, ["y", "y"])
            assert setup(box) == 0, box.shown
            assert work or lib(ready, "harness/repos/tool/main.py").read_text() == "code"
        assert not work or somewhere(ready, "work")
        assert any(contents(archive).get("repos/tool/main.py") == "code" for archive in archives(ready, "*.tar*"))
        assert archives(ready, "*.superseded") == []
        again()
        number += 1
    assert number > 15 and (worked > 3) == ("work" in then)


# user, archived, to_restore, folders, group: then what the setup asks and does, and what the uninstall does with
# the folders. The table in the task's report has the same rows.
ROWS = {
    "in use": ("there", "", False, "whole", "ours", 0, "goes on", "gone"),
    "given up": ("there", "good", True, "whole", "ours", 0, "superseded", "gone"),
    "setup stopped after useradd": ("there", "", True, "whole", "ours", 1, "restored", "gone"),
    "cut after userdel": ("absent", "good", True, "whole", "ours", 2, "restored", "gone"),
    "cut after groupdel": ("absent", "good", True, "whole", "none", 2, "restored", "gone"),
    "cut in rm": ("absent", "good", True, "partial", "none", 2, "restored", "gone"),
    "cut after rm": ("absent", "good", True, "absent", "none", 1, "restored", "gone"),
    "folders moved by hand": ("absent", "good", True, "absent", "ours", 2, "restored", "gone"),
    "damaged": ("absent", "damaged", True, "whole", "ours", 1, "goes on", "aside"),
    "damaged, cut in rm": ("absent", "damaged", True, "partial", "none", 1, "goes on", "aside"),
    "damaged, cut after rm": ("absent", "damaged", True, "absent", "none", 0, "goes on", "gone"),
    "cut after userdel, Later": ("absent", "", True, "whole", "ours", 2, "restored", "aside"),
    "cut in rm, Later": ("absent", "", True, "partial", "none", 2, "restored", "aside"),
    "a later user removed by hand, moved": ("absent", "", True, "absent", "ours", 2, "restored", "gone"),
    "uninstalled": ("absent", "", True, "absent", "none", 1, "restored", "gone"),
    "removed by hand, or delete cut after userdel": ("absent", "", False, "whole", "ours", 0, "stops", "aside"),
    "delete cut after groupdel": ("absent", "", False, "whole", "none", 1, "goes on", "aside"),
    "removed by hand, moved": ("absent", "", False, "absent", "ours", 0, "stops", "gone"),
    "first install": ("absent", "", False, "absent", "none", 0, "goes on", "gone"),
    "group with others": ("absent", "good", True, "whole", "shared", 0, "stops", "gone"),
    "group with others, moved": ("absent", "", True, "absent", "shared", 0, "stops", "gone")}


@pytest.fixture(params=ROWS)
def row(request, ready, setup):
    user, archived, to_restore, folders, group, *expected = ROWS[request.param]
    cut_after_the_user(ready)
    [archive] = archives(ready)
    if archived == "damaged":
        cut_short(archive)
    if not to_restore:
        archive.unlink()
    record(ready, archived=archive.name if archived else "", to_restore=[archive.name] if to_restore else [])
    if folders == "partial":
        shutil.rmtree(lib(ready, USER))
        lib(ready, "harness/repos/tool/main.py").unlink()
    elif folders == "absent":
        shutil.rmtree(lib(ready, USER))
        shutil.rmtree(lib(ready, "harness"))
    if user == "there":
        new_user(ready)
    group_is(ready, {"ours": service.account(), "none": None, "shared": f"{service.account()},other"}[group])
    return user, archived, to_restore, folders, group, *expected


def test_the_setup_in_every_state(ready, setup, row):
    user, _, to_restore, _, group, questions, result, _ = row
    before, folders = everything(ready.root.parent)["system"], standing(ready)
    box = Computer(ready, ["y"] * questions)
    if result == "stops":
        assert setup(box) == 1
        assert everything(ready.root.parent)["system"] == before and setup.script.runs == 0
        assert ran(box, "sudo") == [] and "Nothing was changed" in box.shown
        assert ("other is in it" in box.shown) == (group == "shared") and f"group {USER}" in box.shown
        assert "no uninstall" not in box.shown
        return
    assert setup(box) == 0, box.shown
    assert asked(box) == questions and setup.script.runs == 1 and ran(box, "sudo rm") == []
    assert (f"sudo groupdel {USER}" in box.calls) == (user == "absent" and group == "ours")
    assert moved(ready) == ({} if user == "there" else folders)
    state = State.load(ready)
    assert state.archived == "" and not state.setup_pending
    left = {"restored": "*.restored", "superseded": "*.superseded", "goes on": "*.tar"}[result]
    assert len(archives(ready, "*")) == len(archives(ready, left)) == to_restore
    assert state.to_restore == [archive.name for archive in archives(ready)]
    if result == "restored":
        assert lib(ready, "harness/repos/tool/main.py").read_text() == "code"
    asks, *after = box.shown.split("Allow these commands?")
    moves = [str(folder.parent) for folder in kept(ready)]
    assert ("may be newer than" in asks) == bool(moves) and all(name in asks for name in moves)
    assert "left from an uninstall" not in box.shown
    if moves and to_restore:  # also when the copy could not be read
        end = after[-1]
        assert "may be newer than" in end and all(name in end for name in moves)
        assert ("has to sign in again" in end) == (result == "restored")


@pytest.mark.parametrize("row", ["cut after userdel"], indirect=True)
def test_the_folders_are_named_after_a_later_restore_too(ready, setup, row):
    """The script failed after they were moved, so another run puts the copy back."""
    setup.script.late_problem = StepFailed("no network")
    assert setup(Computer(ready, ["y"])) == 1
    setup.script.late_problem = None
    box = Computer(ready, ["y"])
    assert setup(box) == 0, box.shown
    end = box.shown.split("Allow these commands?")[-1]
    assert "may be newer than" in end and all(str(folder.parent) in end for folder in kept(ready))


def test_the_uninstall_in_every_state(ready, row):
    user, archived, to_restore, *_, result = row
    before = standing(ready)
    box = Computer(ready, running=False)
    assert run(box) == 0, box.shown
    assert moved(ready) == (before if result == "aside" else {}) and ("no copy" in box.shown) == (result == "aside")
    assert_removed(ready)
    new, given_up = user == "there", user == "there" and archived == "good"
    assert len(archives(ready)) == to_restore + new - given_up and len(archives(ready, "*.superseded")) == given_up
    state = State.load(ready)
    assert state.archived == "" and state.to_restore == [archive.name for archive in archives(ready)]


def test_what_the_uninstall_says_in_every_state(ready, row):
    """What goes, and above all where the files are at the end."""
    user, archived, to_restore, folders, group, *_, result = row
    box = Computer(ready, running=False)
    assert run(box) == 0, box.shown
    listed, end = box.shown.split("Remove TeamAI from")[0], box.shown.split("TeamAI is removed. ")[1]
    goes, asks = listed.split("\n\n")[0], box.shown.split("Your data stays.")[1].split("type delete. ")[0]
    # `delete` takes the copies along
    without = user == "there" or archived == "good" or result == "aside"
    assert ("without a copy" in asks) == without
    # Nothing on this computer says whether what the last uninstall copied is anywhere else.
    only = user == "absent" and to_restore
    assert ("which may be the only ones" in listed) == only
    assert ("which may be the only copy" in asks) == (only and not without)
    assert (f"the Operator's user, {USER}, with its group" in goes) == ("are first copied" in goes) == (user == "there")
    assert (f"the Operator's group, {USER}" in goes) == (user == "absent" and group != "none")
    assert ("Removing the Operator's user." in box.shown) == (user == "there")
    asks = box.shown[:box.shown.index("Allow these commands?")].splitlines()
    [reasons] = [line for line in asks if "These commands need administrator rights" in line]
    parts = reasons.split("remove the Operator's sudo rule")[1].split("remove what else")[0]
    assert (" user" in parts) == (user == "there")
    assert ("move its folders aside" in reasons) == (result == "aside")
    current = user == "there" or archived == "good"  # in a tar file that this run made, or could rely on
    assert ("The Operator's files are in the tar files" in end) == (user == "there")
    assert ("This run did not make that copy" in end) == (user == "absent" and archived == "good")
    assert ("The Operator's current files are in" in end) == (result == "aside")
    earlier = to_restore and not current and result != "aside"
    assert ("Earlier copies of the Operator's files" in end) == earlier == ("They may be the only ones" in end)
    if result == "aside":
        asides = [str(folder.parent) for folder in kept(ready)]
        first = end.index("The Operator's current files are in")
        assert asides and all(name in end[first:] and name in listed for name in asides)
        assert "does not put them back" in end and "the only current copy" in end and "deleting them is final" in end
        assert "sudo rm" not in end and "teamai uninstall" not in end
        assert ("may not be readable" in end[first:]) == to_restore and "tar files" not in end[:first]
    assert "kept-" not in end or result == "aside"


def test_a_second_cut_does_not_make_an_archive_good_enough_to_delete_what_was_moved_aside(ready, setup):
    """The archive lacks the conversations, and the folder that would show it is gone. Nothing may advise then to
    delete the folders that have them."""
    cut_after_the_user(ready)
    [archive] = archives(ready)
    talk = lib(ready, f"{USER}.kept-20260101-000000/{USER}/.claude/projects/-opt/one.jsonl")
    write(talk, "talk")
    talk.parents[4].chmod(0o700)
    shutil.rmtree(lib(ready, USER))
    held = {name: text for name, text in contents(archive).items() if not name.startswith(".c")}
    with tarfile.open(archive, "w") as tar:
        for name, text in held.items():
            entry = tarfile.TarInfo(name)
            if text is None:
                entry.type = tarfile.DIRTYPE
            entry.size = len(text or "")
            tar.addfile(entry, io.BytesIO((text or "").encode()))
    box = Computer(ready, allow(ready), running=False)
    assert run(box) == 0, box.shown
    end = box.shown.split("TeamAI is removed. ")[1]
    assert str(talk.parents[4]) in end and "sudo rm" not in end
    assert "They may be the current ones, so deleting them is final" in end


@pytest.mark.parametrize("row", ["cut after userdel, Later", "damaged"], indirect=True)
@pytest.mark.parametrize("moves", [1, 2])
def test_files_that_a_cut_uninstall_moved_aside_are_still_the_current_ones(ready, row, moves):
    """The next run did not move them itself, and made no copy of them."""
    class Cut(Computer):
        def run(self, argv, **kwargs):
            result = super().run(argv, **kwargs)
            if len(ran(self, "sudo mv")) == moves:
                raise PowerCut
            return result
    with pytest.raises(PowerCut):
        run(Cut(ready, running=False))
    assert len(kept(ready)) == moves
    box = Computer(ready, allow(ready), running=False)
    assert run(box) == 0, box.shown
    end = box.shown.split("TeamAI is removed. ")[1]
    assert len(kept(ready)) == 2 and all(str(folder.parent) in end for folder in kept(ready))
    assert "sudo rm" not in end and "They may be the current ones, so deleting them is final" in end
    assert "The Operator's files are in the tar files" not in end


def test_the_uninstall_with_delete_in_every_state(ready, row):
    box = Computer(ready, ["y", "delete", "y"], running=False)
    assert run(box) == 0, box.shown
    assert_removed(ready)
    assert kept(ready) == [] and not ready.data.exists()
    assert "superseded" not in box.shown  # it would be gone
    assert "tar files" not in box.shown.split("type delete. ")[1]


def test_the_install_in_every_state(ready, row):
    """Its own part, before the step of the Operator."""
    user, archived, to_restore, *_ = row
    before = everything(ready.root.parent)["system"]
    box = Computer(ready, ())
    assert run(box, "install") == 0, box.shown
    assert everything(ready.root.parent)["system"] == before and ran(box, "sudo") == []
    given_up = user == "there" and archived == "good"
    state = State.load(ready)
    assert state.archived == "" and len(state.to_restore) == len(archives(ready)) == to_restore - given_up
    assert len(archives(ready, "*.superseded")) == given_up


@pytest.mark.parametrize("command", ["install", "setup", "recover", "finish-upgrade"])
@pytest.mark.parametrize("user", [True, False])
def test_an_uninstall_is_given_up_before_anything_else(ready, monkeypatch, command, user):
    """By every command that puts TeamAI to use."""
    if user:
        assert run(Computer(ready, results={"sudo userdel": Result(8, "", "busy")})) == 1
    else:
        cut_after_the_user(ready)
    seen = []
    monkeypatch.setitem(cli.COMMANDS, command, replace(cli.COMMANDS[command], run=lambda ctx: seen.append(
        (ctx.state.archived, State.load(ready).archived, len(ctx.state.to_restore))) or 0))
    assert run(Computer(ready, ()), command) == 0
    assert seen == [("", "", not user)]
    assert len(archives(ready)) == (not user) and len(archives(ready, "*.superseded")) == user


def test_what_only_looks_does_not_give_an_uninstall_up(ready):
    cut_after_the_user(ready)
    run(Computer(ready, ()), "status")
    assert State.load(ready).archived == archives(ready)[0].name


@pytest.mark.parametrize("way", ["setup", "uninstall"])
def test_an_older_archive_is_no_copy_of_a_later_operators_files(ready, setup, way):
    """The setup makes a new user and fails. That one works, and is removed by hand."""
    cut_after_the_user(ready)
    setup.script.late_problem = StepFailed("no network")
    assert setup(Computer(ready, ["y"])) == 1
    write(lib(ready, "harness/repos/tool/main.py"), "newer")  # the same names as in the archive
    write(lib(ready, f"{USER}/.claude/projects/-opt/one.jsonl"), "newer talk")
    user_gone(ready)
    before, setup.script.late_problem = standing(ready), None
    box = Computer(ready, ["y", "y"] if way == "setup" else allow(ready), running=way == "setup")
    assert (setup(box) if way == "setup" else run(box)) == 0, box.shown
    assert before in [{f.name: tree(f) for f in pair} for pair in itertools.product(
        *[[f for f in kept(ready) if f.name == name] for name in ("harness", USER)])]


@pytest.fixture
def closed(ready):
    """Closes the Operator's folders, and opens what is left of them afterwards, so that the tests' folder can go."""
    folders = [lib(ready, "harness/repos"), lib(ready, USER)]
    yield lambda: [folder.chmod(0) for folder in folders]
    for folder in [*folders, *lib(ready).glob("*.kept-*/harness/repos"), *lib(ready).glob(f"*.kept-*/{USER}")]:
        if folder.exists():
            folder.chmod(0o700)


def test_leftovers_that_the_person_cannot_look_into_are_moved(ready, setup, closed):
    cut_after_the_user(ready)
    held = contents(archives(ready)[0])
    closed()
    box = Computer(ready, ["y", "y"])
    assert setup(box) == 0, box.shown
    assert_whole(ready, held)
    commands = ran(box, "sudo mkdir", "sudo mv")
    home, harness = [folder.parent for folder in kept(ready)]
    assert sorted(commands) == sorted([
        f"sudo mkdir -m 700 -- {home} {harness}", f"sudo mv -T -- {lib(ready, 'harness')} {harness / 'harness'}",
        f"sudo mv -T -- {lib(ready, USER)} {home / USER}"])
    asks = box.shown.index("Allow these commands?")
    assert all(box.shown.index(command) < asks for command in commands)


@pytest.mark.parametrize("name", ["harness", "harness/repos", "harness/operator", "harness/repos/tool/photos", USER])
@pytest.mark.parametrize("way", ["mount", "link"])
def test_a_mount_or_a_link_is_not_moved(ready, setup, tmp_path, monkeypatch, name, way):
    cut_after_the_user(ready)
    folder = lib(ready, name)
    folder.mkdir(exist_ok=True)
    if way == "mount":
        monkeypatch.setattr(uninstall, "_mounts", lambda: [Path("/"), folder])
    else:
        folder.rename(tmp_path / "elsewhere")
        folder.symlink_to(tmp_path / "elsewhere")
    whole = way == "link" and "/" in name  # a link in there moves along, and is not followed
    before, elsewhere = tree(lib(ready)), tree(tmp_path / "elsewhere") if way == "link" else None
    box = Computer(ready, ["y", "y"] if whole else [])
    assert setup(box) == (not whole), box.shown
    if whole:
        assert [f for f in kept(ready) if f.name == "harness"][0].joinpath(*Path(name).parts[1:]).is_symlink()
    else:
        assert tree(lib(ready)) == before and ran(box, "sudo") == [] and setup.script.runs == 0
        assert str(folder) in box.shown and "Nothing was changed" in box.shown
    assert way == "mount" or tree(tmp_path / "elsewhere") == elsewhere


def spoil_header(archive: Path) -> None:
    """tarfile takes a header that it cannot read for the end."""
    with tarfile.open(archive) as tar:
        place = tar.getmembers()[-1].offset
    data = bytearray(archive.read_bytes())
    data[place:place + 100] = b"\xff" * 100
    archive.write_bytes(data)


def cut_short(archive: Path) -> None:
    with tarfile.open(archive) as tar:
        place = tar.getmembers()[-1].offset
    os.truncate(archive, place)


@pytest.mark.parametrize("spoil", [Path.unlink, spoil_header, cut_short,
                                   lambda archive: archive.write_bytes(b"x" * 5000)])
@pytest.mark.parametrize("way", ["setup", "uninstall"])
def test_leftovers_without_a_good_copy_are_moved_too(ready, setup, spoil, way):
    cut_after_the_user(ready)
    [archive] = archives(ready)
    spoil(archive)
    before = standing(ready)
    box = Computer(ready, ["y"] if way == "setup" else ALL, running=way == "setup")
    assert (setup(box) if way == "setup" else run(box)) == 0, box.shown
    assert moved(ready) == before
    if way == "setup":
        assert ("is not there" if spoil == Path.unlink else "cannot be read") in box.shown


@pytest.mark.parametrize("cut", [0, 1, 4])
def test_an_uninstall_with_delete_that_was_cut(ready, setup, cut):
    """There is no copy, and nothing on record. What the setup says is true all the same."""
    with pytest.raises(PowerCut):
        run(Computer(ready, ["y", "delete", "y"], cut=cut, late=True))
    before, group = standing(ready), USER in etc(ready, "group").read_text()
    if group:
        box = Computer(ready, [])
        assert setup(box) == 1 and standing(ready) == before and ran(box, "sudo") == []
        assert f"sudo groupdel {USER}" in box.shown and "no uninstall" not in box.shown
        group_is(ready, None)
    box = Computer(ready, ["y"])
    assert setup(box) == 0, box.shown
    assert moved(ready) == before


@pytest.mark.parametrize("refused", ["the leftovers", "the script"])
def test_a_refused_question(ready, setup, refused):
    cut_after_the_user(ready)
    system, before = tree(lib(ready).parents[1]), standing(ready)
    setup.script.problem = Declined("the script")
    assert setup(Computer(ready, ["n"] if refused == "the leftovers" else ["y"])) == 1
    assert setup.script.runs == (refused == "the script")
    if refused == "the leftovers":
        assert tree(lib(ready).parents[1]) == system
    [archive] = archives(ready)
    box = Computer(ready, ALL if refused == "the leftovers" else ["y", *ALL], running=False)
    assert run(box) == 0, box.shown  # the uninstall was given up, so nothing is deleted for its copy
    assert moved(ready) == before and archives(ready) == [archive]
    assert_removed(ready)


def test_a_setup_that_stops_after_it_made_the_user_still_gives_the_files_back(ready, setup):
    """The user on this computer is then a new one, not the one of the uninstall."""
    cut_after_the_user(ready)
    held = contents(archives(ready)[0])
    setup.script.late_problem = StepFailed("no network")
    assert setup(Computer(ready, ["y"])) == 1
    assert run(Computer(ready, answers=()), "install") == 0
    setup.script.late_problem = None
    assert setup(Computer(ready, ["y"])) == 0
    assert_whole(ready, held)


def test_an_uninstall_after_such_a_setup_keeps_both_copies(ready, setup):
    cut_after_the_user(ready)
    [first] = archives(ready)
    setup.script.late_problem = StepFailed("no network")
    assert setup(Computer(ready, ["y"])) == 1
    box = Computer(ready, ["y", *ALL], running=False)
    assert run(box) == 0, box.shown
    assert first in archives(ready) and len(archives(ready)) == 2
    assert_removed(ready)


@pytest.mark.parametrize("before", ["nothing", "empty", "uninstall"])
def test_an_ordinary_install_sees_no_new_question(ready, setup, before):
    if before == "uninstall":
        assert run(Computer(ready)) == 0
        come_back(ready)
        archives(ready)[0].unlink()  # so that the restore does not ask
    else:
        user_gone(ready)
        write(etc(ready, "group"), "root:x:0:\n")
        shutil.rmtree(lib(ready, "harness"))
        shutil.rmtree(lib(ready, USER))
        if before == "empty":  # as disks of their own are left
            lib(ready, "harness/repos/lost+found").mkdir(parents=True)
            lib(ready, USER).mkdir()
    box = Computer(ready, [])
    assert setup(box) == 0, box.shown
    assert setup.script.runs == 1 and ran(box, "sudo") == [] and kept(ready) == []
