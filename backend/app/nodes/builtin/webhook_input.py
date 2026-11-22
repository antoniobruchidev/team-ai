from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from app.engine.graph import Workflow
from app.nodes.base import NodeType, Port

TYPE = "webhook_input"


class WebhookInputConfig(BaseModel):
    sample: Any = {}


class WebhookInput(NodeType):
    family = "control"
    name = TYPE
    title = "Webhook input"
    description = ("Outputs the body of the webhook post that started the run, "
                   "or its sample when the run was started any other way")
    outputs = [Port("body", "json")]
    Config = WebhookInputConfig
    ui = {"color": "#f5b942"}

    async def run(self, ctx, inputs, config):
        return {"body": config.sample}


class _GivenBody(WebhookInput):
    """The `webhook_input` of a webhook-started run: it outputs the posted body, not the sample."""

    def __init__(self, body: Any) -> None:
        self.body = body

    async def run(self, ctx, inputs, config):
        return {"body": self.body}


def given_body(body: Any) -> NodeType:
    """A node type (an instance, as a run's `types` take) that outputs `body`."""
    return _GivenBody(body)


def webhook_inputs(wf: Workflow) -> list[str]:
    """The ids of the top-level Webhook input nodes; one inside a group does not count."""
    return [n.id for n in wf.nodes if n.type == TYPE]
