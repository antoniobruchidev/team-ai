import httpx
import pytest

from app.operator.mcp_server import BOX_TOOLS, STEP_TOOLS, TOOLS, HarnessMcp, ToolError


class _Recorder:
    def __init__(self, *responses):
        self.calls = []
        self.responses = list(responses)

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        status, body = self.responses.pop(0)
        return httpx.Response(status, json=body)


RECORD = {"slug": "flow", "version": 1, "created_at": 1.0}


async def test_build_package_posts_the_workflows_route():
    rec = _Recorder((201, RECORD))
    assert await HarnessMcp(rec, "flow", None).tool_build_package() == RECORD
    assert rec.calls == [("POST", "/api/packages/flow", {})]


async def test_build_package_passes_the_webhook():
    rec = _Recorder((201, RECORD))
    await HarnessMcp(rec, "flow", None).tool_build_package(webhook="orders")
    assert rec.calls == [("POST", "/api/packages/flow", {"webhook": "orders"})]


async def test_build_package_problems_are_the_error_text():
    rec = _Recorder((422, {"detail": {"problems": ["a (human_input): needs a person", "b (display): needs a person"]}}))
    with pytest.raises(ToolError) as exc:
        await HarnessMcp(rec, "flow", None).tool_build_package()
    assert "a (human_input): needs a person" in str(exc.value)
    assert "b (display): needs a person" in str(exc.value)
    assert exc.value.extra == {"problems": ["a (human_input): needs a person", "b (display): needs a person"]}


async def test_list_packages_returns_packages_and_instances():
    rec = _Recorder((200, [RECORD]), (200, [{"name": "box1"}]))
    out = await HarnessMcp(rec, "flow", None).tool_list_packages()
    assert rec.calls == [("GET", "/api/packages", None), ("GET", "/api/packages/instances", None)]
    assert out == {"packages": [RECORD], "instances": [{"name": "box1"}]}


async def test_list_packages_shows_instances_as_owner_only_on_403():
    rec = _Recorder((200, [RECORD]), (403, {"detail": "owner only"}))
    out = await HarnessMcp(rec, "flow", None).tool_list_packages()
    assert out == {"packages": [RECORD], "instances": "owner only"}


def test_package_tools_are_operator_tools_only():
    assert TOOLS["build_package"][2] is True and TOOLS["list_packages"][2] is False
    for name in ("build_package", "list_packages"):
        assert name not in BOX_TOOLS and name not in STEP_TOOLS
