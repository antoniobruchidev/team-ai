"""Opening files with no link on the way."""
import errno
import gc
import os
import stat
import sys
import warnings

import pytest

from app import nolinks
from app.nolinks import Folder
from app.sandbox.paths import open_mount


@pytest.fixture
def tree(tmp_path):
    top = tmp_path.resolve() / "top"
    (top / "a/b").mkdir(parents=True)
    (top / "a/b/f").write_text("x")
    (top / "folder-link").symlink_to("a")
    (top / "a/b/file-link").symlink_to("f")
    os.mkfifo(top / "a/fifo")
    return top


def test_a_file_opens_only_with_no_link_on_the_way(tree):
    with Folder(tree) as top:
        with top.open_file("a/b/f") as f:
            assert f.read() == b"x"
        for path in ("folder-link/b/f", "a/b/file-link"):
            with pytest.raises(OSError) as e:
                top.open_file(path)
            assert e.value.errno == errno.ELOOP
            with top.open_file(top.resolve(path)) as f:  # a link that leads to something in the folder
                assert f.read() == b"x"
        for path in ("a", "a/fifo", "a/b/f/g", "nothing/f", "../top/a/b/f", ""):
            with pytest.raises(OSError):
                top.open_file(path)


def test_a_folder_opens_only_with_no_link_on_the_way(tree):
    for path in ("folder-link", "folder-link/b", "a/b/f", "nothing"):
        with pytest.raises(OSError):
            Folder(tree / path)
    before = len(os.listdir("/dev/fd"))
    with Folder(tree) as top, top.sub("a/b") as below:
        assert below.names() and below.path == tree / "a/b"
    Folder(tree)  # not closed: it goes with the object
    assert len(os.listdir("/dev/fd")) == before


def test_what_a_path_resolves_to(tree, tmp_path):
    (tree / "up").symlink_to("a/b/../../a")
    (tree / "whole").symlink_to(tree / "a")
    (tree / "out").symlink_to("..")
    (tree / "out-and-in").symlink_to("../top/a")
    (tree / "etc").symlink_to("/etc")
    (tree / "loop").symlink_to("loop")
    (tree / "sly").symlink_to(f"{tree}/../secret")
    top = Folder(tree)
    for path, real in (("a//b/./f", "a/b/f"), ("up/b", "a/b"), ("whole/b/file-link", "a/b/f"), ("a/..", ""),
                       ("not/there", "not/there"), ("a/b/../b", "a/b")):
        assert top.resolve(path) == real, path
    for path in ("..", "a/../..", "out", "etc/passwd", "loop", "/a", "sly", "a\0b"):
        with pytest.raises(OSError):
            top.resolve(path)
    assert top.place("whole/b/file-link") == "a/b/file-link" and top.place("etc") == "etc"
    for path in ("", "a/..", ".", "etc/new", "/a", "a\0b"):
        with pytest.raises(OSError):
            top.place(path)


def test_an_open_folder_stays_the_one_that_was_opened(tree, tmp_path):
    """The path leads somewhere else later: everything still happens in the folder that was opened."""
    other = tmp_path / "other"
    (other / "b").mkdir(parents=True)
    (other / "b/f").write_text("private")
    folder = Folder(tree / "a")
    (tree / "a").rename(tree / "moved")
    (tree / "a").symlink_to(other)
    with folder.open_file(folder.resolve("b/f")) as f:
        assert f.read() == b"x"
    with folder.sub("b") as b:
        b.write_file("new", b"new", ".tmp-")
        assert b.look("f").st_size == 1 and b.drop("f")
    assert sorted(p for p, _ in folder.walk()) == ["b/new"] and folder.size() == 3
    assert (tree / "moved/b/new").exists() and os.listdir(other / "b") == ["f"]
    with pytest.raises(OSError):
        Folder(tree / "a")


def test_the_names_given_to_a_folder_are_no_paths(tree):
    top = Folder(tree)
    for do in (top.look, top.drop, top.drop_tree, top.touch, top.new_file, lambda n: top.append(n, b""),
               lambda n: top.rename("a", n), lambda n: top.rename(n, "x"), lambda n: top.write_file(n, b"", ".tmp-")):
        for name in ("a/b", "../x", "/etc/x"):
            with pytest.raises(OSError):
                do(name)
    for name in ("", ".", ".."):
        with pytest.raises(OSError):
            top.drop(name)
    assert sorted(os.listdir(tree)) == ["a", "folder-link"]


