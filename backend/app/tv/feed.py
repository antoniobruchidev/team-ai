"""What a TV may see of a workflow: the feed's messages, built and filtered here (no FastAPI).
Anything not listed is dropped: shell handoffs, Operator replies, wakes, approvals."""
from __future__ import annotations

import logging
from dataclasses import asdict

from app.engine.events import RunEvent

log = logging.getLogger(__name__)

VERSION = 1
FOLLOW_EVERY_S = 2
KEEPALIVE_S = 10

# Run events a TV never gets: they carry what a write would do and wait for the owner's decision.
HIDDEN_EVENTS = frozenset({"write_approval_requested", "write_approval_decided"})


def msg(type_: str, **fields) -> dict:
    return {"type": type_, "v": VERSION, **fields}


def tv_message(bus_payload: dict) -> dict | None:
    """A workflow-bus payload as a feed message, or None when a TV must not see it."""
    kind = bus_payload.get("type")
    if kind == "workflow_changed" and isinstance(bus_payload.get("workflow"), dict):
        return msg("workflow_changed", workflow=bus_payload["workflow"], revision=bus_payload.get("revision"))
    if kind == "file_handed" and isinstance(bus_payload.get("file"), dict):
        return msg("file_handed", file=bus_payload["file"])
    return None


def tv_event(event: RunEvent) -> dict | None:
    """A run event as the TV gets it, or None for one it never gets."""
    if event.type in HIDDEN_EVENTS:
        return None
    out = event.model_dump(mode="json")
    if event.type == "notified":  # the words were for the owner; the timeline only says one was sent
        out["payload"] = {"escalate": bool(event.payload.get("escalate"))}
    return out


def tv_events(events: list[RunEvent]) -> list[dict]:
    return [e for e in (tv_event(ev) for ev in events) if e is not None]


def ports_for_workflow(registry, workflow: dict) -> dict:
    """{node_id: {"inputs": [...], "outputs": [...]}} for each node whose type and config resolve."""
    ports = {}
    for node in workflow.get("nodes") or ():
        try:
            inputs, outputs = registry.ports_for(node["type"], node.get("config") or {})
        except Exception:  # noqa: BLE001 - an unknown type or bad config: the TV draws it without ports
            log.debug("TV feed: no ports for node %s (%s)", node.get("id"), node.get("type"))
            continue
        ports[node["id"]] = {"inputs": [asdict(p) for p in inputs], "outputs": [asdict(p) for p in outputs]}
    return ports
