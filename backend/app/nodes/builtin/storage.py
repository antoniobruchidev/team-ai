from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from app.nodes.base import NodeType, Port


class StorageConfig(BaseModel):
    kind: Literal["managed", "folder"] = "managed"
    path: str = ""
    access: Literal["read", "read-write"] = "read"
    cap_gb: float = Field(default=10, gt=0, allow_inf_nan=False)


class Storage(NodeType):
    family = "io"
    name = "storage"
    title = "Storage"
    description = "A folder that sandboxed code can read, or read and write"
    Config = StorageConfig
    ui = {"color": "#d9a441"}

    def ports(self, config):
        return [], [Port("files", "storage")]

    def code_texts(self, config):
        if config.kind == "managed":
            return [f"storage:managed\ncap_gb:{config.cap_gb:g}"]
        real = os.path.realpath(config.path)
        return [f"storage:folder\npath:{real}\naccess:{config.access}\ncap_gb:{config.cap_gb:g}"]

    def problems(self, config):
        if config.kind != "folder":
            return []
        if not config.path.strip():
            return ["storage: a folder needs a path"]
        from app.config import get_settings
        from app.sandbox.paths import refused_reason

        why = refused_reason(Path(config.path), get_settings())
        return [f"storage: {why}"] if why else []

    async def run(self, ctx, inputs, config):
        return {"files": {"storage": ctx.node_id}}
