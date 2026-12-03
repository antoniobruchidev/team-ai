import pytest

from app.deployer.entries import ServiceEntry


def test_service_entry_rules():
    ServiceEntry(id="site-qdrant", address="127.0.0.1:6343", takes_key=True)
    ServiceEntry(id="embed", address="100.64.0.1:5368")
    ServiceEntry(id="teamai-qdrant", absent=True)
    for bad in (dict(id="x"), dict(id="x", absent=True, address="127.0.0.1:1"),
                dict(id="x", absent=True, takes_key=True), dict(id="x", address="192.168.1.10:80"),
                dict(id="Bad Id", address="127.0.0.1:1")):
        with pytest.raises(ValueError):
            ServiceEntry(**bad)


def test_server_view():
    from app.deployer.entries import ServerView, server_view
    m = {"local_services": ["a", "b", "c"]}
    rows = [{"id": "a", "address": "127.0.0.1:1", "takes_key": True, "absent": False},
            {"id": "c", "address": None, "takes_key": False, "absent": True},
            {"id": "zzz", "address": "127.0.0.1:9", "takes_key": False, "absent": False}]
    v = server_view(m, rows)
    assert v.services == {"a": {"address": "127.0.0.1:1", "key": True}}
    assert (v.absent, v.missing) == (["c"], ["b"])
    assert server_view({}, rows) == ServerView({}, [], [])


def test_local_view_reads_the_owners_catalog(tmp_path):
    from app.deployer.entries import local_view
    from app.services.catalog import ServiceCatalog
    local = tmp_path / "local.yaml"
    local.write_text("local_services:\n  site-qdrant: {address: '127.0.0.1:6343', key: QDRANT_KEY}\n"
                     "  embed: {address: '127.0.0.1:5368'}\n")
    cat = ServiceCatalog(tmp_path / "none.yaml", local)
    v = local_view({"local_services": ["embed", "site-qdrant", "gone"]}, cat)
    assert v.services == {"embed": {"address": "127.0.0.1:5368", "key": False},
                          "site-qdrant": {"address": "127.0.0.1:6343", "key": True}}
    assert (v.absent, v.missing) == ([], ["gone"])


def test_folder_entry_rules():
    from app.deployer.entries import FolderEntry
    assert FolderEntry(name="site-content", path="/srv/site/content/").path == "/srv/site/content"
    for bad in ("relative/path", "/", "/srv/../etc", "", "/" + "a" * 1024):
        with pytest.raises(ValueError):
            FolderEntry(name="x", path=bad)
    with pytest.raises(ValueError):
        FolderEntry(name="Bad Name", path="/srv")