def test_folders_are_made_through_no_link(tree):
    top = Folder(tree)
    for _ in range(2):
        assert top.sub("a/new/deep", make=True).path == tree / "a/new/deep"
    assert (tree / "a/new/deep").is_dir()
    with pytest.raises(OSError):
        top.sub("folder-link/other", make=True)
    assert not (tree / "a/other").exists()


def test_a_file_is_put_in_place_of_a_link_not_through_it(tree):
    with Folder(tree / "a/b") as folder:
        with pytest.raises(OSError):
            folder.append("file-link", b"more")
        folder.write_file("file-link", b"new", ".tmp-")
    assert (tree / "a/b/f").read_text() == "x" and (tree / "a/b/file-link").read_text() == "new"
    assert sorted(os.listdir(tree / "a/b")) == ["f", "file-link"]


def test_the_walk_gives_files_only_and_follows_no_link(tree):
    top = Folder(tree)
    assert [p for p, _ in top.walk()] == ["a/b/f"] and top.size() == 1
    assert sorted(p for p, _ in top.walk(others=True)) == ["a/b/f", "a/b/file-link", "a/fifo", "folder-link"]


def test_a_mount_is_a_folder_or_a_file_with_no_link_on_the_way(tree):
    for path in ("a", "a/b/f", "a/fifo"):
        os.close(open_mount(tree / path))
    for path in ("folder-link", "folder-link/b", "a/b/file-link"):
        with pytest.raises(OSError) as e:
            open_mount(tree / path)
        assert e.value.errno == errno.ELOOP


def test_no_descriptor_is_left_open(tree):
    before = len(os.listdir("/dev/fd"))
    test_a_file_opens_only_with_no_link_on_the_way(tree)
    list(Folder(tree).walk())
    with Folder(tree) as top, pytest.raises(OSError):
        top.sub("folder-link/other", make=True)
    assert len(os.listdir("/dev/fd")) == before


def _deep(root, depth, leaves=0):
    """root/d/d/d..., a file of one byte in each, and `leaves` folders at the bottom."""
    root.mkdir()
    fd = os.open(root, os.O_RDONLY)
    for _ in range(depth):
        os.mkdir("d", dir_fd=fd)
        os.mkdir("other", dir_fd=fd)  # still to do on the way up again
        for name in ("d", "other"):
            below = os.open(name, os.O_RDONLY, dir_fd=fd)
            with open(os.open("f", os.O_CREAT | os.O_WRONLY, dir_fd=below), "w") as f:
                f.write("x")
            if name == "other":
                os.close(below)
            else:
                nxt = below
        os.close(fd)
        fd = nxt
    for n in range(leaves):
        os.mkdir(str(n), dir_fd=fd)
    os.close(fd)


def test_a_deep_tree_is_walked_whole_with_few_folders_open(tmp_path):
    root = tmp_path.resolve() / "deep"
    _deep(root, 300)
    gc.collect()  # what earlier tests left open closes now, not while this one counts
    before, most, seen = len(os.listdir("/dev/fd")), 0, []
    for path, _ in Folder(root).walk():
        seen.append(path)
        most = max(most, len(os.listdir("/dev/fd")))
    assert len(seen) == len(set(seen)) == 600 and most - before <= nolinks.HELD + 5
    assert all((root / p).is_file() for p in seen)
    assert len(os.listdir("/dev/fd")) == before


def test_a_deep_tree_costs_no_more_opens_than_a_flat_one(tmp_path):
    root = tmp_path.resolve() / "deep"
    _deep(root, 900, leaves=2000)
    opened = 0

    def count(event, args):
        nonlocal opened
        opened += counting and event == "open"

    counting = True
    sys.addaudithook(count)
    try:
        assert sum(1 for _ in Folder(root).walk()) == 1800
    finally:
        counting = False
    assert opened < 5 * (2000 + 1800)  # two or three for each folder; by the path from the top it is 900


