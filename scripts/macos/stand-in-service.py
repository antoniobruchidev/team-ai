"""A stand-in for the services of Claude Code and Codex, for test-operator.sh on a throwaway Mac: it lets the real
programs run one shell command, given in a file, and answer with what came of it. No account, no model.
    stand-in-service.py PORT COMMAND-FILE"""
import http.server
import json
import sys

PORT, COMMAND = int(sys.argv[1]), sys.argv[2]


def claude(body: dict) -> list[tuple[str, dict]]:
    contents = [m["content"] for m in body.get("messages", []) if isinstance(m.get("content"), list)]
    done = [c for content in contents for c in content if c.get("type") == "tool_result"]
    if not done and any(t.get("name") == "Bash" for t in body.get("tools", [])):
        block = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}
        told = json.dumps({"command": open(COMMAND).read(), "description": "test"})
        delta, stop = {"type": "input_json_delta", "partial_json": told}, "tool_use"
    else:
        block = {"type": "text", "text": ""}
        delta, stop = {"type": "text_delta", "text": "RESULT " + json.dumps(done)}, "end_turn"
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": body.get("model", "x"), "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": usage}
    return [("message_start", {"message": message}), ("content_block_start", {"index": 0, "content_block": block}),
            ("content_block_delta", {"index": 0, "delta": delta}), ("content_block_stop", {"index": 0}),
            ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": usage}), ("message_stop", {})]


def codex(body: dict) -> list[tuple[str, dict]]:
    done = [i.get("output") for i in body.get("input", []) if i.get("type") == "function_call_output"]
    names = [t.get("name") for t in body.get("tools", [])]
    command = open(COMMAND).read()
    calls = {"exec_command": {"cmd": command, "yield_time_ms": 30000}, "shell_command": {"command": command, "timeout_ms": 60000},
             "shell": {"command": ["/bin/bash", "-c", command], "timeout_ms": 60000}}
    name = next((n for n in calls if n in names), None)
    if name and not done:
        item = {"type": "function_call", "call_id": "call_1", "name": name, "arguments": json.dumps(calls[name])}
    else:
        text = "RESULT " + json.dumps(done or names)
        item = {"type": "message", "role": "assistant", "id": "msg_1", "content": [{"type": "output_text", "text": text}]}
    usage = {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1, "output_tokens_details": None, "total_tokens": 2}
    return [("response.created", {"response": {"id": "r1"}}), ("response.output_item.done", {"item": item}),
            ("response.completed", {"response": {"id": "r1", "usage": usage}})]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
        events = codex(body) if self.path.endswith("/responses") else claude(body)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for name, data in events:
            self.wfile.write(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n".encode())


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
