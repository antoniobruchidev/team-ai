import pytest

from app.services.catalog import ServiceCatalog
from app.services.local import ServerServiceInfo, parse_server_address
from app.services.names import local_key_name
from app.store.secrets import SECRET_NAME


def test_server_address_rule():
    assert parse_server_address("127.0.0.1:6343") == ("127.0.0.1", 6343)
    assert parse_server_address("100.64.0.1:5368") == ("100.64.0.1", 5368)
    for bad in ("192.168.1.10:80", "203.0.113.5:80", "example.com:80", "127.0.0.1"):
        with pytest.raises(ValueError):
            parse_server_address(bad)
    assert parse_server_address("192.168.1.10:80", home_network=True) == ("192.168.1.10", 80)


def test_server_address_error_text_and_reserved_port():
    with pytest.raises(ValueError, match="the address must be on the server itself"):
        parse_server_address("203.0.113.5:80")
    assert parse_server_address("127.0.0.1:7440") == ("127.0.0.1", 7440)


def test_server_service_info_takes_a_tailnet_address():
    info = ServerServiceInfo(id="embed", address="100.64.0.1:5368")
    assert (info.host, info.port, info.key) == ("100.64.0.1", 5368, None)
    assert info.tests == "open"
    assert ServerServiceInfo(id="nas", address="192.168.1.10:80").host == "192.168.1.10"
    with pytest.raises(ValueError):
        ServerServiceInfo(id="x", address="203.0.113.5:80")


def test_local_key_name():
    assert local_key_name("site-qdrant") == "LOCAL_SERVICE_SITE_QDRANT"
    long = local_key_name("a" * 80)
    assert len(long) <= 64 and long.startswith("LOCAL_SERVICE_") and SECRET_NAME.match(long)
    assert len(long) == len("LOCAL_SERVICE_") + 24


def test_catalog_knows_an_absent_id(tmp_path):
    cat = ServiceCatalog(tmp_path / "s.yaml", tmp_path / "l.yaml")
    cat.absent = {"teamai-qdrant"}
    assert cat.knows_local("teamai-qdrant") and cat.find_local("teamai-qdrant") is None
    assert cat.local_of(["teamai-qdrant"]) == []
    other = ServiceCatalog(tmp_path / "s.yaml", tmp_path / "l.yaml")
    other.replace_with(cat)
    assert other.absent == {"teamai-qdrant"}
