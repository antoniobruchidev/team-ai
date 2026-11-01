"""The unhost node: drops a hosted clip when the owner's Display action matches keep_label."""

import asyncio

import pytest

from app.nodes.base import NodeError, StorageMount
from app.nodes.builtin.unhost import Unhost

NAME = "a" * 64 + ".mp4"


class Ctx:
    def __init__(self, mounts):
        self._mounts = mounts

    def storage_mounts(self, node_type, config):
        return list(self._mounts)


@pytest.fixture
def hosted(tmp_path):
    d = tmp_path / "hosted"
    d.mkdir()
    (d / NAME).write_bytes(b"clip")
    return d


def run(hosted, result, action, writable=True, **cfg):
    node = Unhost()
    config = node.Config(**cfg)
    mount = StorageMount("hosted", hosted, "/storage/hosted", writable, 1024, "folder", storage_id="s")
    inputs = {"result": result, "action": action}
    return asyncio.run(node.run(Ctx([mount]), inputs, config))


def test_keep_removes_the_hosted_clip(hosted):
    assert run(hosted, {"hosted_name": NAME}, "keep") == {"removed": True}
    assert not (hosted / NAME).exists()


def test_action_is_compared_exactly_after_strip(hosted):
    assert run(hosted, {"hosted_name": NAME}, "  keep \n") == {"removed": True}


def test_other_action_keeps_it(hosted):
    assert run(hosted, {"hosted_name": NAME}, "Keep") == {"removed": False}
    assert run(hosted, {"hosted_name": NAME}, "discard") == {"removed": False}
    assert (hosted / NAME).exists()


def test_custom_keep_label(hosted):
    assert run(hosted, {"hosted_name": NAME}, "drop", keep_label="drop") == {"removed": True}


@pytest.mark.parametrize("result", [None, {}, {"hosted_name": None}, {"hosted_name": 5}, "x", {"hosted_name": ["a"]}])
def test_no_hosted_name_is_a_no_op(hosted, result):
    assert run(hosted, result, "keep") == {"removed": False}
    assert (hosted / NAME).exists()


def test_missing_file_does_not_raise(hosted):
    assert run(hosted, {"hosted_name": "b" * 64 + ".mp4"}, "keep") == {"removed": False}


def test_hostile_name_deletes_nothing_outside_hosted(tmp_path, hosted):
    victim = tmp_path / "x.png"
    victim.write_bytes(b"private")
    for bad in ("../x.png", "/etc/passwd", str(victim), "..\\x.png", "sub/../../x.png"):
        assert run(hosted, {"hosted_name": bad}, "keep") == {"removed": False}
    assert victim.read_bytes() == b"private"
    assert (hosted / NAME).exists()


def test_read_only_mount_is_refused(hosted):
    with pytest.raises(NodeError):
        run(hosted, {"hosted_name": NAME}, "keep", writable=False)
    assert (hosted / NAME).exists()


def test_node_shape():
    n = Unhost()
    assert (n.name, n.family) == ("unhost", "media")
    assert n.effect(n.Config()) == "read"
    assert n.Config().keep_label == "keep"
