"""POST /hooks/<name>: a signed post starts the webhook's workflow. Mounted without the token
dependency: the HMAC signature over the raw body is the route's only identity."""

from fastapi import APIRouter, HTTPException, Request, Response

from app.api.runs import StartRequest, launch_run
from app.hooks_common import keep_taken, parse_body, post_id, read_capped, release, reserve, signed, take, unreserve
from app.nodes.builtin.webhook_input import TYPE, given_body
from app.webhooks import webhook_input_problem

router = APIRouter()

TOO_BIG = "a webhook body is at most 256 KB"
BAD_SIGNATURE = "bad signature"


@router.post("/hooks/{name}", status_code=202)
async def post_hook(name: str, request: Request, response: Response) -> dict:
    state = request.app.state
    store = state.run_store
    hook = await store.webhook_get(name)
    if hook is None:
        raise HTTPException(404, "no such webhook")  # not logged: there is no webhook to log it on

    async def refuse(status: int, detail: str):
        await store.webhook_post_add(name, status, detail, None)
        raise HTTPException(status, detail)

    raw = await read_capped(request)
    if raw is None:
        await refuse(413, TOO_BIG)
    if not signed(lambda: state.webhook_secrets.accepted(name), request, raw):
        await refuse(401, BAD_SIGNATURE)
    if not hook["enabled"]:
        await refuse(403, "webhook is off")
    try:
        value = parse_body(raw)
    except (ValueError, RecursionError):  # bad UTF-8, NaN/Infinity and too-deep nesting included
        await refuse(400, "the body is not JSON")
    try:
        pid = post_id(request)
    except ValueError:
        await refuse(400, "bad post id")
    if pid is None:
        return await _start(request, response, name, hook, value, None, refuse)
    # reserved before the store is asked, so two retries in flight cannot both pass the check
    if not reserve(state.webhook_reserved, name, pid):
        await refuse(409, "this post is being taken")
    try:
        first = await store.webhook_post_id_get(name, pid)
        if first is not None:  # a retry: answered with the first run, not logged as a refusal
            response.status_code = 200
            return {"run_id": first, "duplicate": True}
        return await _start(request, response, name, hook, value, pid, refuse)
    finally:
        unreserve(state.webhook_reserved, name, pid)


async def _start(request: Request, response: Response, name: str, hook: dict, value, pid: str | None,
                 refuse) -> dict:
    state = request.app.state
    store = state.run_store
    slug = hook["slug"]
    try:
        wf = state.workflow_store.load(slug)
    except FileNotFoundError:
        await refuse(404, "workflow not found")
    problem = webhook_input_problem(wf)
    if problem is not None:
        await refuse(409, problem)
    if not take(state.webhook_taken, name, request):  # no await between this check and the mark
        await refuse(409, "this post was already taken")
    try:
        await keep_taken(store, state.webhook_taken, name, request)
        record = await launch_run(request, slug, StartRequest(), types={TYPE: given_body(value)})
    except HTTPException as exc:  # launch_run's own refusals: issues, serving, a vanished workflow
        await release(store, state.webhook_taken, name, request)
        if not isinstance(exc.detail, str):  # the validation issues: the workflow, not the post, is at fault
            await store.webhook_post_add(name, 409, "the workflow does not validate", None)
            raise HTTPException(409, exc.detail)
        await store.webhook_post_add(name, exc.status_code, exc.detail, None)
        raise
    if pid is not None:
        await store.webhook_post_id_add(name, pid, record.id)
    await store.webhook_post_add(name, 202, "started", record.id)
    return {"run_id": record.id}
