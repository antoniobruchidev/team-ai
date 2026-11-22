"""POST /package-health/<instance>: a deployed package's signed failure and heartbeat posts. Mounted
without the token dependency: the HMAC signature over the raw body is the route's only identity."""

from fastapi import APIRouter, HTTPException, Request, Response

from app.agents.profiles import NAME_RE
from app.hooks_common import parse_body, post_id, read_capped, signed

router = APIRouter()

HEALTH_MAX_BYTES = 64 * 1024
TOO_BIG = "a health post is at most 64 KB"


@router.post("/package-health/{name}", status_code=202)
async def post_health(name: str, request: Request, response: Response) -> dict:
    state = request.app.state
    store = state.run_store
    if not NAME_RE.fullmatch(name) or await store.package_instance_get(name) is None:
        raise HTTPException(404, "no such package instance")
    raw = await read_capped(request, HEALTH_MAX_BYTES)
    if raw is None:
        raise HTTPException(413, TOO_BIG)
    if not signed(lambda: state.package_secrets.get(name), request, raw):
        raise HTTPException(401, "bad signature")
    try:
        body = parse_body(raw)
    except (ValueError, RecursionError):  # bad UTF-8, NaN/Infinity and too-deep nesting included
        raise HTTPException(400, "the body is not JSON")
    if not isinstance(body, dict) or body.get("kind") not in ("failure", "heartbeat"):
        raise HTTPException(400, "kind is failure or heartbeat")
    try:
        pid = body.get("id") if body.get("id") is not None else post_id(request)
    except ValueError:
        raise HTTPException(400, "bad post id")
    if pid is not None and (not isinstance(pid, str) or not 0 < len(pid) <= 128):
        raise HTTPException(400, "bad post id")
    # taken before it is handled, in one statement, so two retries in flight cannot both pass
    if pid is not None and not await store.package_health_id_take(name, pid):
        response.status_code = 200
        return {"duplicate": True}
    health = state.package_health
    try:
        if body["kind"] == "heartbeat":
            await health.heartbeat(name, body)
        else:
            await health.failure(name, body)
    except ValueError as exc:
        if pid is not None:
            await store.package_health_id_release(name, pid)
        raise HTTPException(400, str(exc))
    except BaseException:
        if pid is not None:
            await store.package_health_id_release(name, pid)
        raise
    return {}
