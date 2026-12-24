from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeError, NodeType, Port
from app.render import hosting


class UnhostConfig(BaseModel):
    keep_label: str = "keep"


class Unhost(NodeType):
    family = "media"
    name = "unhost"
    title = "Unhost"
    description = (
        "Deletes the hosted copy of a chained clip when the owner's Display action equals `keep_label`. "
        "Wire a video render's `result` and a Display's `action` into it. Any other action, or a result "
        "with no hosted clip, changes nothing."
    )
    Config = UnhostConfig
    inputs = [Port("result", "json"), Port("action", "text"), Port("hosted", "storage")]
    outputs = [Port("removed", "boolean")]
    ui = {"color": "#e0736b"}

    def input_descriptions(self) -> dict[str, str]:
        return {"result": "a video render result carrying hosted_name", "action": "the Display button label"}

    async def run(self, ctx, inputs, config):
        action = inputs.get("action")
        if not isinstance(action, str) or action.strip() != config.keep_label.strip():
            return {"removed": False}
        result = inputs.get("result")
        name = result.get("hosted_name") if isinstance(result, dict) else None
        if not isinstance(name, str) or not name:
            return {"removed": False}
        mounts = {m.port: m for m in ctx.storage_mounts(self, config)}
        mount = mounts.get("hosted")
        if mount is None:
            raise NodeError("storage hosted: not mounted")
        if not mount.writable:
            raise NodeError("storage hosted: must be read-write")
        # hosting.unhost validates the name; it never leaves the hosted folder
        with mount.open() as folder:
            return {"removed": hosting.unhost(folder, name)}
