import httpx

from app.operator.mcp_server import BOX_TOOLS, STEP_TOOLS, TOOLS, HarnessMcp

ROWS = [{"name": "orders", "slug": "orders", "enabled": True, "created_at": 1.0,
         "posts": [{"at": 2.0, "status": 202, "outcome": "started", "run_id": "r1", "count": 1}]}]


class _Recorder:
    def __init__(self, payload):
        self.calls = []
        self.payload = payload

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        return httpx.Response(200, json=self.payload)


async def test_list_webhooks_gets_the_api_route():
    rec = _Recorder({"webhooks": ROWS})
    out = await HarnessMcp(rec, "flow", None).tool_list_webhooks()
    assert rec.calls == [("GET", "/api/webhooks", None)]
    assert out == ROWS


async def test_list_webhooks_never_returns_a_secret():
    rec = _Recorder({"webhooks": [{**ROWS[0], "secret": "s3cret"}]})
    out = await HarnessMcp(rec, "flow", None).tool_list_webhooks()
    assert all("secret" not in row for row in out)


def test_list_webhooks_is_an_operator_read_tool_only():
    desc, schema, write = TOOLS["list_webhooks"]
    assert write is False and schema["properties"] == {}
    assert "only the owner" in desc and "Settings" in desc
    assert "list_webhooks" not in BOX_TOOLS and "list_webhooks" not in STEP_TOOLS