def test_a_folder_moved_during_the_walk_leads_nowhere_else(tmp_path, monkeypatch):
    """A folder that is closed for a while and moved out is not taken for the folder above it now."""
    monkeypatch.setattr(nolinks, "HELD", 2)
    root, away = tmp_path.resolve() / "deep", tmp_path.resolve() / "away"
    _deep(root, 12)
    away.mkdir()
    (away / "secret").write_text("x")
    (away / "folder").mkdir()
    (away / "folder/secret").write_text("x")
    seen, moved = [], False
    before = len(os.listdir("/dev/fd"))
    for path, _ in Folder(root).walk():
        seen.append(path)
        if not moved and path.count("/") > 8:
            os.rename(root / "d/d/d/d/d/d", away / "d")
            moved = True
    assert moved and not [p for p in seen if "secret" in p]
    assert len(os.listdir("/dev/fd")) == before


def test_the_walk_can_be_left_halfway(tmp_path):
    root = tmp_path.resolve() / "deep"
    _deep(root, 50)
    before = len(os.listdir("/dev/fd"))
    files = Folder(root).walk()
    for _ in range(60):
        next(files)
    files.close()
    assert len(os.listdir("/dev/fd")) == before


def test_a_real_path_never_has_a_link_left_on_it(tmp_path, monkeypatch):
    """Python 3.13 takes the name as it is when a link becomes a folder during the call; it can be a link again."""
    top = tmp_path.resolve()
    (top / "folder").mkdir()
    (top / "l").symlink_to("folder")
    real, calls = os.path.realpath, []

    def realpath(path):
        calls.append(path)
        return os.fspath(path) if len(calls) == 1 else real(path)

    monkeypatch.setattr(os.path, "realpath", realpath)
    assert nolinks.real_path(top / "l") == top / "folder" and len(calls) > 2
    monkeypatch.setattr(os.path, "realpath", lambda p: f"{p}x")  # never the same twice
    with pytest.raises(nolinks.PathChanged, match="keeps changing"):
        nolinks.real_path(top / "l")


def test_as_written_resolves_only_links_that_no_run_can_make(tmp_path, monkeypatch):
    from app import nolinks
    top = tmp_path.resolve()
    (top / "var/home/me").mkdir(parents=True)
    (top / "home").symlink_to("var/home")
    (top / "abs").symlink_to(top / "home")
    (top / "up").symlink_to("var/../var/home")
    (top / "loop").symlink_to("loop")
    (top / "var/home/me/l").symlink_to(top / "var")
    root = {"/", *map(str, top.parents), str(top), str(top / "var")}
    monkeypatch.setattr(nolinks, "_only_root_writes", lambda f: f in root)
    for given, found in {"home/me/x": "var/home/me/x", "abs/me": "var/home/me", "up": "var/home", "home/me/l/x": "var/home/me/l/x",
                         "none/x": "none/x", "home/me/../me/": "var/home/me"}.items():
        assert nolinks.as_written(f"{top}/{given}") == top / found, given
    assert nolinks.as_written(f"/{top}/home") == top / "var/home"
    assert nolinks.as_written(top / "loop/x").is_absolute()  # it ends
    root.clear()
    assert nolinks.as_written(top / "home/me") == top / "home/me"


def test_who_may_write_in_a_folder(tmp_path, monkeypatch):
    from app import nolinks
    assert nolinks._only_root_writes("/") and nolinks._only_root_writes("/usr")
    assert not any(map(nolinks._only_root_writes, (os.path.realpath("/tmp"), str(tmp_path), "/none")))
    monkeypatch.setattr(os, "geteuid", lambda: 0)  # a run is root too then
    assert not nolinks._only_root_writes("/")


# --- a Mac's disk: one folder has several spellings ---

DATA = "/System/Volumes/Data"


@pytest.fixture
def mac_disk(monkeypatch):
    """A disk like a Mac's: it does not tell capitals apart, and shows everything a second time under DATA."""
    def name_on_disk(path):
        at = "/"
        for name in [p for p in path.removeprefix(DATA).split("/") if p]:
            found = next((e for e in sorted(os.listdir(at)) if e.lower() == name.lower()), None)
            if found is None:
                raise FileNotFoundError(errno.ENOENT, "nothing there", path)
            at = os.path.join(at, found)
            if os.path.islink(at):
                raise OSError(errno.ELOOP, "a link", path)
        return at

    monkeypatch.setattr(nolinks, "MAC", True)
    monkeypatch.setattr(nolinks, "_name_on_disk", name_on_disk)
    return name_on_disk


