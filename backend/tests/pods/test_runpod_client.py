import json
from datetime import datetime, timezone

import httpx
import pytest

from app.pods.runpod import RunPodClient, RunPodError

KEY = "rpa_SECRETKEY123"


def client(handler) -> RunPodClient:
    return RunPodClient(KEY, transport=httpx.MockTransport(handler))


def problem(status: int, title: str, detail: str) -> httpx.Response:
    return httpx.Response(
        status, json={"title": title, "status": status, "detail": detail},
        headers={"content-type": "application/problem+json"},
    )


async def test_create_sends_bearer_and_body():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"], seen["url"], seen["body"] = req.headers["authorization"], str(req.url), json.loads(req.content)
        return httpx.Response(201, json={"id": "pod-test-1", "status": "PROVISIONING", "cost": 0.5})

    c = client(handler)
    pod = await c.create_pod({"name": "n", "image": "img"})
    assert pod["id"] == "pod-test-1"
    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["url"] == "https://api.runpod.io/v2/pods"
    assert seen["body"] == {"name": "n", "image": "img"}
    await c.aclose()


async def test_failing_call_never_leaks_key():
    c = client(lambda req: problem(401, "Unauthorized", "bad token"))
    with pytest.raises(RunPodError) as ei:
        await c.create_pod({"name": "n"})
    assert ei.value.status == 401
    assert "bad token" in str(ei.value) and "Unauthorized" in str(ei.value)
    assert KEY not in str(ei.value) and "Bearer" not in str(ei.value)

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {req.url} with {req.headers['authorization']}")

    with pytest.raises(RunPodError) as ei2:
        await client(boom).get_pod("pod-test-1")
    assert ei2.value.status is None
    assert KEY not in str(ei2.value) and "Bearer" not in str(ei2.value)


async def test_get_pod_404_none():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v2/pods/pod-test-1":
            return httpx.Response(200, json={"id": "pod-test-1", "status": "RUNNING"})
        return problem(404, "Not Found", "no such pod")

    c = client(handler)
    assert (await c.get_pod("pod-test-1"))["status"] == "RUNNING"
    assert await c.get_pod("pod-gone") is None


async def test_terminate_204_and_404_ok():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        return httpx.Response(204) if req.url.path.endswith("pod-test-1") else problem(404, "Not Found", "gone")

    c = client(handler)
    assert await c.terminate("pod-test-1") is None
    assert await c.terminate("pod-gone") is None
    assert calls == [("DELETE", "/v2/pods/pod-test-1"), ("DELETE", "/v2/pods/pod-gone")]


async def test_terminate_other_error_raises():
    c = client(lambda req: problem(500, "Server Error", "boom"))
    with pytest.raises(RunPodError) as ei:
        await c.terminate("pod-test-1")
    assert ei.value.status == 500


async def test_list_pods_passes_tags():
    queries = []

    def handler(req: httpx.Request) -> httpx.Response:
        queries.append(dict(req.url.params))
        if "cursor" not in req.url.params:
            return httpx.Response(200, json={
                "pods": [{"id": "pod-test-1"}], "pagination": {"nextCursor": "c2", "hasNextPage": True}})
        return httpx.Response(200, json={
            "pods": [{"id": "pod-test-2"}], "pagination": {"nextCursor": None, "hasNextPage": False}})

    pods = await client(handler).list_pods({"run": "r1", "team": "ai"})
    assert [p["id"] for p in pods] == ["pod-test-1", "pod-test-2"]
    assert json.loads(queries[0]["filters"]) == {
        "tags": [{"key": "run", "values": ["r1"]}, {"key": "team", "values": ["ai"]}]}
    assert queries[1]["cursor"] == "c2" and queries[1]["filters"] == queries[0]["filters"]


async def test_pod_billed_sums_records():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(req.url.params)
        return httpx.Response(200, json={
            "records": [
                {"podId": "pod-test-1", "startTime": "x", "endTime": "y", "gpuAmount": 0.4, "cpuAmount": 0,
                 "diskAmount": 0.1, "totalAmount": 0.5},
                {"podId": "pod-test-1", "startTime": "y", "endTime": "z", "gpuAmount": 0.2, "cpuAmount": 0,
                 "diskAmount": 0.05, "totalAmount": 0.25},
            ],
            "metadata": {"recordCount": 2, "totals": {"totalAmount": 0.75}},
        })

    since = datetime(2026, 11, 18, 10, 30, tzinfo=timezone.utc).timestamp()
    assert await client(handler).pod_billed("pod-test-1", since) == pytest.approx(0.75)
    assert seen["podId"] == "pod-test-1" and seen["bucketSize"] == "hour"
    assert seen["startTime"] == "2026-11-18T10:30:00Z"
    assert "endTime" not in seen and "lastN" not in seen


async def test_pod_billed_none_when_empty():
    c = client(lambda req: httpx.Response(200, json={"records": [], "metadata": {"recordCount": 0}}))
    assert await c.pod_billed("pod-test-1", 0.0) is None


async def test_429_raises_with_status():
    c = client(lambda req: problem(429, "Too Many Requests", "slow down"))
    with pytest.raises(RunPodError) as ei:
        await c.list_pods({})
    assert ei.value.status == 429
    assert "slow down" in str(ei.value) and KEY not in str(ei.value)


async def test_pod_billed_counts_only_records_of_that_pod():
    c = client(lambda req: httpx.Response(200, json={"records": [
        {"podId": "pod-test-1", "totalAmount": 0.5},
        {"totalAmount": 9.0},  # no podId: not known to be this pod's
        {"podId": None, "totalAmount": 9.0},
        {"podId": "pod-test-2", "totalAmount": 9.0},
    ]}))
    assert await c.pod_billed("pod-test-1", 0.0) == pytest.approx(0.5)


async def test_pod_billed_none_when_no_record_is_that_pods():
    c = client(lambda req: httpx.Response(200, json={"records": [{"totalAmount": 9.0}]}))
    assert await c.pod_billed("pod-test-1", 0.0) is None
