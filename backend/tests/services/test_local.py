import pytest
from pydantic import ValidationError

from app.services.local import (
    LocalServiceInfo,
    parse_address,
    run_problem,
    test_problem,
    where,
)


def test_parse_address_takes_ipv4_ipv6_and_localhost():
    assert parse_address("127.0.0.1:6379") == ("127.0.0.1", 6379)
    assert parse_address("[::1]:6333") == ("::1", 6333)
    assert parse_address("localhost:8188") == ("127.0.0.1", 8188)
    assert parse_address("192.168.1.20:5432") == ("192.168.1.20", 5432)


@pytest.mark.parametrize("bad", ["redis:6379", "8.8.8.8:53", "127.0.0.1", "127.0.0.1:0",
                                 "127.0.0.1:70000", "http://127.0.0.1:6379", "::1:6379",
                                 "127.0.0.1:7440", "localhost:7441"])
def test_parse_address_refuses(bad):
    with pytest.raises(ValueError):
        parse_address(bad)


def test_where_says_this_machine_or_home_network():
    assert where("127.0.0.1") == "this machine" and where("::1") == "this machine"
    assert where("192.168.1.20") == "home network" and where("10.0.0.5") == "home network"


def test_a_test_needs_its_test_key_unless_open():
    info = LocalServiceInfo(id="redis", address="127.0.0.1:6379")
    assert test_problem(info, set()) == "redis has no test key: add one in Settings → Services, or mark it open"
    assert test_problem(info.model_copy(update={"tests": "open"}), set()) is None
    keyed = info.model_copy(update={"test_key": "REDIS_TEST"})
    assert test_problem(keyed, set()) is not None
    assert test_problem(keyed, {"REDIS_TEST"}) is None


def test_the_test_key_is_not_the_run_key():
    info = LocalServiceInfo(id="pg", address="127.0.0.1:5432", key="PG", test_key="PG")
    assert test_problem(info, {"PG"}) == "pg: the test key must be a different secret from the key"


def test_every_run_setting_has_a_test_setting():
    info = LocalServiceInfo(id="redis", address="127.0.0.1:6379", tests="open", settings={"db": 0, "a": 1},
                            test_settings={"db": 5})
    assert test_problem(info, set()) == "redis: no test setting for a"


def test_a_run_needs_the_key_when_one_is_named():
    info = LocalServiceInfo(id="pg", address="127.0.0.1:5432", key="PG")
    assert run_problem(info, set()) == "add a key for pg in Settings → Services"
    assert run_problem(info, {"PG"}) is None


def test_bad_setting_names_and_too_many_settings_are_refused():
    with pytest.raises(ValidationError):
        LocalServiceInfo(id="r", address="127.0.0.1:6379", settings={"Bad-Name": 1})
    with pytest.raises(ValidationError):
        LocalServiceInfo(id="r", address="127.0.0.1:6379", settings={f"s{i}": i for i in range(21)})
    with pytest.raises(ValidationError):
        LocalServiceInfo(id="r", address="127.0.0.1:6379", test_settings={f"s{i}": i for i in range(21)})


def test_host_port_properties_and_note_limit():
    info = LocalServiceInfo(id="r", address="localhost:6379")
    assert (info.host, info.port) == ("127.0.0.1", 6379)
    with pytest.raises(ValidationError):
        LocalServiceInfo(id="r", address="127.0.0.1:6379", note="x" * 2001)
