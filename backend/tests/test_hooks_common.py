import pytest

from app.hooks_common import parse_body, post_id


class _Req:
    def __init__(self, headers):
        self.headers = headers


def test_parse_body_reads_json():
    assert parse_body(b'{"a": [1, 2]}') == {"a": [1, 2]}


@pytest.mark.parametrize("raw", [b"NaN", b'{"a": Infinity}', b"-Infinity", b"nope", b"\xff"])
def test_parse_body_refuses_non_json(raw):
    with pytest.raises(ValueError):
        parse_body(raw)


def test_parse_body_refuses_deep_nesting():
    with pytest.raises((ValueError, RecursionError)):
        parse_body(b"[" * 100000)


def test_post_id_is_none_when_absent():
    assert post_id(_Req({})) is None


@pytest.mark.parametrize("value", ["abc", "a.b_c:d-1", "A" * 128])
def test_post_id_returns_a_good_id(value):
    assert post_id(_Req({"x-teamai-post-id": value})) == value


@pytest.mark.parametrize("value", ["a b", "", "A" * 129, "a/b", "é"])
def test_post_id_refuses_a_bad_id(value):
    with pytest.raises(ValueError):
        post_id(_Req({"x-teamai-post-id": value}))
