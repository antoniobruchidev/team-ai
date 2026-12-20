"""Claude Code Stop hook: post the final reply of an Operator or of the super-operator to the backend.

Run as `python -m app.operator.reply_hook <mcp.json>` with the hook JSON on stdin. It reads the
backend URL, token and slug from its server's env in mcp.json. It never fails the session:
every error is one stderr line and the exit code is always 0.
"""

import json
import sys
from pathlib import Path
from urllib.parse import quote

MAX_TEXT = 100_000  # the reply route's limit
TIMEOUT = 5


def _blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _transcript_text(path: str) -> str:
    """The text of the assistant entries after the last real user entry."""
    parts: list[str] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
                kind = entry["type"]
                blocks = _blocks(entry["message"]["content"])
            except (ValueError, KeyError, TypeError):
                continue
            if kind == "user":
                if blocks and all(b.get("type") == "tool_result" for b in blocks):
                    continue
                parts = []
            elif kind == "assistant":
                parts += [b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str)]
    return "\n\n".join(p for p in parts if p.strip())


def _reply_text(hook: dict) -> str:
    text = hook.get("last_assistant_message")
    if isinstance(text, str):
        return text
    path = hook.get("transcript_path")
    return _transcript_text(path) if isinstance(path, str) else ""


def main(argv, stdin, post) -> int:
    try:
        hook = json.load(stdin)
        if hook.get("stop_hook_active"):
            return 0
        text = _reply_text(hook)
        if not text.strip():
            return 0
        servers = json.loads(Path(argv[1]).read_text())["mcpServers"]
        if "super" in servers:
            env = servers["super"]["env"]
            path, token = "super/agent/reply", env["HARNESS_SUPER_TOKEN"]
        else:
            env = servers["harness"]["env"]
            path, token = f"workflows/{quote(env['HARNESS_SLUG'], safe='')}/operator/reply", env["HARNESS_OPERATOR_TOKEN"]
        post(f"{env['HARNESS_API'].rstrip('/')}/api/{path}", json={"text": text[:MAX_TEXT]},
             headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT)
    except BaseException as exc:  # noqa: BLE001 - a hook must never break the session
        print(f"reply_hook: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    import httpx

    sys.exit(main(sys.argv, sys.stdin, httpx.post))
