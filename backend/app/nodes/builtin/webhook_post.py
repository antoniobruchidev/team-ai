from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeType, Port


class WebhookPostConfig(BaseModel):
    destination: str = ""


class WebhookPost(NodeType):
    family = "io"
    name = "webhook_post"
    title = "Webhook post"
    description = "Sends its input, signed, to a destination set in Settings → Webhooks, and outputs the reply"
    inputs = [Port("body", "json")]
    outputs = [Port("reply", "json")]
    Config = WebhookPostConfig
    ui = {"color": "#f5b942"}

    def missing(self, config):
        return [] if config.destination.strip() else ["pick the destination to post to"]

    async def run(self, ctx, inputs, config):
        return {"reply": await ctx.post_webhook(config.destination, inputs["body"])}
