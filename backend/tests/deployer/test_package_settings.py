"""The package's whole settings.json: the fields every deploy writes, and the services and folders only
for a package that names them."""

from app.deployer.entries import ServerView
from app.deployer.package_settings import settings_file


def _file(**kw):
    args = {"listen": ["127.0.0.1:7450"], "teamai_url": "https://t.example", "instance": "srv-x",
            "agents": None, "manifest": {"slug": "x"}, "view": ServerView({}, [], [])}
    return settings_file(**{**args, **kw})


def test_settings_file_without_local_services_has_no_new_fields():
    s = _file()
    assert set(s) == {"listen", "heartbeat_s", "teamai", "agents"}
    assert s == {"listen": ["127.0.0.1:7450"], "heartbeat_s": 300,
                 "teamai": {"url": "https://t.example", "instance": "srv-x"}, "agents": None}


def test_settings_file_with_local_services():
    view = ServerView({"site-qdrant": {"address": "127.0.0.1:6343", "key": True}}, ["teamai-qdrant"], [])
    s = _file(manifest={"local_services": ["site-qdrant", "teamai-qdrant"]}, view=view)
    assert s["local_services"] == {"site-qdrant": {"address": "127.0.0.1:6343", "key": True}}
    assert s["local_services_absent"] == ["teamai-qdrant"]
    assert "folders" not in s


def test_settings_file_leaves_out_an_id_the_server_does_not_list():
    view = ServerView({}, [], ["gone"])
    s = _file(manifest={"local_services": ["gone"]}, view=view)
    assert s["local_services"] == {} and s["local_services_absent"] == []


def test_settings_file_folders_only_when_the_manifest_names_them():
    assert "folders" not in _file(folders={"in": "/srv/in"})
    assert _file(manifest={"folders": ["in"]})["folders"] == {}
    assert _file(manifest={"folders": ["in"]}, folders={"in": "/srv/in"})["folders"] == {"in": "/srv/in"}
