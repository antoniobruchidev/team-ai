"""What a TV may see of a workflow: the feed's messages, built and filtered here (no FastAPI).
Anything not listed is dropped: shell handoffs, Operator replies, wakes, approvals."""
from __future__ import annotations

import logging
import re
from dataclasses import asdict

from app.engine.events import RunEvent

log = logging.getLogger(__name__)

VERSION = 1
FOLLOW_EVERY_S = 2
KEEPALIVE_S = 10

# Run events a TV never gets: they carry what a write would do and wait for the owner's decision.
HIDDEN_EVENTS = frozenset({"write_approval_requested", "write_approval_decided"})


# Inline media (the cast relay cannot fetch URLs): a text file larger than this is not sent, only named.
INLINE_TEXT_MAX = 48_000
MEDIA_NODES = frozenset({"display", "picker"})
_MEDIA_EXT = frozenset({"png", "jpg", "jpeg", "webp", "wav", "mp3", "ogg", "m4a", "mp4", "webm"})  # as the Display window


def media_refs(node_type: str, inputs: dict) -> list[tuple[str, str]]:
    """(storage node id, path) of each safe media file in a Display or Picker's `clip` input (one ref or a list)."""
    if node_type not in MEDIA_NODES or not isinstance(inputs, dict):
        return []
    clip = inputs.get("clip")
    out = []
    for item in clip if isinstance(clip, list) else [clip]:
        if not isinstance(item, dict):
            continue
        storage, path = item.get("storage"), item.get("path")
        if isinstance(storage, str) and re.fullmatch(r"[A-Za-z0-9_-]+", storage) and media_path_ok(path):
            out.append((storage, path))
    return out


def media_path_ok(path) -> bool:
    """A relative path to a media file a Display window shows: the only storage files a TV may read."""
    if not isinstance(path, str) or "." not in path or path.rpartition(".")[2].lower() not in _MEDIA_EXT:
        return False
    if path.startswith("/") or re.search(r"[\\\x00]", path) or re.match(r"[a-z][a-z0-9+.-]*:", path, re.I):
        return False
    return not any(seg in ("", ".", "..") for seg in path.split("/"))


def event_refs(node_types: dict[str, str], event: dict) -> list[tuple[str, str]]:
    """The media refs a (filtered) run event carries, by the type of the node it belongs to."""
    payload = event.get("payload")
    inputs = payload.get("inputs") if isinstance(payload, dict) else None
    return media_refs(node_types.get(event.get("node_id") or "", ""), inputs)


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
