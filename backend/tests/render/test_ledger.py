import json

import pytest

from app.render import ledger
from app.render.ledger import LedgerError


def test_check_id_refuses_bad_pattern(tmp_path):
    for bad in ["12-a", "abc", "012_a", "012-", "012-A", "../012-a", "012-a/b", "012-a\n", "٠١٢-a"]:
        with pytest.raises(LedgerError, match="run id"):
            ledger.check_id(tmp_path, bad)
    ledger.check_id(tmp_path, "012-a")


def test_check_id_refuses_number_taken_by_other_name(tmp_path):
    (tmp_path / "012-a.json").write_text("{}")
    with pytest.raises(LedgerError, match="012-a"):
        ledger.check_id(tmp_path, "012-b")
    ledger.check_id(tmp_path, "012-a")
    ledger.check_id(tmp_path, "013-b")


def test_spec_roundtrip_format(tmp_path):
    assert ledger.read_spec(tmp_path, "001-a") is None
    p = ledger.write_spec(tmp_path, {"id": "001-a", "prompt": "x"})
    assert p == tmp_path / "001-a.json"
    text = p.read_text()
    assert text.endswith("}\n") and '\n  "id"' in text
    assert ledger.read_spec(tmp_path, "001-a") == {"id": "001-a", "prompt": "x"}


def test_write_result_archives_previous(tmp_path):
    assert ledger.read_result(tmp_path, "001-a") is None
    ledger.write_result(tmp_path, "001-a", {"status": "failed"})
    assert not (tmp_path / "001-a.attempts.jsonl").exists()
    p = ledger.write_result(tmp_path, "001-a", {"status": "ok"})
    assert p == tmp_path / "001-a.result.json"
    assert ledger.read_result(tmp_path, "001-a") == {"status": "ok"}
    lines = (tmp_path / "001-a.attempts.jsonl").read_text().splitlines()
    assert [json.loads(x) for x in lines] == [{"status": "failed"}]
    ledger.write_result(tmp_path, "001-a", {"status": "ok", "n": 2})
    assert len((tmp_path / "001-a.attempts.jsonl").read_text().splitlines()) == 2


def test_update_result_does_not_archive(tmp_path):
    ledger.write_result(tmp_path, "001-a", {"status": "ok", "a": 1})
    ledger.update_result(tmp_path, "001-a", {"b": 2})
    assert ledger.read_result(tmp_path, "001-a") == {"status": "ok", "a": 1, "b": 2}
    assert not (tmp_path / "001-a.attempts.jsonl").exists()
    ledger.update_result(tmp_path, "002-b", {"x": 1})
    assert ledger.read_result(tmp_path, "002-b") == {"x": 1}


def test_predecessor_rules(tmp_path):
    with pytest.raises(LedgerError, match="no result"):
        ledger.predecessor(tmp_path, "001-a", 6)
    ledger.write_result(tmp_path, "001-a", {"ok": False, "status": "ok", "duration": 5})
    with pytest.raises(LedgerError, match="not ok"):
        ledger.predecessor(tmp_path, "001-a", 6)
    ledger.write_result(tmp_path, "001-a", {"status": "ok", "duration": 5})
    with pytest.raises(LedgerError, match="not ok"):
        ledger.predecessor(tmp_path, "001-a", 6)
    ledger.write_result(tmp_path, "001-a", {"ok": True, "duration": float("nan")})
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(tmp_path, "001-a", 6)
    ledger.write_result(tmp_path, "001-a", {"ok": True, "duration": 12})
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(tmp_path, "001-a", 13)
    ledger.write_result(tmp_path, "001-a", {"ok": True, "duration": 1})
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(tmp_path, "001-a", 6)
    ledger.write_result(tmp_path, "001-a", {"ok": True, "duration": 5})
    with pytest.raises(LedgerError, match="longer than"):
        ledger.predecessor(tmp_path, "001-a", 5)
    assert ledger.predecessor(tmp_path, "001-a", 6)["duration"] == 5


EVIL = ["../evil", "../../x", "a/b", "012-a\n", ""]


def test_every_entry_point_refuses_bad_ids(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    for bad in EVIL:
        for call in (
            lambda: ledger.read_spec(runs, bad),
            lambda: ledger.read_result(runs, bad),
            lambda: ledger.write_spec(runs, {"id": bad}),
            lambda: ledger.write_result(runs, bad, {"status": "ok"}),
            lambda: ledger.update_result(runs, bad, {"a": 1}),
            lambda: ledger.predecessor(runs, bad, 6),
        ):
            with pytest.raises(LedgerError, match="run id"):
                call()
    assert list(tmp_path.rglob("*.json*")) == []
    assert list(runs.iterdir()) == []


def test_corrupt_result_and_bool_duration(tmp_path):
    (tmp_path / "001-a.result.json").write_text("{nope")
    with pytest.raises(LedgerError, match="not valid JSON"):
        ledger.read_result(tmp_path, "001-a")
    ledger.write_spec(tmp_path, {"id": "002-b"})
    (tmp_path / "002-b.result.json").write_text(json.dumps({"ok": True, "duration": True}))
    with pytest.raises(LedgerError, match="outside 2-10"):
        ledger.predecessor(tmp_path, "002-b", 6)
    ledger.write_result(tmp_path, "003-c", {"ok": True, "duration": 5})
    with pytest.raises(LedgerError, match="number"):
        ledger.predecessor(tmp_path, "003-c", True)
