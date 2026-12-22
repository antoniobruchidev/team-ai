"""Paths, the installer's record and .env editing."""
import json
import os
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values

from app.installer.state import Paths, State, env_get, env_set
from app.installer.system import StepFailed


def made_paths(tmp_path: Path) -> Paths:
    root, home = tmp_path / "opt", tmp_path / "home"
    return Paths(root=root, app=root / "app", next=root / "app.next", previous=root / "app.previous",
                 data=home / "data", config=home / ".config" / "harness", tickets=home / "tickets",
                 backups=home / "backups", log=home / "install.log", unit=home / "teamai.service",
                 command=tmp_path / "teamai", operator_files=tmp_path / "operator", journal=root / "upgrade.json")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_default_paths_follow_the_home_folder_only(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "HARNESS_DATA_DIR"):
        monkeypatch.setenv(name, "/elsewhere")
    root = Path("/opt/teamai")
    assert Paths.default() == Paths(
        root=root, app=root / "app", next=root / "app.next", previous=root / "app.previous",
        data=tmp_path / ".local/share/teamai", config=tmp_path / ".config/harness",
        tickets=tmp_path / ".local/share/harness/tickets", backups=tmp_path / ".local/share/teamai-backups",
        log=tmp_path / ".local/state/teamai/install.log", unit=tmp_path / ".config/systemd/user/teamai.service",
        command=Path("/usr/local/bin/teamai"), operator_files=Path("/var/lib/harness/operator"),
        journal=root / "upgrade.json")


# --- the record ---

def test_no_record_gives_the_defaults_and_makes_nothing(tmp_path):
    paths = made_paths(tmp_path)
    state = State.load(paths)
    assert (state.version, state.agents, state.skipped, state.added_profiles) == ("", [], [], [])
    assert (state.owner_reads_home, state.added_delegation, state.finished) == (False, False, False)
    assert (state.serve_port, state.voice) == (None, "")
    assert not paths.config.exists()


def test_the_record_is_saved_privately_and_read_back(tmp_path):
    paths = made_paths(tmp_path)
    state = State.load(paths)
    state.version, state.agents, state.serve_port = "0.4.0", ["claude"], 7443
    state.voice, state.finished = "local", True
    old = os.umask(0)
    try:
        state.save()
    finally:
        os.umask(old)
    record = paths.config / ".teamai-installer.json"
    assert mode(record) == 0o600 and mode(paths.config) == 0o700
    assert State.load(paths) == state
    assert os.listdir(paths.config) == [record.name]  # no temporary file is left


def test_keys_of_a_newer_version_are_kept(tmp_path):
    paths = made_paths(tmp_path)
    paths.config.mkdir(parents=True)
    record = paths.config / ".teamai-installer.json"
    record.write_text(json.dumps({"version": "9.0.0", "from_the_future": {"a": 1}}))
    state = State.load(paths)
    state.finished = True
    state.save()
    saved = json.loads(record.read_text())
    assert saved["from_the_future"] == {"a": 1} and saved["finished"] is True and saved["version"] == "9.0.0"


@pytest.mark.parametrize("content", [b"{", b"[]", b"\xff", b'{"agents": "claude"}', b'{"serve_port": "443"}',
                                     b'{"voice": "loud"}', b'{"finished": 1}', b'{"skipped": [1]}'])
def test_an_unreadable_record_is_named(tmp_path, content):
    paths = made_paths(tmp_path)
    paths.config.mkdir(parents=True)
    record = paths.config / ".teamai-installer.json"
    record.write_bytes(content)
    with pytest.raises(StepFailed, match=".teamai-installer.json"):
        State.load(paths)


def test_a_record_that_is_a_folder_is_unreadable(tmp_path):
    paths = made_paths(tmp_path)
    (paths.config / ".teamai-installer.json").mkdir(parents=True)
    with pytest.raises(StepFailed, match=".teamai-installer.json"):
        State.load(paths)


# --- .env ---

