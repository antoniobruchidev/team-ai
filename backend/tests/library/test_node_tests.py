import pytest
from pydantic import ValidationError

from app.library.node_tests import (
    Expectation, TestRequest, TestTarget, check_reached, evaluate, spec_hash,
)
from app.library.spec import LibrarySpec


def make(**over):
    base = dict(
        name="gh-issues", title="GH", description="d", inputs=[{"name": "repo", "description": "r"}],
        outputs=[{"name": "out"}], effect="read", code="out = 1",
    )
    return LibrarySpec(**{**base, **over})


def one(rule: dict, actual):
    (check,) = evaluate({"out": Expectation(**rule)}, {"out": actual})
    return check


def test_equals_contains_matches_present():
    assert one({"equals": {"a": [1, 2]}}, {"a": [1, 2]}).ok
    assert not one({"equals": 1}, 2).ok
    assert one({"equals": None}, None).ok
    assert one({"contains": "ell"}, "hello").ok
    assert not one({"contains": "xyz"}, "hello").ok
    assert not one({"contains": "1"}, 123).ok
    assert one({"matches": r"\d+"}, "123").ok
    assert not one({"matches": r"\d+"}, "123a").ok
    assert not one({"matches": r"\d+"}, 123).ok
    assert one({"present": True}, 0).ok
    assert not one({"present": True}, None).ok


def test_missing_output_fails_with_a_note():
    (check,) = evaluate({"out": Expectation(present=True)}, {})
    assert not check.ok and check.note == "no such output"


def test_expectation_needs_exactly_one_rule():
    for bad in ({}, {"equals": 1, "contains": "x"}):
        with pytest.raises(ValidationError):
            Expectation(**bad)
    assert Expectation(equals=None).equals is None


def test_bad_regex_is_a_validation_error():
    with pytest.raises(ValidationError):
        Expectation(matches="(")


def test_schema_rule_checks_shape():
    schema = {"type": "array", "items": {"type": "object", "required": ["id", "name"]}}
    assert one({"schema": schema}, [{"id": 1, "name": "a"}]).ok
    bad = one({"schema": schema}, [{"id": 1, "name": "a"}, {"id": 2}])
    assert not bad.ok and "1" in bad.note and "name" in bad.note
    assert len(one({"schema": {"type": "string", "maxLength": 1}}, "x" * 1000).note) <= 300
    dumped = Expectation(schema=schema).model_dump(by_alias=True, exclude_none=True)
    assert dumped == {"schema": schema}


def test_bad_or_remote_schema_is_a_validation_error():
    for bad in ({"type": 5}, {"$ref": "https://example.com/s.json"},
                {"properties": {"a": {"items": [{"$ref": "file:///x"}]}}},
                {"type": "string", "description": "x" * 70_000}):
        with pytest.raises(ValidationError):
            Expectation(schema=bad)
    assert Expectation(schema={"$defs": {"a": {"type": "string"}}, "$ref": "#/$defs/a"})


def test_check_reached_flags_unexpected_hosts():
    assert check_reached(None, [{"host": "example.org"}]) is None
    reached = [{"host": "api.example.com", "connections": 1, "bytes_up": 1, "bytes_down": 2},
               {"host": "example.org", "connections": 0, "bytes_up": 0, "bytes_down": 0, "refused": 1}]
    check = check_reached(["*.example.com"], reached)
    assert check.output == "(sites)" and not check.ok and "example.org" in check.note
    assert "api.example.com" not in check.note
    assert check_reached(["*.example.com"], reached[:1]).ok
    assert check_reached([], []).ok
    for host in ("(other)", "(too many connections)"):
        assert not check_reached(["*.example.com"], [{"host": host}]).ok


def test_sites_are_validated():
    target = {"spec": make().model_dump()}
    base = dict(target=target, expected={"out": {"present": True}})
    assert TestRequest(**base, sites=["*.example.com"]).sites == ["*.example.com"]
    for bad in (["Example.com"], ["a.example.com"] * 2, [f"h{i}.example.com" for i in range(51)]):
        with pytest.raises(ValidationError):
            TestRequest(**base, sites=bad)
    with pytest.raises(ValidationError):
        TestRequest(target=target, expected={})


def test_spec_hash_changes_with_any_field():
    base = spec_hash(make())
    assert spec_hash(make()) == base
    assert len({base, spec_hash(make(code="out = 2")), spec_hash(make(packages=["requests==2.32.3"])),
                spec_hash(make(network=True))}) == 4
    a = make().model_dump()
    assert spec_hash(LibrarySpec(**dict(reversed(a.items())))) == base


def test_target_needs_spec_or_library():
    with pytest.raises(ValidationError):
        TestTarget()
    with pytest.raises(ValidationError):
        TestTarget(spec=make().model_dump(), library={"name": "x", "version": 1})
    assert TestTarget(library={"name": "x", "version": 1}).library.version == 1


def test_a_null_rule_is_not_a_rule():
    for key in ("contains", "matches", "present", "schema"):
        with pytest.raises(ValidationError):
            Expectation(**{key: None})
    assert Expectation(equals=None)


def test_a_schema_that_cannot_be_checked_fails_only_its_own_check():
    checks = evaluate(
        {"a": Expectation(schema={"$ref": "#/$defs/missing"}), "b": Expectation(equals=1),
         "c": Expectation(schema={"$ref": "#"})},
        {"a": 1, "b": 1, "c": 1},
    )
    a, b, c = checks
    assert not a.ok and a.note.startswith("schema could not be checked: ") and len(a.note) <= 300 + 40
    assert b.ok
    assert not c.ok and c.note.startswith("schema could not be checked: ")
