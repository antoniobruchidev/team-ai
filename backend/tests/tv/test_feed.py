from app.engine.events import RunEvent
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.tv.feed import VERSION, ports_for_workflow, tv_event, tv_message

WF = {"slug": "a", "nodes": [], "edges": [], "revision": 3}


def _registry():
    r = Registry()
    register_builtin(r)
    return r


def test_workflow_changed_passes_with_version():
    msg = tv_message({"type": "workflow_changed", "revision": 3, "by": "owner", "workflow": WF})
    assert msg == {"type": "workflow_changed", "v": VERSION, "workflow": WF, "revision": 3}
    assert VERSION == 1


def test_file_handed_passes():
    f = {"id": "x1", "name": "r.md"}
    assert tv_message({"type": "file_handed", "file": f}) == {"type": "file_handed", "v": 1, "file": f}


def test_everything_else_is_dropped():
    for payload in (
        {"type": "shell_handoff", "handoff": {"id": 1}},
        {"type": "operator_reply", "text": "secret"},
        {"type": "wake", "content": "Run ended"},
        {"type": "eof"},
        {"type": "something_new"},
        {"content": "no type"},
    ):
        assert tv_message(payload) is None, payload


def test_ports_for_every_node_and_unknown_type_skipped():
    wf = {"nodes": [
        {"id": "t", "type": "text", "config": {"text": "hi"}},
        {"id": "py", "type": "python_code", "config": {"code": "result = 1"}},
        {"id": "ghost", "type": "no_such_type", "config": {}},
        {"id": "bad", "type": "text", "config": {"text": 12345678, "nonsense": {"x": 1}}},
    ]}
    ports = ports_for_workflow(_registry(), wf)
    assert set(ports) >= {"t", "py"} and "ghost" not in ports
    assert [p["name"] for p in ports["t"]["outputs"]] == ["text"]
    assert "result" in [p["name"] for p in ports["py"]["outputs"]]
    assert set(ports["py"]) == {"inputs", "outputs"}


def _event(type_, payload):
    return RunEvent(seq=4, run_id="r", ts=1.0, type=type_, node_id="n", iteration=0, payload=payload)


def test_run_events_pass_but_approvals_never():
    assert tv_event(_event("node_finished", {"outputs": {"x": 1}}))["payload"] == {"outputs": {"x": 1}}
    assert tv_event(_event("write_approval_requested", {"approval_id": 1, "inputs": {"k": "v"}})) is None
    assert tv_event(_event("write_approval_decided", {"approval_id": 1})) is None


def test_notified_keeps_no_text():
    out = tv_event(_event("notified", {"message_id": 7, "text": "private words", "escalate": True}))
    assert out["type"] == "notified" and out["payload"] == {"escalate": True}