HARD = ["", "plain", "  spaces around  ", "a # b", "#start", "a=b", "it's", 'say "hi"', "back\\slash",
        "ends with \\", "\\n is two characters", "$HOME", "${HOME}", "$${HOME}", "${NOPE:-x}", "${", "a${b}c}",
        "${:-$}", "\\'", "'", '"quoted"', "tab\there", "è € \u2028 end", "`cmd` $(cmd)"]


@pytest.mark.parametrize("value", HARD)
def test_a_value_is_read_back_exactly(tmp_path, value):
    env = tmp_path / ".env"
    env_set(env, {"FIRST": "one", "KEY": value, "LAST": "${KEY}"})
    assert dotenv_values(env) == {"FIRST": "one", "KEY": value, "LAST": "${KEY}"}
    assert env_get(env, "KEY") == value


def test_env_get_reads_a_hand_written_file_as_dotenv_does(tmp_path):
    env = tmp_path / ".env"
    env.write_text('A=plain  # comment\nexport B="two\\nlines \\" here"\nC=\'one\\\'s\'\nD= # nothing\n'
                   'E=#kept\nF="first\nsecond"\nG=${A}/x\nH\nI=old\nI=new\n# J=commented\n'
                   'K="${NOPE:-fallback}"\n')
    expected = dotenv_values(env)
    assert {key: env_get(env, key) for key in expected} == expected
    assert env_get(env, "J") is None and env_get(env, "MISSING") is None
    assert env_get(tmp_path / "no-file", "A") is None


def test_env_set_keeps_everything_else_in_order(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# about\nA=1\n\n# HARNESS_X=https://<machine>\n# HARNESS_X=again\nMANY="x\nA=not a line"\nZ=26')
    env_set(env, {"HARNESS_X": "u", "NEW": "n"})
    assert env.read_text() == ("# about\nA=1\n\nHARNESS_X='u'\n# HARNESS_X=again\nMANY=\"x\nA=not a line\"\n"
                               "Z=26\nNEW='n'\n")


def test_env_set_replaces_an_existing_key_once(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# K=example\nK="old\nstill old"\nB=2\nexport K = older\n')
    env_set(env, {"K": "new"})
    assert env.read_text() == "# K=example\nK='new'\nB=2\n"


def test_env_set_removes_on_none(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# K=example\nK=1\nKEEP=1\nK=2\n")
    env_set(env, {"K": None, "ABSENT": None})
    assert env.read_text() == "# K=example\nKEEP=1\n"


def test_removing_from_no_file_makes_none(tmp_path):
    env_set(tmp_path / ".env", {"K": None})
    assert not (tmp_path / ".env").exists()


@pytest.mark.parametrize("before", [None, 0o644])
def test_env_set_leaves_the_file_private(tmp_path, before):
    env = tmp_path / "harness" / ".env"
    if before:
        env.parent.mkdir()
        env.write_text("A=1\n")
        env.chmod(before)
    old = os.umask(0)
    try:
        env_set(env, {"B": "2"})
    finally:
        os.umask(old)
    assert mode(env) == 0o600
    if not before:
        assert mode(env.parent) == 0o700


def test_env_set_writes_through_a_link(tmp_path):
    (tmp_path / "real").write_text("A=1\n")
    (tmp_path / ".env").symlink_to(tmp_path / "real")
    env_set(tmp_path / ".env", {"A": "2"})
    assert (tmp_path / ".env").is_symlink() and (tmp_path / "real").read_text() == "A='2'\n"


@pytest.mark.parametrize("values", [{"A": "two\nlines"}, {"A": "cr\r"}, {"A B": "x"}, {"A=": "x"}])
def test_env_set_refuses_what_it_cannot_write(tmp_path, values):
    env = tmp_path / ".env"
    env.write_text("A=1\n")
    with pytest.raises(ValueError) as error:
        env_set(env, {"GOOD": "1", **values})
    assert "two" not in str(error.value)  # a value may be a secret
    assert env.read_text() == "A=1\n"


def test_an_unreadable_env_file_is_named(tmp_path):
    (tmp_path / ".env").write_bytes(b"A=\xff\n")
    with pytest.raises(StepFailed, match=".env"):
        env_get(tmp_path / ".env", "A")
