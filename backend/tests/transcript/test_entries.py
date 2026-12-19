import pytest

from app.transcript.entries import clean, cut, step_title


@pytest.mark.parametrize("tool,args,title", [
    ("Read", {"file_path": "/srv/app/config.py"}, "Read config.py"),
    ("Edit", {"file_path": "/srv/app/config.py"}, "Changed config.py"),
    ("Write", {"file_path": "/srv/app/new.py"}, "Wrote new.py"),
    ("Bash", {"command": "npm test\necho done"}, "Ran: npm test"),
    ("mcp__harness__start_run", {}, "Start run"),
    ("SomethingNew", {"x": 1}, "SomethingNew"),
    ("Read", None, "Read"),
    ("Bash", {"command": ["not", "text"]}, "Bash"),
])
def test_step_titles(tool, args, title):
    assert step_title(tool, args) == title


def test_a_long_title_is_one_short_line():
    t = step_title("Bash", {"command": "x" * 500})
    assert len(t) <= 120 and "\n" not in t and t.endswith("…")


def test_cut_says_so():
    assert cut("a" * 4096) == "a" * 4096
    assert cut("a" * 5000) == "a" * 4096 + "\n… cut here; the terminal has the rest"


@pytest.mark.parametrize("raw", [
    None, [], {"kind": "say"}, {"id": "a", "kind": "html", "at": 1, "text": "x"},
    {"id": "a" * 129, "kind": "say", "at": 1, "text": "x"}, {"id": "a", "kind": "say", "at": 1, "text": 5},
    {"id": "a", "kind": "say", "at": float("nan"), "text": "x"},
    {"id": "a", "kind": "step", "at": 1, "title": "t", "state": "maybe"}])
def test_clean_drops_what_does_not_fit(raw):
    assert clean(raw) is None


def test_clean_keeps_known_fields_only_and_cuts_details():
    got = clean({"id": "a", "kind": "step", "at": 1, "title": "t", "state": "done", "input": "i" * 9000, "evil": 1})
    assert "evil" not in got and got["input"] == cut("i" * 9000) and got["output"] == ""


def test_clean_cuts_long_text_and_defaults_the_answer():
    got = clean({"id": "q", "kind": "question", "at": 2.5, "text": "t" * 200_000})
    assert len(got["text"]) == 100_000 and got["answer"] == ""
    assert clean({"id": "s", "kind": "step", "at": 1, "title": "a\nb" + "z" * 300, "state": "running"})["title"].count("\n") == 0


def test_lone_surrogates_become_encodable_text():
    got = clean({"id": "s", "kind": "say", "at": 1, "text": "a\ud800b"})
    got["text"].encode("utf-8")
    step = clean({"id": "s", "kind": "step", "at": 1, "title": "t\ud800", "state": "done", "input": "\udfff", "output": "\ud800"})
    for v in step.values():
        if isinstance(v, str):
            v.encode("utf-8")
    q = clean({"id": "q", "kind": "question", "at": 1, "text": "x", "answer": "\ud800"})
    q["answer"].encode("utf-8")
    assert clean({"id": "a\ud800", "kind": "say", "at": 1, "text": "x"}) is None


@pytest.mark.parametrize("raw", [
    {"id": "a", "kind": "say", "at": 10**400, "text": "x"},
    {"id": "a", "kind": ["say"], "at": 1, "text": "x"},
    {"id": "a", "kind": {}, "at": 1, "text": "x"},
    {"id": "a", "kind": "step", "at": 1, "title": "t", "state": ["done"]},
    {"id": "a", "kind": "step", "at": 1, "title": "t", "state": {}}])
def test_odd_types_give_none_not_errors(raw):
    assert clean(raw) is None
