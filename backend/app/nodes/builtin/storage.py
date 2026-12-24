from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.nodes.base import NodeType, Port
from app.nolinks import as_written, path_problem, real_path


class StorageConfig(BaseModel):
    kind: Literal["managed", "folder", "server"] = "managed"
    path: str = ""
    access: Literal["read", "read-write"] = "read"
    cap_gb: float = Field(default=10, gt=0, allow_inf_nan=False)
    server: str = ""  # kind "server": a deploy server's name, and one of its folders
    folder: str = ""

    @model_validator(mode="after")
    def _server_read_only(self) -> "StorageConfig":
        if self.kind == "server" and self.access == "read-write":
            raise ValueError("a server folder is read-only")
        return self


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
        if config.kind == "server":
            return [f"storage:server\nserver:{config.server}\nfolder:{config.folder}\ncap_gb:{config.cap_gb:g}"]
        real, written = real_path(config.path), as_written(config.path)
        text = f"storage:folder\npath:{real}\naccess:{config.access}\ncap_gb:{config.cap_gb:g}"
        # A link that a run may have put there: the approval of the place it leads to, given for another node, is not
        # one for this node. Every use of a wired folder needs this text approved, also by a node without code.
        return [text if real == written else f"{text}\nwritten:{written}"]

    def folders(self, config):
        return [(config.path, config.access)] if config.kind == "folder" else []

    def problems(self, config):
        if config.kind == "server":
            return [] if config.server and config.folder else ["storage: choose a server and one of its folders"]
        if config.kind != "folder":
            return []
        if not config.path.strip():
            return ["storage: a folder needs a path"]
        from app.config import get_settings
        from app.sandbox.paths import refused_reason

        why = path_problem(config.path) or refused_reason(Path(config.path), get_settings())
        return [f"storage: {why}"] if why else []

    async def run(self, ctx, inputs, config):
        return {"files": {"storage": ctx.node_id}}
