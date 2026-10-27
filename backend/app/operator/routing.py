"""Routes the owner's inbound Telegram messages to a workflow and wakes its operator."""

from __future__ import annotations

import logging

from app.nodes.builtin.operator import TELEGRAM
from app.operator.escalation import EscalationService
from app.operator.telegram import NotPaired, TelegramError, TelegramService
from app.operator.wake import WakeService
from app.store.runs import RunStore
from app.store.workflows import WorkflowStore

log = logging.getLogger(__name__)

NO_ROUTE = "No workflow to route this to: reply to one of my messages, or open a workflow on the phone first."


class Router:
    def __init__(
        self, run_store: RunStore, telegram: TelegramService, escalations: EscalationService,
        wake: WakeService, workflow_store: WorkflowStore,
    ) -> None:
        self.run_store = run_store
        self.telegram = telegram
        self.escalations = escalations
        self.wake = wake
        self.workflow_store = workflow_store

    async def route(self, row: dict) -> str | None:
        """Pick the workflow for a stored inbound message; None (with a reply) when there is none."""
        slug, escalation, run_id = await self._target(row)
        if slug is None:
            await self._reply(NO_ROUTE)
            return None
        await self.run_store.tg_route(row["id"], slug, escalation["id"] if escalation else None, run_id)
        if escalation is not None and escalation["acked_at"] is None:
            await self.escalations.ack(escalation["id"], "telegram")
        await self._reply(f"Routed to {slug}.", slug=slug)
        mode = (await self.run_store.get_workflow_settings(slug))["operator_mode"]
        await self.wake.enqueue(
            slug, run_id or "", TELEGRAM, None,
            {"message_id": row["id"], "text": row["text"], "escalation_id": escalation["id"] if escalation else None},
            mode,
        )
        return slug

    async def _target(self, row: dict) -> tuple[str | None, dict | None, str | None]:
        """(workflow, escalation, run) the message is about."""
        if row.get("reply_to_tg") is not None:
            out = await self.run_store.tg_out_by_tg_id(row["reply_to_tg"])
            if out is not None and out["workflow_slug"]:
                esc = await self.run_store.esc_get(out["escalation_id"]) if out["escalation_id"] else None
                run_id = esc["run_id"] if esc else out["run_id"]
                if esc is not None and (esc.get("kind") or "page") != "page":
                    esc = None  # only Approve/Reject end a write or proposal page
                return out["workflow_slug"], esc, run_id
        if open_escalations := await self.run_store.esc_open(kind="page"):
            newest = open_escalations[0]
            return newest["workflow_slug"], newest, newest["run_id"]
        if (selected := await self.run_store.tg_state_get("last_selected")) is not None:
            try:
                self.workflow_store.load(selected)
            except FileNotFoundError:
                return None, None, None
            return selected, None, None
        return None, None, None

    async def _reply(self, text: str, slug: str | None = None) -> None:
        try:
            await self.telegram.send(text, slug=slug)
        except (TelegramError, NotPaired):
            log.warning("could not send the routing reply %r", text, exc_info=True)
