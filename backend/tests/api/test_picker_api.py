from runs_helpers import edge, save, start, wait_event, wait_status


def test_picker_accepts_only_a_choice_shown_and_emits_its_value(client):
    save(client, "Pick", [
        {"id": "txt", "type": "text", "config": {"text": "x"}},
        {"id": "py", "type": "python_code", "config": {
            "code": "result = [{'value': {'id': 'a'}, 'label': 'Same'}, {'value': {'id': 'b'}, 'label': 'Same'}]",
            "inputs": ["input"]}},
        {"id": "pick", "type": "picker", "config": {}},
    ], [edge(1, "txt", "text", "py", "input"), edge(2, "py", "result", "pick", "choices")])
    run = start(client, "pick")
    body = wait_event(client, run["id"], "node_waiting_input")
    waiting = next(e for e in body["events"] if e["type"] == "node_waiting_input")
    assert [c["label"] for c in waiting["payload"]["schema"]["x-choices"]] == ["Same", "Same"]
    url = f"/api/runs/{run['id']}/input"
    assert client.post(url, json={"node_id": "pick", "value": "9"}).status_code == 422
    assert client.post(url, json={"node_id": "pick", "value": {"id": "b"}}).status_code == 422
    assert client.post(url, json={"node_id": "pick", "value": "1"}).status_code == 202
    body = wait_status(client, run["id"], "completed", "failed")
    done = next(e for e in body["events"] if e["type"] == "node_finished" and e["node_id"] == "pick")
    assert done["payload"]["outputs"] == {"value": {"id": "b"}}
