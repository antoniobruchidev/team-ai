"""Opening files with no link on the way."""
import errno
import os
import sys

import pytest

from app import nolinks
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
    with nolinks.open_file(tree / "a/b/f") as f:
        assert f.read() == b"x"
    for path in ("folder-link/b/f", "a/b/file-link"):
        with pytest.raises(OSError) as e:
            nolinks.open_file(tree / path)
        assert e.value.errno == errno.ELOOP
    for path in ("a", "a/fifo", "a/b/f/g", "nothing/f"):
        with pytest.raises(OSError):
            nolinks.open_file(tree / path)


def test_folders_are_made_through_no_link(tree):
    nolinks.make_folders(tree / "a/new/deep")
    nolinks.make_folders(tree / "a/new/deep")
    assert (tree / "a/new/deep").is_dir()
    with pytest.raises(OSError):
        nolinks.make_folders(tree / "folder-link/other")
    assert not (tree / "a/other").exists()


def test_a_file_is_put_in_place_of_a_link_not_through_it(tree):
    with nolinks.folder(tree / "a/b") as fd:
        nolinks.write_file(fd, "file-link", b"new", ".tmp-")
    assert (tree / "a/b/f").read_text() == "x" and (tree / "a/b/file-link").read_text() == "new"
    assert sorted(os.listdir(tree / "a/b")) == ["f", "file-link"]


def test_the_walk_gives_files_only_and_follows_no_link(tree):
    assert [p for p, _ in nolinks.walk(tree)] == ["a/b/f"]
    assert list(nolinks.walk(tree / "folder-link")) == [] == list(nolinks.walk(tree / "nothing"))


@pytest.mark.skipif(not hasattr(os, "O_PATH"), reason="Linux only")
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
    list(nolinks.walk(tree))
    with pytest.raises(OSError):
        nolinks.make_folders(tree / "folder-link/other")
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
    before, most, seen = len(os.listdir("/dev/fd")), 0, []
    for path, _ in nolinks.walk(root):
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
        assert sum(1 for _ in nolinks.walk(root)) == 1800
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
    for path, _ in nolinks.walk(root):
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
    files = nolinks.walk(root)
    for _ in range(60):
        next(files)
    files.close()
    assert len(os.listdir("/dev/fd")) == before
