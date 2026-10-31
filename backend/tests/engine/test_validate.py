from app.engine.graph import Node, Workflow, validate
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry


def _reg():
    reg = Registry()
    register_builtin(reg)
    return reg


def _issues(node):
    wf = Workflow(
        name="x", slug="x", edges=[],
        nodes=[Node(id="goal", type="goal"), Node(id="operator", type="operator"), node],
    )
    return validate(wf, _reg())[1]


def test_validate_reports_bad_condition_expression():
    issues = _issues(Node(id="c", type="condition", config={"expression": "().__class__"}))
    hit = [i for i in issues if i.node_id == "c"]
    assert len(hit) == 1 and hit[0].level == "error"
    assert hit[0].message.startswith("expression: expression error:")


def test_validate_reports_bad_loop_and_guard_expressions():
    issues = _issues(Node(id="l", type="loop", config={"until": "9**9"}))
    assert [i.message for i in issues if i.node_id == "l"][0].startswith("until: ")
    issues = _issues(Node(id="g", type="guard", config={
        "rules": [{"expression": "True", "message": "m"}, {"expression": "[x for x in value]", "message": "m"}],
    }))
    assert [i.message for i in issues if i.node_id == "g"][0].startswith("rules[1].expression: ")


def test_validate_accepts_good_expressions():
    issues = _issues(Node(id="l", type="loop", config={"until": "score >= 8"}))
    assert not [i for i in issues if i.node_id == "l"]


def test_storage_port_strict():
    from app.engine.graph import Edge
    def issues(port):
        wf = Workflow(
            name="x", slug="x",
            nodes=[Node(id="goal", type="goal"), Node(id="operator", type="operator"),
                   Node(id="s", type="storage"),
                   Node(id="p", type="python_code", config={"storage": ["vault"]})],
            edges=[Edge(id="e", source="s", source_port="files", target="p", target_port=port)],
        )
        return [i.message for i in validate(wf, _reg())[1] if i.edge_id == "e"]
    assert issues("input") == ["type mismatch: storage -> any"]
    assert issues("vault") == []


def test_node_ids_hold_no_control_characters():
    for bad in ("st\npath:/x", "a\tb", "a\x00b", "a\rb", "a\x7fb", "a\u202eb", "a\u2066b", "a\u200fb"):
        hit = [i for i in _issues(Node(id=bad, type="text", config={"text": "x"})) if i.node_id == bad]
        assert hit and hit[0].level == "error", repr(bad)
        assert hit[0].message == "node id holds a control character"
    assert not [i for i in _issues(Node(id="text-1 ü", type="text", config={"text": "x"})) if i.level == "error"]
