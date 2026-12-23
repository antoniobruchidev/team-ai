"""Opening files with no link on the way."""
import errno
import os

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