def test_a_folder_has_one_spelling_on_a_mac(tmp_path, mac_disk):
    top = tmp_path.resolve()
    (top / "Work/Films").mkdir(parents=True)
    for other in (f"{top}/work/FILMS", str(top).upper() + "/WORK/films", f"{DATA}{top}/work/films", f"{top}/Work/Films"):
        assert nolinks.real_path(other) == top / "Work/Films", other
    assert nolinks.real_path(f"{top}/work/New/Folder") == top / "Work/New/Folder"  # not there yet: as given
    assert nolinks.real_path("/no/such") == nolinks.Path("/no/such")


def test_a_link_put_there_during_the_look_is_not_followed_on_a_mac(tmp_path, mac_disk, monkeypatch):
    top, looks = tmp_path.resolve(), []
    (top / "store").mkdir()
    (top / "other").mkdir()

    def name_on_disk(path):
        looks.append(path)
        if len(looks) == 1:
            (top / "store").rmdir()
            (top / "store").symlink_to("other")
        return mac_disk(path)

    monkeypatch.setattr(nolinks, "_name_on_disk", name_on_disk)
    assert nolinks.real_path(top / "store") == top / "other" and len(looks) == 2


def test_as_written_never_asks_the_disk_where_a_run_may_write(tmp_path, mac_disk, monkeypatch):
    """A run can give a folder's name other capitals. What the owner wrote must stay the same text then."""
    top = tmp_path.resolve()
    (top / "Users/me/Films").mkdir(parents=True)
    root = {"/", *map(str, top.parents), str(top), str(top / "Users")}
    monkeypatch.setattr(nolinks, "_only_root_writes", lambda f: f in root)
    for given, found in {"users/ME/films": "Users/me/films", "Users/me/Films": "Users/me/Films", "users/you/x": "Users/you/x"}.items():
        assert nolinks.as_written(top / given) == top / found, given
    assert nolinks.as_written(top / "Users/me/Films") == nolinks.real_path(top / "users/me/films")


def test_no_path_leads_up_and_out_on_a_mac(tree, monkeypatch):
    """There the path is opened in one step, and macOS takes '..' for no link."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(nolinks, "NOFOLLOW_ANY", 0 if hasattr(os, "O_PATH") else nolinks.NOFOLLOW_ANY)
    with Folder(tree) as top:
        with top.open_file("a/b/f") as f:
            assert f.read() == b"x"
        for path in ("../top/a/b/f", "a/../a/b/f", ".."):
            with pytest.raises(OSError):
                top.open_file(path)


@pytest.mark.skipif(sys.platform != "darwin", reason="asks macOS itself")
def test_a_folder_has_one_spelling_on_a_real_mac(tmp_path):
    lib = nolinks.Path.home() / "Library"
    for other in (str(lib).lower(), str(lib).upper(), DATA + str(lib)):
        if os.path.exists(other):
            assert nolinks.real_path(other) == lib, other
            assert nolinks.real_path(other + "/no/such") == lib / "no/such", other
    for other in ("/USERS", "/users"):
        if os.path.exists(other):
            assert nolinks.as_written(other) == nolinks.Path("/Users"), other
    # The disk's second place is spelled as the first only when nobody but root can change what is on the way.
    way = [os.lstat(p) for p in ("/System", "/System/Volumes", DATA)]
    warnings.warn(f"{DATA}: " + ", ".join(f"{stat.filemode(st.st_mode)} {st.st_uid}:{st.st_gid}" for st in way))
    closed = all(st.st_uid == 0 and not st.st_mode & 0o022 for st in way)
    assert nolinks.as_written(DATA + "/Users") == nolinks.Path("/Users" if closed else DATA + "/Users")
    assert nolinks.real_path(DATA + "/Users") == nolinks.Path("/Users")
    assert nolinks.as_written("/tmp/x") == nolinks.real_path("/tmp/x") == nolinks.Path("/private/tmp/x")
    # A file with two names has no one name: it keeps the one it was asked by.
    (tmp_path / "one").write_text("x")
    os.link(tmp_path / "one", tmp_path / "two")
    for name in ("one", "two"):
        assert nolinks.real_path(tmp_path / name).name == name
