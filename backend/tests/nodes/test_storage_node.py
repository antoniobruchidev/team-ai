import pytest
from pathlib import Path

from app.engine.codegate import CodeGate
from app.nodes.builtin import register_builtin
from app.nodes.builtin.storage import Storage, StorageConfig
from app.nodes.registry import Registry


def test_texts():
    s = Storage()
    assert s.code_texts(StorageConfig()) == ["storage:managed\ncap_gb:10"]
    t = s.code_texts(StorageConfig(kind="folder", path="/tmp/x/../media", access="read-write", cap_gb=2.5))
    assert t == ["storage:folder\npath:/tmp/media\naccess:read-write\ncap_gb:2.5"]


def test_ports():
    ins, outs = Storage().ports(StorageConfig())
    assert ins == [] and [(p.name, p.type) for p in outs] == [("files", "storage")]


def test_folder_problem():
    s = Storage()
    assert s.problems(StorageConfig(kind="folder", path=str(Path.home())))
    assert s.problems(StorageConfig(kind="folder", path=""))
    assert not s.problems(StorageConfig())


async def test_managed_text_default_approved():
    approved = []

    class Gate(CodeGate):
        def __init__(self):
            pass

        async def approve(self, texts, via):
            approved.extend(texts)

    reg = Registry()
    register_builtin(reg)
    await Gate().approve_builtin_defaults(reg)
    assert "storage:managed\ncap_gb:10" in approved


def test_cap_gb_must_be_positive_and_finite():
    import pytest
    from pydantic import ValidationError
    for bad in [0, -1, float("nan"), float("inf")]:
        with pytest.raises(ValidationError):
            StorageConfig(cap_gb=bad)
    assert StorageConfig(cap_gb=0.5).cap_gb == 0.5


def test_a_server_storage_is_read_only():
    StorageConfig(kind="server", server="srv", folder="site-content")
    with pytest.raises(ValueError, match="read-only"):
        StorageConfig(kind="server", server="srv", folder="site-content", access="read-write")


def test_server_storage_code_text_names_server_and_folder():
    assert Storage().code_texts(StorageConfig(kind="server", server="srv", folder="c")) == \
        ["storage:server\nserver:srv\nfolder:c\ncap_gb:10"]


def test_server_storage_problem():
    s = Storage()
    assert not s.problems(StorageConfig(kind="server", server="srv", folder="c"))
    for cfg in (StorageConfig(kind="server", folder="c"), StorageConfig(kind="server", server="srv")):
        assert s.problems(cfg) == ["storage: choose a server and one of its folders"]
