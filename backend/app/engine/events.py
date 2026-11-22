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
    "agent_step_waiting",
    "agent_step_answered",
    "log",
    "usage",
    "operator_woken",
    "operator_emitted",
    "operator_done",
    "workflow_applied",
    "guard_tripped",
    "notified",
    "acknowledged",
    "write_approval_requested",
    "write_approval_decided",
    "tool_called",
    "tool_result",
    "service_started",  # {addresses}
    "service_event",  # {port, value}
    "service_stopped",  # {reason}
    "box_agent_done",  # {box, summary, reruns}: a package's box agent finished
]


class RunEvent(BaseModel):
    seq: int
    run_id: str
    ts: float
    type: EventType
    node_id: str | None = None
    iteration: int | None = None
    payload: dict = {}
