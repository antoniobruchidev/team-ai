import inspect
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ValidationError

from app.api.identity import Principal, from_this_machine, principal, require_owner, require_same_slug, require_write
from app.engine.boxes import agent_steps, box_agents
from app.engine.codegate import canvas_id, linked_folders
from app.engine.graph import ValidationIssue, Workflow, slugify, validate
from app.engine.wiring import storage_wiring
from app.library.proposals import shown_path
from app.nolinks import other_spelling
from app.serving import volumes as volumes_mod
from app.shell.lock import shell_allowed
from app.store.workflows import RESERVED
from app.superop.key import KEY

log = logging.getLogger(__name__)
router = APIRouter()


class CreateRequest(BaseModel):
    name: str


class RenameRequest(BaseModel):
    name: str


def _holds_container_data(state, wf: Workflow) -> list[ValidationIssue]:
    """An error on each Storage node that has a container's volume and is wired into code."""
    record = getattr(state, "volumes", None)
    if record is None:
        return []
    held = record.for_slug(wf.slug)
    if not held:
        return []
    registry = state.registry
    nodes = {n.id: n for n in wf.nodes}
    out, seen = [], set()
    for e in wf.edges:
        src, dst = nodes.get(e.source), nodes.get(e.target)
        if e.kind == "tool" or src is None or dst is None or src.type != "storage":
            continue
        if e.source not in held or e.source in seen or dst.type == "docker_service":
            continue
        try:
            inputs, _ = registry.ports_for(dst.type, dst.config)
        except (KeyError, ValidationError):
            continue
        if any(p.name == e.target_port and p.type == "storage" for p in inputs):
            seen.add(e.source)
            out.append(ValidationIssue(
                level="error", node_id=e.source,
                message=f"Storage {e.source} holds a container's data; delete its data first to use it from code"))
    return out


def _link_warning(written: str, real: str) -> str:
    shown = shown_path(real)
    said = f"{shown_path(written)} leads to {shown} through a link, so a save does not approve it. "
    if shown != real:  # a run may have named it: what is shown would be another path
        return said + "That is not the folder's exact name, which is very long or has hidden characters. Find out who put the link there"
    if other_spelling(written, real):
        return (f"{shown_path(written)} is {shown} on this Mac's disk, so a save does not approve it. "
                "Write the path exactly like that")
    return said + f"If {shown} is the folder you mean, write that as the path. If not, find out who put the link there"


def _with_waiting(request: Request, wf: Workflow, issues):
    """The issues plus one warning per node whose code the owner has not approved yet."""
    state = request.app.state
    waiting = state.code_gate.unapproved_paths(wf, state.registry)
    linked = linked_folders(wf, state.registry) if waiting else {}
    return wf, [
        *issues,
        *_holds_container_data(state, wf),
        *(
            ValidationIssue(
                level="warning", node_id=canvas_id(wf, path),
                message=("" if canvas_id(wf, path) == path else f"{path}: ")
                + "code waits for the owner's approval: propose it",
            )
            for path in waiting
        ),
        *(
            ValidationIssue(
                level="warning", node_id=canvas_id(wf, path),
                message=_link_warning(written, real),
            )
            for path in waiting for written, real in linked.get(path, {}).items()
        ),
    ]


LOCKED_FOLDER = ("This workflow would give access to a folder of the computer, {}. From another device that needs the shell "
                 "password: unlock the shell here first, then save again.")
DESK_FOLDER = "This workflow would give access to a folder of the computer, {}. Add it on the computer that TeamAI runs on."


async def _check_folders(request: Request, wf: Workflow, p: Principal, stored: Workflow | None = None) -> None:
    """A folder of the owner's disk is as good as a shell there. So a remote device's save that gives a new one needs
    the shell unlock, as a command does; nothing is saved without it."""
    state = request.app.state
    if p.kind != "owner" or from_this_machine(request):
        return
    new = await state.code_gate.new_folders(wf, state.registry, stored)
    if not new or state.settings.shell_handoff and shell_allowed(request, p, state.shell_lock):
        return
    raise HTTPException(403, (LOCKED_FOLDER if state.settings.shell_handoff else DESK_FOLDER).format(", ".join(new)))


