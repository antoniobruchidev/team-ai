import itertools
import json

import pytest

from app.engine.codetext import body_text, expression_text, python_text

LINES = ["network:on", "lan:on", "limits:memory_mb=1", "# code", "x = 1"]
SETTINGS = [dict(effect=e, network=n, lan=lan, limits=x) for e in ("read", "write") for n, lan in
            ((False, False), (True, False), (True, True)) for x in (None, "memory_mb=1", "memory_mb=2")]


def test_no_two_python_nodes_share_a_text():
    codes = ["\n".join(c) for n in range(4) for c in itertools.product(LINES, repeat=n)]
    made = {}
    for code, s in itertools.product(codes, SETTINGS):
        text = python_text(code, **s)
        assert made.setdefault(text, (code, s)) == (code, s)
        assert body_text(text) == f"\0body\0python\n{code}"


def test_ordinary_texts_are_as_they_were():  # the approvals given before stay good
    assert python_text("x = 1", **SETTINGS[0]) == "effect:read\nx = 1"
    assert python_text("# network:on\nlan:on", effect="write", network=True, lan=True, limits="a=1") == \
        "effect:write\nnetwork:on\nlan:on\nlimits:a=1\n# network:on\nlan:on"
    assert expression_text("value > 1") == "value > 1"


@pytest.mark.parametrize("other", ['{"program": "/bin/sh"}', "effect:read\nx", "storage:folder\npath:/a",
                                   "storage-wire\ncode:a", "library:x@1", "# expression\na", "\0body\0python\nx"])
def test_an_expression_is_never_another_text(other):
    assert expression_text(other) == f"# expression\n{other}"


def test_the_body_of_a_service_leaves_its_settings_out():
    app = {"program": "/bin/a", "args": ["b"], "env": {}, "network": False, "limits": {}}
    body = body_text(json.dumps(app))
    assert body == body_text(json.dumps({**app, "network": True, "limits": {"cpus": 2}}))
    assert body != body_text(json.dumps({**app, "args": ["c"]}))
    docker = body_text(json.dumps({"image": "a", "command": [], "env": {}, "memory_mb": 1}))
    assert docker and docker != body
    assert body_text("value > 1") is None and body_text("{'a': 1}") is None
