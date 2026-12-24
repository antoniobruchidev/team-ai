import json

import pytest

from app.nolinks import Folder
from app.render import ledger
from app.render.ledger import LedgerError


def test_check_id_refuses_bad_pattern(tmp_path):
    for bad in ["12-a", "abc", "012_a", "012-", "012-A", "../012-a", "012-a/b", "012-a\n", "٠١٢-a"]:
        with pytest.raises(LedgerError, match="run id"):
            ledger.check_id(Folder(tmp_path), bad)
    ledger.check_id(Folder(tmp_path), "012-a")


def test_check_id_refuses_number_taken_by_other_name(tmp_path):
    (tmp_path / "012-a.json").write_text("{}")
    with pytest.raises(LedgerError, match="012-a"):
        ledger.check_id(Folder(tmp_path), "012-b")
    ledger.check_id(Folder(tmp_path), "012-a")
    ledger.check_id(Folder(tmp_path), "013-b")


def test_spec_roundtrip_format(tmp_path):
    assert ledger.read_spec(Folder(tmp_path), "001-a") is None
    ledger.write_spec(Folder(tmp_path), {"id": "001-a", "prompt": "x"})
    text = (tmp_path / "001-a.json").read_text()
    assert text.endswith("}\n") and '\n  "id"' in text
    assert ledger.read_spec(Folder(tmp_path), "001-a") == {"id": "001-a", "prompt": "x"}


def test_write_result_archives_previous(tmp_path):
    assert ledger.read_result(Folder(tmp_path), "001-a") is None
    ledger.write_result(Folder(tmp_path), "001-a", {"status": "failed"})
    assert not (tmp_path / "001-a.attempts.jsonl").exists()
    ledger.write_result(Folder(tmp_path), "001-a", {"status": "ok"})
    assert ledger.read_result(Folder(tmp_path), "001-a") == {"status": "ok"}
    lines = (tmp_path / "001-a.attempts.jsonl").read_text().splitlines()
    assert [json.loads(x) for x in lines] == [{"status": "failed"}]
    ledger.write_result(Folder(tmp_path), "001-a", {"status": "ok", "n": 2})
    assert len((tmp_path / "001-a.attempts.jsonl").read_text().splitlines()) == 2


def test_update_result_does_not_archive(tmp_path):
    ledger.write_result(Folder(tmp_path), "001-a", {"status": "ok", "a": 1})
    ledger.update_result(Folder(tmp_path), "001-a", {"b": 2})
    assert ledger.read_result(Folder(tmp_path), "001-a") == {"status": "ok", "a": 1, "b": 2}
    assert not (tmp_path / "001-a.attempts.jsonl").exists()
    ledger.update_result(Folder(tmp_path), "002-b", {"x": 1})
    assert ledger.read_result(Folder(tmp_path), "002-b") == {"x": 1}


def test_predecessor_rules(tmp_path):
    with pytest.raises(LedgerError, match="no result"):
        ledger.predecessor(Folder(tmp_path), "001-a", 6)
    ledger.write_result(Folder(tmp_path), "001-a", {"ok": False, "status": "ok", "duration": 5})
    with pytest.raises(LedgerError, match="not ok"):
        ledger.predecessor(Folder(tmp_path), "001-a", 6)
    ledger.write_result(Folder(tmp_path), "001-a", {"status": "ok", "duration": 5})
    with pytest.raises(LedgerError, match="not ok"):
        ledger.predecessor(Folder(tmp_path), "001-a", 6)
    ledger.write_result(Folder(tmp_path), "001-a", {"ok": True, "duration": float("nan")})
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(Folder(tmp_path), "001-a", 6)
    ledger.write_result(Folder(tmp_path), "001-a", {"ok": True, "duration": 12})
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(Folder(tmp_path), "001-a", 13)
    ledger.write_result(Folder(tmp_path), "001-a", {"ok": True, "duration": 1})
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(Folder(tmp_path), "001-a", 6)
    ledger.write_result(Folder(tmp_path), "001-a", {"ok": True, "duration": 5})
    with pytest.raises(LedgerError, match="longer than"):
        ledger.predecessor(Folder(tmp_path), "001-a", 5)
    assert ledger.predecessor(Folder(tmp_path), "001-a", 6)["duration"] == 5


