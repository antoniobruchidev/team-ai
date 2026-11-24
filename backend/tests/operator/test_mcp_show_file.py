import base64
import os
import time

import httpx
import pytest

from app.operator.handed import FILE_MAX
from app.operator.mcp_server import BOX_TOOLS, STEP_TOOLS, TOOLS, HarnessMcp, ToolError


class _Recorder:
    def __init__(self):
        self.calls = []

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        body = kw.get("json") or {}
        return httpx.Response(201, json={"id": "f1", "title": body.get("title"), "path": body.get("path"),
                                         "kind": "text", "size": 1, "handed_at": 1.0})


def _mcp():
    rec = _Recorder()
    return rec, HarnessMcp(rec, "flow", None)


async def test_reads_and_posts_base64(tmp_path):
    f = tmp_path / "notes.md"
    f.write_bytes(b"# hi\n\xff")
    rec, mcp = _mcp()
    out = await mcp.tool_show_file(str(f), "Notes")
    method, path, body = rec.calls[0]
    assert (method, path) == ("POST", "/api/workflows/flow/files")
    assert body["path"] == str(f) and body["title"] == "Notes"
    assert base64.b64decode(body["content_b64"]) == b"# hi\n\xff"
    assert out["id"] == "f1"


async def test_title_defaults_to_the_file_name(tmp_path):
    f = tmp_path / "report.txt"
    f.write_text("x")
    rec, mcp = _mcp()
    await mcp.tool_show_file(str(f))
    assert rec.calls[0][2]["title"] == "report.txt"


async def test_relative_path_is_refused():
    rec, mcp = _mcp()
    with pytest.raises(ToolError, match="absolute path"):
        await mcp.tool_show_file("notes.md")
    assert rec.calls == []


async def test_fifo_is_refused_without_blocking(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    rec, mcp = _mcp()
    t = time.monotonic()
    with pytest.raises(ToolError, match="not a regular file"):
        await mcp.tool_show_file(str(fifo))
    assert time.monotonic() - t < 1 and rec.calls == []


async def test_dev_zero_is_refused():
    rec, mcp = _mcp()
    with pytest.raises(ToolError, match="not a regular file"):
        await mcp.tool_show_file("/dev/zero")
    assert rec.calls == []


async def test_directory_is_refused(tmp_path):
    rec, mcp = _mcp()
    with pytest.raises(ToolError, match="not a regular file"):
        await mcp.tool_show_file(str(tmp_path))
    assert rec.calls == []


async def test_missing_file_is_refused(tmp_path):
    rec, mcp = _mcp()
    with pytest.raises(ToolError, match="cannot read"):
        await mcp.tool_show_file(str(tmp_path / "nope.md"))


async def test_over_cap_is_refused_before_reading(tmp_path):
    f = tmp_path / "big.txt"
    with open(f, "wb") as fh:
        fh.truncate(FILE_MAX + 1)
    rec, mcp = _mcp()
    with pytest.raises(ToolError, match="2 MB"):
        await mcp.tool_show_file(str(f))
    assert rec.calls == []


async def test_listed_in_monitor_mode():
    desc, schema, write = TOOLS["show_file"]
    assert write is False and schema["required"] == ["path"]
    assert "without sudo" in desc
    assert "show_file" not in BOX_TOOLS and "show_file" not in STEP_TOOLS


def test_allowed_for_claude_code():
    from app.operator.files import _ALLOW
    assert "mcp__harness__show_file" in _ALLOW
