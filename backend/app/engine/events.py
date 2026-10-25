from typing import Literal

from pydantic import BaseModel

EventType = Literal[
    "run_started",
    "run_finished",
    "node_started",
    "node_chunk",
    "node_finished",
    "node_failed",
    "node_waiting_input",
    "node_input_received",
    "log",
    "usage",
]


class RunEvent(BaseModel):
    seq: int
    run_id: str
    ts: float
    type: EventType
    node_id: str | None = None
    iteration: int | None = None
    payload: dict = {}
