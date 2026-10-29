from __future__ import annotations

import asyncio
import json
import re
import shlex

from pydantic import BaseModel, Field

from app.codespaces.service import CodespaceError, CodespaceService
from app.nodes.base import NodeError, NodeType, Port

TAIL = 8000


class CodespaceConfig(BaseModel):
    repo: str = ""  # "" is this repo's origin
    ref: str = "main"
    commands: list[str] = []
    serve: str = ""
    port: int | None = Field(default=None, ge=1024, le=65535)
    public: bool = False
    time_limit_minutes: int = Field(default=60, ge=1, le=360)
    machine: str = "basicLinux32gb"
    keep: bool = False


def _job(run_id: str, node_id: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", f"run-{run_id}-{node_id}".lower())[:60]


class CodespaceNode(NodeType):
    family = "code"
    name = "codespace"
    title = "Codespace"
    description = "Runs commands in a throwaway GitHub Codespace, then deletes it"
    Config = CodespaceConfig
    inputs = [Port("ref", "text", required=False)]
    outputs = [Port("result", "json")]
    ui = {"color": "#4cc38a", "widgets": {"commands": "code:bash", "serve": "code:bash"}}
    service: CodespaceService | None = None

    def effect(self, config):
        return "write"

    def code_texts(self, config):
        return [json.dumps({
            "codespace": {
                "repo": config.repo, "commands": config.commands, "serve": config.serve,
                "port": config.port, "public": config.public, "machine": config.machine,
            }
        }, sort_keys=True)]

    async def run(self, ctx, inputs, config):
        svc = self.service
        if svc is None:
            raise NodeError("Codespaces are not available")
        ref = inputs.get("ref") or config.ref
        job = _job(ctx.run_id, ctx.node_id)
        timeout = config.time_limit_minutes * 60
        results: list[dict] = []
        name = None
        keep_alive = False
        owned = svc.record(job) is None  # a pre-existing record is another run's Codespace: never delete it
        try:
            try:
                name = await svc.start(
                    job, ref, machine=config.machine, minutes=config.time_limit_minutes,
                    keep=config.keep, repo=config.repo or None,
                )
                ctx.log(f"codespace {name} ready")
                deadline = (svc.record(job) or {}).get("deadline")

                def left(cap: float) -> float:
                    return cap if deadline is None else max(1.0, min(cap, deadline - svc.now()))

                failed = False
                for cmd in config.commands:
                    code, out = await svc.run(name, cmd, timeout_s=left(timeout), push=False)
                    results.append({"command": cmd, "exit_code": code, "output_tail": out[-TAIL:]})
                    if code != 0:
                        failed = True
                        break
                url = None
                if not failed and config.serve:
                    code, out = await svc.run(
                        name, f"nohup bash -lc {shlex.quote(config.serve)} >/tmp/serve.log 2>&1 &",
                        timeout_s=left(60), push=False,
                    )
                    results.append({"command": "serve", "exit_code": code, "output_tail": out[-TAIL:]})
                    failed = code != 0
                    if not failed and config.port is not None:
                        url = f"https://{name}-{config.port}.app.github.dev"
                        if config.public:
                            code, out = await svc.gh(
                                "codespace", "ports", "visibility", f"{config.port}:public", "-c", name,
                            )
                            if code != 0:
                                results.append({"command": "ports visibility", "exit_code": code,
                                                "output_tail": out[-TAIL:]})
                                failed = True
                                url = None
                keep_alive = config.keep or (bool(config.serve) and not failed)
                return {"status": "failed" if failed else "done", "codespace": name,
                        "results": results, "url": url, "kept": keep_alive}
            except CodespaceError as e:
                raise NodeError(str(e)) from None
            except NodeError:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - never format it: it may carry the environment
                raise NodeError(f"codespace failed ({type(e).__name__})") from None
        finally:
            if owned and not keep_alive:
                try:
                    await asyncio.shield(svc.finish(job))
                except (CodespaceError, asyncio.CancelledError):
                    pass  # the registry entry stays so reap retries
