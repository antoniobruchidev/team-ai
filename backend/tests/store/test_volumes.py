import re

import pytest

from app.store.volumes import VolumeRecord, VolumeRecordError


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


def test_a_missing_record_is_empty_but_anything_else_unreadable_raises(tmp_path):
    path = tmp_path / "volumes.json"
    assert VolumeRecord(path).for_slug("wf") == {}  # never written: no volumes yet
    path.mkdir()
    with pytest.raises(VolumeRecordError, match="not a regular file"):
        VolumeRecord(path).get("wf", "s1")
    path.rmdir()
    path.symlink_to(tmp_path / "moved-away.json")  # dangling: the data dir was restored without it
    with pytest.raises(VolumeRecordError, match="not a regular file"):
        VolumeRecord(path).make("wf", "s1", "i")
    path.unlink()
    path.write_text("{not json")
    with pytest.raises(VolumeRecordError, match="cannot be read"):
        VolumeRecord(path).for_slug("wf")
    path.write_text("[]")
    with pytest.raises(VolumeRecordError, match="cannot be read"):
        VolumeRecord(path).for_slug("wf")


def test_names_lists_every_recorded_volume(tmp_path):
    r = VolumeRecord(tmp_path / "volumes.json")
    a, b = r.make("a", "s1", "i"), r.make("b", "s1", "i")
    assert r.names() == {a, b}
