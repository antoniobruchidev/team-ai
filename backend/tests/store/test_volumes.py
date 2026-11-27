import re

import pytest

from app.store.volumes import VolumeRecord


def test_make_records_a_random_name_per_storage_and_never_twice(tmp_path):
    r = VolumeRecord(tmp_path / "volumes.json")
    a = r.make("wf", "s1", "inst")
    assert re.fullmatch(r"teamai-inst-v-[0-9a-f]{16}", a)
    assert r.make("wf", "s2", "inst") != a
    with pytest.raises(ValueError):
        r.make("wf", "s1", "inst")
    assert VolumeRecord(tmp_path / "volumes.json").get("wf", "s1") == a  # survives a reload
    assert (tmp_path / "volumes.json").stat().st_mode & 0o777 == 0o600


def test_rename_moves_entries_and_forget_drops_one(tmp_path):
    r = VolumeRecord(tmp_path / "volumes.json")
    a = r.make("old", "s1", "i")
    r.rename_workflow("old", "new")
    assert r.get("new", "s1") == a and r.for_slug("old") == {}
    r.forget("new", "s1")
    assert r.get("new", "s1") is None
    assert r.for_slug("new") == {}


def test_rename_refuses_a_slug_that_has_entries(tmp_path):
    r = VolumeRecord(tmp_path / "volumes.json")
    r.make("a", "s1", "i")
    r.make("b", "s1", "i")
    with pytest.raises(ValueError):
        r.rename_workflow("a", "b")
    r.rename_workflow("nothing", "c")  # no entries: nothing to move
    assert r.for_slug("c") == {}
