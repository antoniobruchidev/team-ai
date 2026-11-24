import shutil
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import REPO, Settings
from app.main import create_app


def _poll(client, run_id, statuses, timeout=10.0):
    deadline = time.monotonic() + timeout
    while True:
        body = client.get(f"/api/runs/{run_id}").json()
        if body["run"]["status"] in statuses:
            return body
        assert time.monotonic() < deadline, f"run stuck in {body['run']['status']}"
        time.sleep(0.02)


def test_example_workflow_runs_to_completion_with_fake_provider(tmp_path, monkeypatch):
    wf_dir = tmp_path / "wf"
    wf_dir.mkdir()
    shutil.copy(REPO / "workflows" / "example-loop.json", wf_dir / "example-loop.json")
    data_dir = tmp_path / "data"
    monkeypatch.setenv("HARNESS_DATA_DIR", str(data_dir))
    settings = Settings(workflows_dir=wf_dir, data_dir=data_dir, env_file=tmp_path / ".env",
                        tokens_dir=tmp_path / "tokens", operator_hosts=["testclient"])  # this machine
    with TestClient(create_app(settings)) as client:
        client.headers["Authorization"] = f"Bearer {client.app.state.tokens.owner_token()}"
        loaded = client.get("/api/workflows/example-loop").json()
        issues = loaded.get("issues", [])
        assert not [i for i in issues if i.get("level", i.get("severity")) == "error"], issues

        run = client.post("/api/workflows/example-loop/runs", json={})
        assert run.status_code == 201, run.text
        run_id = run.json()["id"]
        _poll(client, run_id, ("waiting",))
        r = client.post(f"/api/runs/{run_id}/input", json={"node_id": "approve", "value": "ok"})
        assert r.status_code < 300, r.text
        body = _poll(client, run_id, ("completed", "failed", "stopped"))

    assert body["run"]["status"] == "completed"
    draft = {e["iteration"] for e in body["events"]
             if e["type"] == "node_finished" and e["node_id"] == "draft"}
    assert draft == {1, 2}
    result = body["run"]["goal_result"]
    assert isinstance(result, str) and "price" in result
    assert (data_dir / "storage" / "example-loop" / "files" / "blurb.md").read_text() == result
    assert not (data_dir / "out" / "blurb.md").exists()


def test_shipped_workflow_file_is_valid_json_with_slug():
    import json
    wf = json.loads(Path(REPO / "workflows" / "example-loop.json").read_text())
    assert wf["slug"] == "example-loop"