async def _approve_owner_code(
    request: Request, wf: Workflow, p: Principal, stored: Workflow | None = None
) -> None:
    """After every save: the owner's introduced code is approved (never a text seen unapproved),
    and whatever is still unapproved is remembered as seen."""
    gate, registry = request.app.state.code_gate, request.app.state.registry
    if p.kind == "owner":
        await gate.approve_workflow(wf, registry, "owner", stored=stored)
        if stored is None:  # a new workflow: nothing of a deleted one with its name
            await request.app.state.run_store.folders_set(wf.slug, ())
        await gate.remember_folders(wf, registry, stored)
    await gate.record_unapproved(wf, registry)


LEFTOVER = "a deleted workflow with that name left its history; pick another name"


def _refuse_leftover_storage(request: Request, slug: str) -> None:
    state = request.app.state
    store = state.workflow_store
    if slug and not store._exists(slug) and os.path.lexists(state.settings.data_dir / "storage" / slug):
        raise HTTPException(409, LEFTOVER)
    if slug and not store._exists(slug) and _recorded_volumes(state, slug):
        raise HTTPException(409, LEFTOVER)


def _recorded_volumes(state, slug: str) -> dict[str, str]:
    record = getattr(state, "volumes", None)
    return record.for_slug(slug) if record is not None else {}


def _result(wf: Workflow, issues) -> dict:
    return {"workflow": wf.model_dump(mode="json"), "issues": [i.model_dump() for i in issues]}