EVIL = ["../evil", "../../x", "a/b", "012-a\n", ""]


def test_every_entry_point_refuses_bad_ids(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    for bad in EVIL:
        for call in (
            lambda: ledger.read_spec(Folder(runs), bad),
            lambda: ledger.read_result(Folder(runs), bad),
            lambda: ledger.write_spec(Folder(runs), {"id": bad}),
            lambda: ledger.write_result(Folder(runs), bad, {"status": "ok"}),
            lambda: ledger.update_result(Folder(runs), bad, {"a": 1}),
            lambda: ledger.predecessor(Folder(runs), bad, 6),
        ):
            with pytest.raises(LedgerError, match="run id"):
                call()
    assert list(tmp_path.rglob("*.json*")) == []
    assert list(runs.iterdir()) == []


def test_corrupt_result_and_bool_duration(tmp_path):
    (tmp_path / "001-a.result.json").write_text("{nope")
    with pytest.raises(LedgerError, match="not valid JSON"):
        ledger.read_result(Folder(tmp_path), "001-a")
    ledger.write_spec(Folder(tmp_path), {"id": "002-b"})
    (tmp_path / "002-b.result.json").write_text(json.dumps({"ok": True, "duration": True}))
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(Folder(tmp_path), "002-b", 6)
    ledger.write_result(Folder(tmp_path), "003-c", {"ok": True, "duration": 5})
    with pytest.raises(LedgerError, match="number"):
        ledger.predecessor(Folder(tmp_path), "003-c", True)


def _plant(tmp_path, name):
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    target = tmp_path / f"target-{name}"
    target.write_text('{"secret": "value"}')
    (runs / name).symlink_to(target)
    return runs, target


@pytest.mark.parametrize("name", ["005-x.json", "005-x.result.json", "005-x.attempts.jsonl"])
def test_planted_symlinks_are_refused_and_targets_untouched(tmp_path, name):
    runs, target = _plant(tmp_path, name)
    if name == "005-x.json":
        calls = [lambda: ledger.write_spec(Folder(runs), {"id": "005-x"}),
                 lambda: ledger.read_spec(Folder(runs), "005-x")]
    elif name == "005-x.result.json":
        calls = [lambda: ledger.write_result(Folder(runs), "005-x", {"ok": False}),
                 lambda: ledger.update_result(Folder(runs), "005-x", {"ok": False}),
                 lambda: ledger.read_result(Folder(runs), "005-x"),
                 lambda: ledger.predecessor(Folder(runs), "005-x", 8)]
    else:
        # refused even with no previous result to archive, and with one
        calls = [lambda: ledger.write_result(Folder(runs), "005-x", {"ok": False})]
    for call in calls:
        with pytest.raises(LedgerError, match="regular file"):
            call()
    if name == "005-x.attempts.jsonl":
        (runs / "005-x.result.json").write_text('{"ok": true}')
        with pytest.raises(LedgerError, match="regular file"):
            ledger.write_result(Folder(runs), "005-x", {"ok": False})
        assert json.loads((runs / "005-x.result.json").read_text()) == {"ok": True}
    assert target.read_text() == '{"secret": "value"}'
    assert (runs / name).is_symlink()


def test_planted_folder_is_refused(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "005-x.result.json").mkdir()
    with pytest.raises(LedgerError, match="regular file"):
        ledger.read_result(Folder(runs), "005-x")


def test_writes_leave_no_temp_files(tmp_path):
    ledger.write_spec(Folder(tmp_path), {"id": "005-x"})
    ledger.write_result(Folder(tmp_path), "005-x", {"ok": False})
    ledger.write_result(Folder(tmp_path), "005-x", {"ok": True})
    ledger.update_result(Folder(tmp_path), "005-x", {"billed": True})
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "005-x.attempts.jsonl", "005-x.json", "005-x.result.json"]
