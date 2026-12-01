import pytest

from app.library.store import LibraryStore
from test_spec import make


def add(store, **over):
    return store.add(make(**over), proposal=None, proposed_by="owner", proposed_at=1.0, approved_by="owner")


def test_add_makes_the_next_version_and_keeps_the_old(tmp_path):
    store = LibraryStore(tmp_path / "lib")
    assert add(store, code="out = 1").version == 1
    assert add(store, code="out = 2").version == 2
    assert [v.version for v in store.versions()] == [1, 2]
    assert store.get("gh-issues", 1).spec.code == "out = 1"
    assert store.latest("gh-issues").spec.code == "out = 2"
    assert store.latest("nope") is None
    assert (tmp_path / "lib" / "gh-issues" / "v1.json").is_file()
    assert not list((tmp_path / "lib" / "gh-issues").glob("*.tmp"))


def test_delete_removes_one_version_only(tmp_path):
    store = LibraryStore(tmp_path)
    add(store)
    add(store)
    store.delete("gh-issues", 1)
    assert [v.version for v in store.versions()] == [2]
    with pytest.raises(KeyError):
        store.get("gh-issues", 1)


def test_add_never_overwrites(tmp_path, monkeypatch):
    store = LibraryStore(tmp_path)
    add(store)
    monkeypatch.setattr(store, "_numbers", lambda name: [])  # a stale view: next is v1 again
    monkeypatch.setattr(store, "_highest", lambda name: 0)
    with pytest.raises(FileExistsError):
        add(store)
    assert store.get("gh-issues", 1).spec.code == "out = 1"


def test_names_and_versions_are_checked_and_files_must_match_their_path(tmp_path):
    store = LibraryStore(tmp_path / "lib")
    add(store)
    for name, version in (("..", 1), ("a/b", 1), ("Gh", 1), ("", 1), ("gh-issues", 0), ("gh-issues", -1)):
        with pytest.raises(KeyError):
            store.get(name, version)
        with pytest.raises(KeyError):
            store.delete(name, version)
    other = tmp_path / "lib" / "other"
    other.mkdir()
    (other / "v1.json").write_text((tmp_path / "lib" / "gh-issues" / "v1.json").read_text())
    with pytest.raises(KeyError):
        store.get("other", 1)
    assert [v.spec.name for v in store.versions()] == ["gh-issues"]


def test_a_deleted_version_number_is_never_reused(tmp_path):
    store = LibraryStore(tmp_path)
    add(store, code="out = 1")
    add(store, code="out = 2")
    store.delete("gh-issues", 2)
    assert add(store, code="out = 3").version == 3
    store.delete("gh-issues", 3)
    store.delete("gh-issues", 1)
    assert store.versions() == [] and store.latest("gh-issues") is None
    # the high-water mark survives a new store on the same folder (a restart)
    assert add(LibraryStore(tmp_path), code="out = 4").version == 4


def test_rename_proposer(tmp_path):
    store = LibraryStore(tmp_path)
    by = lambda who: store.add(make(), proposal=None, proposed_by=who, proposed_at=1.0, approved_by="owner")
    one, two, mine = by("operator:old"), by("operator:old"), by("owner")
    assert store.rename_proposer("operator:old", "operator:new") == 2
    for v in (one, two):
        got = store.get("gh-issues", v.version)
        assert got.proposed_by == "operator:new"
        assert (got.version, got.spec, got.approved_at) == (v.version, v.spec, v.approved_at)
    assert store.get("gh-issues", mine.version).proposed_by == "owner"
    assert not list((tmp_path / "gh-issues").glob("*.tmp"))


def test_a_stored_version_with_a_reserved_secret_name_still_loads(tmp_path):
    """A version stored before LOCAL_SERVICE_ was reserved keeps loading through get and versions:
    the "stored" context reaches the spec's validator (versions() drops a version that fails)."""
    import json
    store = LibraryStore(tmp_path / "lib")
    add(store, secrets=["API_KEY"])
    path = tmp_path / "lib" / "gh-issues" / "v1.json"
    record = json.loads(path.read_text())
    record["spec"]["secrets"] = ["LOCAL_SERVICE_X"]
    path.write_text(json.dumps(record))
    assert store.get("gh-issues", 1).spec.secrets == ["LOCAL_SERVICE_X"]
    assert [v.spec.secrets for v in store.versions()] == [["LOCAL_SERVICE_X"]]
    assert store.latest("gh-issues").version == 1
