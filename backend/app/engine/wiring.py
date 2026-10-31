"""A code node's Storage wiring is part of what the owner approves with its code."""

from __future__ import annotations

import os
from dataclasses import dataclass

from app.engine.codegate import code_hash
from app.engine.graph import Node, Workflow
from app.nodes.registry import Registry


@dataclass(frozen=True)
class StorageWire:
    port: str
    storage_id: str
    kind: str
    path: str  # realpath for a folder, "" for managed (so approvals survive a rename or a moved data dir)
    access: str
    cap_gb: float


def storage_wiring(wf: Workflow, node_id: str, registry: Registry) -> list[StorageWire]:
    """The Storage nodes wired into `node_id`'s storage ports, by port then storage id."""
    node = next((n for n in wf.nodes if n.id == node_id), None)
    if node is None:
        return []
    try:
        inputs, _ = registry.ports_for(node.type, node.config)
    except Exception:  # noqa: BLE001 - unknown type or bad config: nothing wired
        return []
    ports = {p.name for p in inputs if p.type == "storage"}
    by_id = {n.id: n for n in wf.nodes}
    wires = []
    for e in wf.edges:
        src = by_id.get(e.source)
        if e.kind != "data" or e.target != node_id or e.target_port not in ports:
            continue
        if src is None or src.type != "storage":
            continue
        try:
            cfg = registry.parse_config("storage", src.config)
        except Exception:  # noqa: BLE001
            continue
        if cfg.kind == "managed":
            wires.append(StorageWire(e.target_port, src.id, "managed", "", cfg.access, cfg.cap_gb))
        else:
            wires.append(StorageWire(
                e.target_port, src.id, "folder", os.path.realpath(cfg.path), cfg.access, cfg.cap_gb))
    return sorted(wires, key=lambda w: (w.port, w.storage_id))


def texts_for_node(wf: Workflow, node: Node, registry: Registry,
                   wires: list[StorageWire] | None = None) -> list[str]:
    """The type's code texts plus one text per Storage wire (`wires`: ones already resolved,
    so the texts checked are those of the very wires about to be mounted)."""
    node_type = registry.get(node.type)
    texts = list(node_type.code_texts(registry.parse_config(node.type, node.config)))
    if node_type.family == "library":
        code_id = f"library:{node.type}"
    elif texts:
        code_id = code_hash(texts[0])
    else:
        return texts
    for w in storage_wiring(wf, node.id, registry) if wires is None else wires:
        texts.append(
            f"storage-wire\ncode:{code_id}\nport:{w.port}\nstorage:{w.storage_id}\n"
            f"kind:{w.kind}\npath:{w.path}\naccess:{w.access}"
        )
    return texts
