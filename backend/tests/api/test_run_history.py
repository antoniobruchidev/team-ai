"""GET /api/runs pages through a workflow's runs, newest first."""

from runs_helpers import save, start, wait_status


def _five_runs(client):
    save(client, "Hist", [{"id": "txt", "type": "text", "config": {"text": "hi"}}],
         [{"id": "e1", "source": "txt", "source_port": "text", "target": "goal", "target_port": "result"}])
    ids = []
    for _ in range(5):
        run = start(client, "hist")
        wait_status(client, run["id"], "completed", "failed")
        ids.append(run["id"])
    return ids[::-1]  # newest first


def test_run_history_pages(client):
    newest = _five_runs(client)
    page = client.get("/api/runs", params={"workflow": "hist", "limit": 2}).json()
    assert [r["id"] for r in page] == newest[:2]
    row = page[0]
    assert row["status"] == "completed" and row["stop_reason"] is None and row["cost_pending"] is False
    assert {"cost", "started_at", "finished_at"} <= row.keys()
    assert "workflow_snapshot" not in row
    after = client.get("/api/runs", params={"workflow": "hist", "limit": 2,
                                            "before": page[1]["started_at"]}).json()
    assert [r["id"] for r in after] == newest[2:4]
    tied = client.get("/api/runs", params={"workflow": "hist", "limit": 2, "before": page[1]["started_at"],
                                           "before_id": page[1]["id"]}).json()
    assert tied and tied[0]["id"] not in {r["id"] for r in page}
    # no paging asked for: the newest 50, as the top bar's runs list asks
    assert [r["id"] for r in client.get("/api/runs", params={"workflow": "hist"}).json()] == newest


def test_run_history_limit_bounds(client):
    assert client.get("/api/runs", params={"limit": 0}).status_code == 422
    assert client.get("/api/runs", params={"limit": 201}).status_code == 422
    assert client.get("/api/runs", params={"limit": 200}).status_code == 200
