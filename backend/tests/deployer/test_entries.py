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
