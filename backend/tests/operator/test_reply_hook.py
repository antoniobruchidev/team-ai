import io
import json
import shlex
import sys
from pathlib import Path

from app.operator import files, reply_hook


def _mcp(tmp_path):
    path = tmp_path / "mcp.json"
    env = {"HARNESS_API": "http://127.0.0.1:7440", "HARNESS_OPERATOR_TOKEN": "tok", "HARNESS_SLUG": "my flow"}
    path.write_text(json.dumps({"mcpServers": {"harness": {"env": env}}}))
    return path


def _run(tmp_path, payload, post):
    stdin = io.StringIO(payload if isinstance(payload, str) else json.dumps(payload))
    return reply_hook.main(["reply_hook", str(_mcp(tmp_path))], stdin, post)


def test_hook_posts_last_assistant_message(tmp_path):
    calls = []
    rc = _run(tmp_path, {"last_assistant_message": "All done."}, lambda *a, **k: calls.append((a, k)))
    assert rc == 0
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == "http://127.0.0.1:7440/api/workflows/my%20flow/operator/reply"
    assert kwargs["json"] == {"text": "All done."}
    assert kwargs["headers"] == {"Authorization": "Bearer tok"}
    assert kwargs["timeout"] == 5


def test_hook_of_the_super_operator_posts_to_its_own_route(tmp_path):
    mcp = tmp_path / "mcp.json"
    env = {"HARNESS_API": "http://127.0.0.1:7440", "HARNESS_SUPER_TOKEN": "stok"}
    mcp.write_text(json.dumps({"mcpServers": {"super": {"env": env}}}))
    calls = []
    stdin = io.StringIO(json.dumps({"last_assistant_message": "All done."}))
    assert reply_hook.main(["reply_hook", str(mcp)], stdin, lambda *a, **k: calls.append((a, k))) == 0
    assert calls == [(("http://127.0.0.1:7440/api/super/agent/reply",), {
        "json": {"text": "All done."}, "headers": {"Authorization": "Bearer stok"}, "timeout": 5})]


def test_hook_truncates_to_the_route_limit(tmp_path):
    calls = []
    _run(tmp_path, {"last_assistant_message": "x" * 150_000}, lambda *a, **k: calls.append(k))
    assert len(calls[0]["json"]["text"]) == 100_000


def test_hook_reads_transcript_when_field_missing(tmp_path):
    lines = [
        {"type": "user", "message": {"content": "old question"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "old answer"}]}},
        {"type": "user", "message": {"content": [{"type": "text", "text": "do it"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Looking."}, {"type": "tool_use", "id": "t", "name": "x", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Finished."}]}},
    ]
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("not json\n" + "\n".join(json.dumps(x) for x in lines) + "\n")
    calls = []
    _run(tmp_path, {"transcript_path": str(transcript)}, lambda *a, **k: calls.append(k))
    assert calls[0]["json"] == {"text": "Looking.\n\nFinished."}


def test_hook_exits_zero_when_backend_down(tmp_path, capsys):
    def boom(*a, **k):
        raise ConnectionError("down")

    assert _run(tmp_path, {"last_assistant_message": "hi"}, boom) == 0
    assert "down" in capsys.readouterr().err


def test_hook_exits_zero_on_garbage_input(tmp_path):
    calls = []
    assert _run(tmp_path, "{{{", lambda *a, **k: calls.append(k)) == 0
    assert _run(tmp_path, {"transcript_path": str(tmp_path / "missing")}, lambda *a, **k: calls.append(k)) == 0
    assert reply_hook.main(["reply_hook", str(tmp_path / "nope.json")], io.StringIO("{}"), lambda *a, **k: 1 / 0) == 0
    assert calls == []


def test_hook_skips_when_stop_hook_active(tmp_path):
    calls = []
    _run(tmp_path, {"last_assistant_message": "hi", "stop_hook_active": True}, lambda *a, **k: calls.append(k))
    _run(tmp_path, {"last_assistant_message": "  "}, lambda *a, **k: calls.append(k))
    assert calls == []


def test_settings_have_stop_hook_with_quoted_paths(tmp_path):
    mcp = tmp_path / "with space" / "mcp.json"
    py = Path("/opt/my py/bin/python")
    path = files.write_settings(tmp_path / "op", "edit", tmp_path / "tokens", tmp_path / "tickets",
                                mcp_config=mcp, python=py)
    stop = json.loads(path.read_text())["hooks"]["Stop"]
    assert len(stop) == 1 and len(stop[0]["hooks"]) == 1
    hook = stop[0]["hooks"][0]
    assert hook["type"] == "command" and hook["timeout"] == 10
    assert hook["command"] == (
        f"PYTHONPATH={shlex.quote(str(files.BACKEND))} {shlex.quote(str(py))} "
        f"-P -m app.operator.reply_hook {shlex.quote(str(mcp))}"
    )
    assert shlex.split(hook["command"])[1] == str(py)


def test_hook_command_ignores_cwd_that_shadows_stdlib(tmp_path):
    import subprocess
    import sys
    mcp = tmp_path / "mcp.json"
    mcp.write_text("{}")
    settings = files.write_settings(tmp_path / "op", "edit", tmp_path / "tokens", tmp_path / "tickets",
                                    mcp_config=mcp, python=Path(sys.executable))
    command = json.loads(settings.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
    shadow = Path(files.BACKEND) / "app"  # holds the `operator` package
    done = subprocess.run(command, shell=True, cwd=shadow, input="{}", capture_output=True, text=True)
    assert done.returncode == 0 and "ImportError" not in done.stderr
