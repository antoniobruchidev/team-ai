import asyncio
import logging
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.identity import Principal, principal, require_owner, require_same_slug
from app.codespaces.service import CodespaceError
from app.codespaces.preview import job_name, run_preview
from app.build.launch import LaunchFailed, LaunchUnknown, doc_paths, launch, slug_for
from app.github.service import EXPOSED, GitHubError, issue_text
from app.github.watch import poll_once
from app.nodes.builtin.operator import TICKET
from app.operator.telegram import NotPaired, TelegramError
from app.store.tickets import TicketError, TicketLimit, TicketNotFound, TicketStateError

router = APIRouter()
log = logging.getLogger(__name__)


class TicketBody(BaseModel):
    title: str
    kind: str
    body: str
    run_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class Revision(BaseModel):
    title: str
    body: str


class ReturnBody(BaseModel):
    notes: str


class SendBody(BaseModel):
    auth: Literal["subscription", "api"]
    revision: int


class ApproveBody(BaseModel):
    revision: int


class BuildBody(BaseModel):
    auth: Literal["subscription", "api"]
    via: Literal["auto", "actions", "codespace"] = "auto"


class DismissBody(BaseModel):
    reason: str


async def _review(action):
    """Run a store call, mapping its errors onto HTTP statuses."""
    try:
        return await action
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    except TicketStateError as exc:
        raise HTTPException(409, str(exc))
    except TicketError as exc:
        raise HTTPException(422, str(exc))


@router.post("/workflows/{slug}/tickets", status_code=201)
async def file_ticket(
    slug: str, body: TicketBody, request: Request, p: Principal = Depends(require_same_slug()),
) -> dict:
    if p.kind != "operator":
        raise HTTPException(403, "operators file tickets")
    try:
        return await request.app.state.tickets.file(slug, body.title, body.kind, body.body, body.run_id)
    except TicketLimit as exc:
        raise HTTPException(409, str(exc))
    except TicketError as exc:
        raise HTTPException(422, str(exc))


