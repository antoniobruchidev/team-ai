import json
import stat

import pytest

from app.store.secrets import SECRET_NAME, SecretStore, mask


def test_secret_file_is_mode_600_and_outside_data(client, settings):
    client.put("/api/secrets/TOKEN", json={"value": "hunter2hunter2"})
    path = settings.tokens_dir / "secrets.json"
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not path.is_relative_to(settings.data_dir)
    assert json.loads(path.read_text()) == {"TOKEN": "hunter2hunter2"}


def test_store_set_get_delete(tmp_path):
    store = SecretStore(tmp_path / "s.json")
    assert store.names() == set()
    store.set("A_KEY", "one")
    store.set("B_KEY", "two")
    assert store.names() == {"A_KEY", "B_KEY"}
    assert store.get_many(["A_KEY", "MISSING"]) == {"A_KEY": "one"}
    store.delete("A_KEY")
    store.delete("A_KEY")
    assert store.names() == {"B_KEY"}


def test_store_rejects_bad_name(tmp_path):
    with pytest.raises(ValueError):
        SecretStore(tmp_path / "s.json").set("lower", "x")
    assert SECRET_NAME.match("GITHUB_TOKEN")


def test_mask_replaces_values_of_four_or_more_characters():
    assert mask("a abcd b xy c", ["abcd", "xy"]) == "a *** b xy c"


def test_reads_with_no_file(tmp_path):
    store = SecretStore(tmp_path / "none" / "s.json")
    assert store.names() == set()
    assert store.get_many(["A"]) == {}
    store.delete("A")
    assert not (tmp_path / "none").exists()


def test_mask_longest_first_and_substrings():
    assert mask("x abcdefgh y", ["abcd", "abcdefgh"]) == "x *** y"
    assert mask("x abcdefgh y", ["abcdefgh", "abcd"]) == "x *** y"


def test_mask_ignores_empty_and_short_values():
    assert mask("abc and xyz", ["", "abc", "xyz"]) == "abc and xyz"


def test_mask_hides_each_line_of_a_multiline_value():
    pem = "-----BEGIN KEY-----\nMIIEvQIBADANBgkq\n-----END KEY-----"
    out = mask("a MIIEvQIBADANBgkq b\n-----BEGIN KEY-----", [pem])
    assert "MIIE" not in out and "BEGIN" not in out