@router.get("/workflows")
def list_workflows(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    rows = request.app.state.workflow_store.list()
    if p.kind == "operator":
        rows = [r for r in rows if r["slug"] == p.slug]
    runs = request.app.state.run_manager.live_by_slug()
    operator = request.app.state.operator
    waiting = request.app.state.run_manager.slugs_waiting_for_owner()
    return [{**r, "operator": operator.is_running(r["slug"]), "run": runs.get(r["slug"]),
             "waiting_for_you": r["slug"] in waiting} for r in rows]


@router.post("/workflows", status_code=201, dependencies=[Depends(require_owner)])
async def create_workflow(
    body: CreateRequest, request: Request, p: Principal = Depends(principal)
) -> dict:
    _refuse_leftover_storage(request, slugify(body.name))
    try:
        wf = request.app.state.workflow_store.create(body.name)
    except FileExistsError:
        raise HTTPException(409, "workflow already exists")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    await _approve_owner_code(request, wf, p)
    return wf.model_dump(mode="json")


@router.post("/workflows/import", status_code=201, dependencies=[Depends(require_owner)])
async def import_workflow(request: Request, p: Principal = Depends(principal)) -> dict:
    """A workflow file opened in the browser, stored under a free slug made from its name."""
    try:
        wf = Workflow.model_validate(await request.json())
    except (ValidationError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    wf, issues = validate(wf, request.app.state.registry)
    if any(i.level == "error" for i in issues):
        raise HTTPException(400, {"issues": [i.model_dump() for i in issues]})
    await _check_folders(request, wf, p)
    try:
        wf = request.app.state.workflow_store.add(wf)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if os.path.lexists(request.app.state.settings.data_dir / "storage" / wf.slug) or _recorded_volumes(
            request.app.state, wf.slug):
        request.app.state.workflow_store.delete(wf.slug)  # never inherit a deleted workflow's files or volumes
        raise HTTPException(409, LEFTOVER)
    await _approve_owner_code(request, wf, p)
    return wf.model_dump(mode="json")


@router.get("/workflows/{slug}", dependencies=[Depends(require_same_slug())])
async def get_workflow(slug: str, request: Request, p: Principal = Depends(principal)) -> dict:
    body = read_workflow(request, slug)
    if p.via == "remote":  # opening a workflow on the phone selects it for unrouted Telegram messages
        await request.app.state.run_store.tg_state_set("last_selected", slug)
    return body


def read_workflow(request: Request, slug: str) -> dict:
    """The workflow with its validation issues; reading it selects nothing."""
    try:
        wf = request.app.state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    return _result(*_with_waiting(request, *validate(wf, request.app.state.registry)))


@router.get("/workflows/{slug}/waiting", dependencies=[Depends(require_same_slug())])
def get_waiting(slug: str, request: Request) -> dict:
    """The nodes whose code waits for the owner's approval, for a canvas that follows live changes."""
    try:
        wf = request.app.state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    state = request.app.state
    return {"nodes": list(state.code_gate.unapproved(wf, state.registry))}


@router.put("/workflows/{slug}", dependencies=[Depends(require_write())])
async def put_workflow(
    slug: str, request: Request, p: Principal = Depends(principal)
) -> dict:
    try:
        wf = Workflow.model_validate(await request.json())
    except (ValidationError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    wf = wf.model_copy(update={"slug": slug})
    store = request.app.state.workflow_store
    try:
        stored = store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    if wf.revision != stored.revision:
        raise HTTPException(
            409,
            {"revision": stored.revision, "workflow": stored.model_dump(mode="json")},
        )
    wf, issues = validate(wf, request.app.state.registry)
    if any(i.level == "error" for i in issues):
        raise HTTPException(400, {"issues": [i.model_dump() for i in issues]})
    wf = await save_edit(request, stored, wf, p)
    return _result(*_with_waiting(request, wf, issues))


AGENT_IS_THE_OWNERS = "a box's agent is the owner's: propose it with propose_box_agent"


STEP_PROFILE_IS_THE_OWNERS = "an agent step's profile is the owner's: leave it empty and ask the owner to set it"


async def _check_agents(request: Request, stored: Workflow, wf: Workflow, p: Principal) -> None:
    """Box agents, by path, are the owner's to set: an Operator edit that adds, changes, removes or
    moves one is refused, and so is one that sets or changes an agent step's profile. Every profile
    the edit sets names one that exists."""
    before, after = box_agents(stored), box_agents(wf)
    if p.kind != "owner" and before != after:
        raise HTTPException(403, AGENT_IS_THE_OWNERS)
    for agent in {a.profile for path, a in after.items() if before.get(path) != a}:
        if await request.app.state.profiles.get(agent) is None:
            raise HTTPException(400, f"unknown profile: {agent}")
    registry = request.app.state.registry
    was = {path: n.config.get("profile", "") for path, n in agent_steps(stored, registry, open_masters=False).items()}
    now = {path: n.config.get("profile", "") for path, n in agent_steps(wf, registry, open_masters=False).items()}
    set_now = {path: name for path, name in now.items() if name and name != was.get(path, "")}
    if p.kind != "owner" and set_now:
        raise HTTPException(403, STEP_PROFILE_IS_THE_OWNERS)
    for name in set(set_now.values()):
        if await request.app.state.profiles.get(name) is None:
            raise HTTPException(400, f"unknown profile: {name}")


async def save_edit(request: Request, stored: Workflow, wf: Workflow, p: Principal) -> Workflow:
    """Save an edit of `stored` one revision on and tell the canvases following it. Group, ungroup
    and PUT all save here, so the agent check covers each."""
    await _check_agents(request, stored, wf, p)
    await _check_folders(request, wf, p, stored)
    wf = wf.model_copy(update={"revision": stored.revision + 1})
    request.app.state.workflow_store.save(wf)
    await _approve_owner_code(request, wf, p, stored)
    request.app.state.workflow_bus.publish(
        wf.slug,
        {"type": "workflow_changed", "revision": wf.revision, "by": p.kind,
         "workflow": wf.model_dump(mode="json")},
    )
    await sync_box_files(request.app.state, wf.slug, wf)
    return wf


async def sync_box_files(state, slug: str, wf: Workflow | None) -> None:
    """The box agents' subagent files follow a saved change; a failure never fails the save.
    The box wakes read the changed boxes at their next event."""
    box_wakes = getattr(state, "box_wakes", None)
    if box_wakes is not None:
        box_wakes.forget(slug)
    try:
        await state.operator.box_files.sync(slug, wf)
    except Exception:  # noqa: BLE001 - the change is saved; the next sync or Start catches up
        log.exception("box agent files of %s not synced", slug)


@router.delete("/workflows/{slug}", status_code=204, dependencies=[Depends(require_owner)])
async def delete_workflow(slug: str, request: Request) -> Response:
    state = request.app.state
    async with state.operator.lock(slug):
        _refuse_live(state, slug)
        if not state.workflow_store._exists(slug):
            raise HTTPException(404, "workflow not found")
        recorded = _recorded_volumes(state, slug)
        for node_id, name in recorded.items():  # every check before any removal: all of it goes or none
            try:
                users = await volumes_mod.volume_users(name) if await volumes_mod.volume_exists(name) else []
            except volumes_mod.VolumeError as exc:
                raise HTTPException(502, f"could not check the data of Storage {node_id}: {exc}; nothing was deleted")
            if users:
                raise HTTPException(409, f"Storage {node_id} (volume {name}) is still used by container "
                                         f"{', '.join(users)}; nothing was deleted")
        for node_id, name in recorded.items():
            try:
                await volumes_mod.remove_volume(name)
            except volumes_mod.VolumeError as exc:
                raise HTTPException(502, f"could not delete the data of Storage {node_id}: {exc}")
            state.volumes.forget(slug, node_id)  # one by one: a later failure leaves only what is still there
        try:
            request.app.state.workflow_store.delete(slug)
        except FileNotFoundError:
            raise HTTPException(404, "workflow not found")
        state.tv_tokens.revoke_slug(slug)  # a later workflow under this slug is not the one cast
        await state.run_store.clear_notify_phone(slug)  # nor does it inherit the phone switch
    async with state.webhooks_lock:
        for name in await state.run_store.webhooks_delete_workflow(slug):
            state.webhook_secrets.delete(name)
    return Response(status_code=204)


LIVE = "stop the operator and the run first"


def _refuse_live(state, slug: str) -> None:
    if state.operator.is_running(slug) or slug in state.run_manager.live_by_slug() or slug in state.voice_busy:
        raise HTTPException(409, LIVE)


async def _move_the_rest(state, old: str, new: str) -> list[str]:
    """What follows the committed rename; a step that fails leaves the rename standing and
    comes back as a warning."""
    warnings = []

    async def step(warning: str, fn) -> None:
        try:
            result = fn()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            log.warning("rename %s -> %s: %s failed: %s", old, new, warning, exc)
            warnings.append(warning)

    def work_dir() -> None:
        src, dst = state.operator.work_dir(old), state.operator.work_dir(new)
        if src.exists() and not dst.exists():
            src.rename(dst)

    def storage() -> None:
        base = state.settings.data_dir / "storage"
        if (base / old).exists() and not (base / new).exists():
            (base / old).rename(base / new)

    await step(f"storage files still under {old}", storage)
    await step(f"tickets still name {old}", lambda: state.tickets.rename_workflow(old, new))
    await step(f"library versions still credit operator:{old}",
               lambda: state.library.rename_proposer(f"operator:{old}", f"operator:{new}"))
    await step(f"the Operator's folder {state.operator.work_dir(old)} was not renamed", work_dir)
    async def webhooks() -> None:
        async with state.webhooks_lock:
            await state.run_store.webhooks_rename_workflow(old, new)

    await step(f"webhooks still point at {old}", webhooks)
    await step("the old Operator token could not be revoked", lambda: state.tokens.revoke_operator(old))
    state.replies.rename(old, new)
    return warnings


@router.post("/workflows/{slug}/rename", dependencies=[Depends(require_owner)])
async def rename_workflow(slug: str, body: RenameRequest, request: Request) -> dict:
    """Moves the workflow, and everything keyed on its slug, to the slug of the new name."""
    state = request.app.state
    store = state.workflow_store
    row = next((r for r in store.list() if r["slug"] == slug), None)
    if row is None:
        raise HTTPException(404, "workflow not found")
    if row["source"] == "example" or row["has_example"]:
        raise HTTPException(400, "a shipped example cannot be renamed")
    name = body.name.strip()
    new = slugify(name)
    if not new:
        raise HTTPException(422, "name must contain letters or digits")
    if new == KEY:
        raise HTTPException(422, RESERVED)
    async with state.operator.lock(slug):
        _refuse_live(state, slug)
        wf = store.load(slug)
        if new == slug:
            wf = wf.model_copy(update={"name": name, "revision": wf.revision + 1})
            store.save(wf)
            doc = wf.model_dump(mode="json")
            state.workflow_bus.publish(
                slug, {"type": "workflow_changed", "revision": wf.revision, "by": "owner", "workflow": doc}
            )
            return {"workflow": doc, "warnings": []}
        if store._exists(new):
            raise HTTPException(409, "workflow already exists")
        if await state.run_store.slug_has_rows(new):
            raise HTTPException(409, "a deleted workflow with that name left its history; pick another name")
        if os.path.lexists(state.settings.data_dir / "storage" / new) or _recorded_volumes(state, new):
            raise HTTPException(409, "a deleted workflow with that name left its history; pick another name")
        wf = wf.model_copy(update={"slug": new, "name": name, "revision": wf.revision + 1})
        try:
            store.save_new(wf)  # a workflow created under `new` meanwhile is never overwritten
        except FileExistsError:
            raise HTTPException(409, "workflow already exists")
        try:
            state.volumes.rename_workflow(slug, new)  # the container data moves with the workflow or not at all
        except Exception:
            log.exception("rename %s -> %s: the volume record could not be moved", slug, new)
            store.delete(new)
            raise HTTPException(500, "rename failed; the container data could not be moved, nothing was renamed")
        try:
            await state.run_store.rename_workflow(slug, new)
        except Exception:
            log.exception("rename %s -> %s: the database step failed", slug, new)
            try:
                state.volumes.rename_workflow(new, slug)
            except Exception:
                log.exception("rename %s -> %s: the volume record could not be moved back", slug, new)
                store.delete(new)
                raise HTTPException(500, f"rename failed, and the record of its container data could not be moved "
                                         f"back: it still names {new}; see the backend log")
            store.delete(new)
            raise HTTPException(500, "rename failed; nothing was renamed")
        warnings = await _move_the_rest(state, slug, new)
        store.delete(slug)
        state.tv_tokens.revoke_slug(slug)
    return {"workflow": wf.model_dump(mode="json"), "warnings": warnings}


@router.get("/workflows/{slug}/volumes", dependencies=[Depends(require_owner)])
async def list_volumes(slug: str, request: Request) -> list[dict]:
    """Each container volume the workflow holds, for the delete confirmation: the Storage box's title
    (its id when the box is gone or the workflow file cannot be read) and the size, null when Podman
    cannot say."""
    state = request.app.state
    try:
        if not state.workflow_store._exists(slug):
            raise FileNotFoundError(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    try:
        titles = {n.id: n.title or n.id for n in state.workflow_store.load(slug).nodes}
    except (OSError, ValueError):  # unreadable: the delete still removes these, so list them by node id
        titles = {}
    rows = []
    for node_id, name in _recorded_volumes(state, slug).items():
        try:
            size = await volumes_mod.volume_bytes(name)
        except volumes_mod.VolumeError:
            size = None
        rows.append({"node_id": node_id, "title": titles.get(node_id, node_id), "bytes": size})
    return rows