@router.get("/tickets")
async def list_tickets(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    return request.app.state.tickets.list(p.slug if p.kind == "operator" else None)


@router.post("/tickets/refresh")
async def refresh_tickets(request: Request, _: Principal = Depends(require_owner)) -> list[int]:
    changed = await poll_once(
        request.app.state.tickets, request.app.state.github, request.app.state.ticket_notify,
        request.app.state.codespaces,
    )
    if changed:  # a pull request merged since startup may already be in the running checkout
        await request.app.state.check_live()
    return changed


@router.get("/tickets/{id}")
async def get_ticket(id: int, request: Request, p: Principal = Depends(principal)) -> dict:
    try:
        row = request.app.state.tickets.get(id)
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    if p.kind == "operator" and p.slug != row["workflow"]:
        raise HTTPException(403, "operator token is bound to another workflow")
    return row


@router.put("/tickets/{id}")
async def edit_ticket(id: int, body: Revision, request: Request, _: Principal = Depends(require_owner)) -> dict:
    return await _review(request.app.state.tickets.edit(id, body.title, body.body))


@router.post("/tickets/{id}/return")
async def return_ticket(id: int, body: ReturnBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    row = await _review(request.app.state.tickets.send_back(id, body.notes))
    slug = row["workflow"]
    mode = (await request.app.state.run_store.get_workflow_settings(slug))["operator_mode"]
    value = {"id": id, "event": "returned", "notes": body.notes}
    await request.app.state.wake.enqueue(slug, "", TICKET, None, value, mode)
    return row


@router.post("/tickets/{id}/dismiss")
async def dismiss_ticket(id: int, body: DismissBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    row = await _review(request.app.state.tickets.dismiss(id, body.reason))
    task = request.app.state.preview_tasks.pop(id, None)
    if task is not None:
        task.cancel()
        await asyncio.wait({task}, timeout=5)  # bounded: a Codespace created mid-cancel is then registered
    for job in (job_name(id), f"ticket-{id}-build"):
        try:
            await request.app.state.codespaces.finish(job)
        except Exception as exc:  # noqa: BLE001 - the reaper retries
            log.warning("ticket %s: Codespace %s not deleted (%s)", id, job, type(exc).__name__)
    try:
        await request.app.state.tickets.stop_preview(id)
    except Exception as exc:  # noqa: BLE001 - not a plan ticket, or already stopped
        log.info("ticket %s: preview not stopped (%s)", id, type(exc).__name__)
    return row


@router.post("/workflows/{slug}/tickets/{id}/revise")
async def revise_ticket(
    slug: str, id: int, body: Revision, request: Request, p: Principal = Depends(require_same_slug()),
) -> dict:
    if p.kind != "operator":
        raise HTTPException(403, "operators revise tickets")
    return await _review(request.app.state.tickets.revise(slug, id, body.title, body.body))


@router.get("/tickets/{id}/outgoing")
async def outgoing(
    id: int, request: Request, auth: Literal["subscription", "api"] | None = None, _: Principal = Depends(require_owner),
) -> dict:
    """Exactly what Send would post, for the confirmation."""
    try:
        ticket = request.app.state.tickets.get(id)
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    if ticket["kind"] == "plan":
        raise HTTPException(409, f"ticket {id} is a plan ticket; it is approved, never sent as an issue")
    if ticket["status"] != "open":
        raise HTTPException(409, f"ticket {id} is {ticket['status']}, not open")
    auth = auth or (await request.app.state.github.status())["default_auth"]
    title, body = issue_text(ticket)
    return {"title": title, "body": body, "labels": [f"claude:{auth}"], "revision": ticket["revisions"][-1]["n"]}


@router.post("/tickets/{id}/send")
async def send_ticket(id: int, body: SendBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    github, tickets = request.app.state.github, request.app.state.tickets
    status = await github.status()
    if not status["configured"]:
        raise HTTPException(409, "GitHub is not set up")
    if status["exposed"]:
        raise HTTPException(409, EXPOSED)
    await _review(tickets.begin_send(id, body.revision))  # the lock: a second send finds `sending`, a stale revision is refused
    try:
        title, text = issue_text(tickets.get(id))
        url = await github.create_issue(title, text, [f"claude:{body.auth}"])
    except GitHubError as exc:
        await tickets.abort_send(id)
        raise HTTPException(502, {"error": "github_failed", "message": str(exc)})
    except BaseException:
        await tickets.abort_send(id)
        raise
    return await _review(tickets.finish_send(id, url, body.auth))


async def _github_ready(request: Request):
    github = request.app.state.github
    status = await github.status()
    if not status["configured"]:
        raise HTTPException(409, "GitHub is not set up")
    if status["exposed"]:
        raise HTTPException(409, EXPOSED)
    return github


def _plan_ticket(request: Request, id: int) -> dict:
    try:
        ticket = request.app.state.tickets.get(id)
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    if ticket["kind"] != "plan":
        raise HTTPException(409, f"ticket {id} is not a plan ticket")
    return ticket


def _target(ticket: dict, day: str) -> tuple[str, str]:
    """The branch and the document path an approval of this ticket's current stage would use."""
    design, plan = doc_paths(ticket["title"], day)
    branch = ticket["branch"] or f"feat/{slug_for(ticket['title'])}"
    if ticket["stage"] == "design":
        return branch, ticket["design_path"] or design
    return branch, ticket["plan_path"] or plan


@router.get("/tickets/{id}/approval")
async def approval(id: int, request: Request, _: Principal = Depends(require_owner)) -> dict:
    """Where Approve would commit, for the confirmation. The branch may gain a -2 suffix on creation."""
    await _github_ready(request)
    ticket = _plan_ticket(request, id)
    branch, path = _target(ticket, datetime.now(UTC).strftime("%Y-%m-%d"))
    return {"stage": ticket["stage"], "branch": branch, "path": path, "revision": ticket["revisions"][-1]["n"]}


@router.post("/tickets/{id}/approve")
async def approve_ticket(id: int, body: ApproveBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    github, tickets = await _github_ready(request), request.app.state.tickets
    await _review(tickets.begin_approve(id, body.revision))  # the lock: `committing` until the commit lands or is undone
    try:
        ticket = tickets.get(id)
        stage, text = ticket["stage"], ticket["body"] + "\n"
        branch, path = _target(ticket, datetime.now(UTC).strftime("%Y-%m-%d"))
        if ticket["branch"] and (not ticket["head_commit"] or await github.branch_sha(branch) != ticket["head_commit"]):
            # Someone else pushed since the backend's last commit: refuse rather than approve what the owner did not read.
            await tickets.abort_approve(id)
            raise HTTPException(409, "the branch moved since the last approval")
        if stage == "design":
            if not ticket["branch"]:
                # A first attempt may have created the branch before its commit failed; reuse it while untouched.
                existing = await github.branch_sha(branch)
                if existing is None or existing != await github.branch_sha("main"):
                    branch = await github.create_branch(branch)
            commit = await github.put_file(branch, path, text, f"docs: {ticket['title']} design")
        else:
            commit = await github.put_file(branch, path, text, f"docs: {ticket['title']} plan")
    except HTTPException:
        raise
    except GitHubError as exc:
        await tickets.abort_approve(id)
        raise HTTPException(502, {"error": "github_failed", "message": str(exc)})
    except BaseException:
        await tickets.abort_approve(id)
        raise
    if stage == "plan":
        return await _review(tickets.finish_plan(id, path, commit))
    row = await _review(tickets.finish_design(id, branch, path, commit))
    slug = row["workflow"]
    mode = (await request.app.state.run_store.get_workflow_settings(slug))["operator_mode"]
    value = {"id": id, "event": "design_approved", "branch": branch, "path": path}
    await request.app.state.wake.enqueue(slug, "", TICKET, None, value, mode)
    return row


@router.post("/tickets/{id}/reopen-design")
async def reopen_design(id: int, request: Request, _: Principal = Depends(require_owner)) -> dict:
    return await _review(request.app.state.tickets.reopen_design(id))


@router.post("/tickets/{id}/build")
async def build_ticket(id: int, body: BuildBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    github, tickets = await _github_ready(request), request.app.state.tickets
    previous = await _review(tickets.begin_launch(id))  # the lock: a second Start finds `launching`
    try:
        ticket = tickets.get(id)
        if await github.branch_sha(ticket["branch"]) != ticket["plan_commit"]:
            await tickets.abort_launch(id, previous)
            raise HTTPException(409, "the branch moved since the plan was approved")
        route, url = await launch(ticket, github, request.app.state.routine, body.auth, via=body.via,
                                  codespaces=request.app.state.codespaces, claude=request.app.state.claude_token)
    except HTTPException:
        raise
    except LaunchUnknown as exc:
        await tickets.launch_unknown(id, exc.route, str(exc))
        raise HTTPException(502, {"error": "launch_unknown", "message": str(exc)})
    except (LaunchFailed, GitHubError) as exc:
        await tickets.abort_launch(id, previous)
        raise HTTPException(502, {"error": "launch_failed", "message": str(exc)})
    except BaseException:
        await tickets.abort_launch(id, previous)
        raise
    row = await _review(tickets.finish_launch(id, route, url))
    try:
        await request.app.state.telegram.send(f"Build started for ticket {id}: {row['title']}\n{url}", slug=row["workflow"])
    except (NotPaired, TelegramError) as exc:
        log.info("build-started notice for ticket %s not sent: %s", id, exc)
    return row


def _preview_view(request: Request, row: dict) -> dict:
    rec = request.app.state.codespaces.record(job_name(row["id"])) or {}
    return {"status": row.get("preview_status"), "url": row.get("preview_url"),
            "login_url": (rec.get("extra") or {}).get("login"), "commit": row.get("preview_commit"),
            "tests": row.get("preview_tests")}


@router.post("/tickets/{id}/preview", status_code=202)
async def start_preview(id: int, request: Request, response: Response, _: Principal = Depends(require_owner)) -> dict:
    await _github_ready(request)
    _plan_ticket(request, id)
    state, tickets = request.app.state, request.app.state.tickets
    try:
        row = await tickets.begin_preview(id)
    except TicketStateError as exc:
        row = tickets.get(id)
        if row.get("preview_status") in ("starting", "ready"):  # pressing Preview again shows the existing one
            response.status_code = 200
            return row
        raise HTTPException(409, str(exc))
    task = asyncio.create_task(run_preview(id, tickets, state.codespaces, state.ticket_notify))
    state.preview_tasks[id] = task  # held here so it is not garbage-collected
    task.add_done_callback(lambda t: state.preview_tasks.pop(id, None) if state.preview_tasks.get(id) is t else None)
    return row


@router.get("/tickets/{id}/preview")
async def get_preview(id: int, request: Request, _: Principal = Depends(require_owner)) -> dict:
    return _preview_view(request, _plan_ticket(request, id))


@router.post("/tickets/{id}/preview/stop")
async def stop_preview(id: int, request: Request, _: Principal = Depends(require_owner)) -> dict:
    _plan_ticket(request, id)
    task = request.app.state.preview_tasks.pop(id, None)
    if task is not None:
        task.cancel()
        await asyncio.wait({task}, timeout=5)  # bounded: a Codespace created mid-cancel is then registered
    try:
        await request.app.state.codespaces.finish(job_name(id))
    except CodespaceError as exc:
        raise HTTPException(502, {"error": "codespace_failed", "message": str(exc)})
    return await _review(request.app.state.tickets.stop_preview(id))
