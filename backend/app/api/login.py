import logging
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.api.devices import PAIRED_NAME
from app.api.identity import DEVICE_COOKIE, DEVICE_COOKIE_MAX_AGE, OWNER_COOKIE, SIGN_IN_MAX_AGE, device_gated, see_device
from app.engine.graph import slugify

router = APIRouter()

_TOKEN_IN_URL = re.compile(r"((?:token|pair|unlock)=)[^&\s\"]*")


class HideUrlTokens(logging.Filter):
    """Masks `token=`, `pair=` and `unlock=` in the URLs uvicorn logs (the sign-in link, WebSocket
    query tokens, the shell unlock)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_URL.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        return True


def hide_url_tokens() -> None:
    for name in ("uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, HideUrlTokens) for f in logger.filters):
            logger.addFilter(HideUrlTokens())


@router.get("/login", include_in_schema=False)
async def login(request: Request, token: str = "", pair: str = "", workflow: str = "") -> RedirectResponse:
    """Sets the owner cookie. A valid one-time `pair` code (Connect phone) also allows the device
    signing in from another machine; a used or expired one leaves it to wait for Allow. `workflow`
    is the slug to open."""
    principal = request.app.state.tokens.resolve(token)
    if principal is None or principal.kind != "owner":
        raise HTTPException(status_code=403, detail="bad token")
    response = RedirectResponse(f"/?workflow={workflow}" if workflow and workflow == slugify(workflow) else "/",
                                status_code=303)
    response.set_cookie(OWNER_COOKIE, token, max_age=SIGN_IN_MAX_AGE, httponly=True, samesite="lax", path="/")
    if pair and device_gated(request) and request.app.state.pair_codes.redeem(pair):
        device, _ = see_device(request, quiet=True)
        request.app.state.devices.allow(device, PAIRED_NAME)
        response.set_cookie(DEVICE_COOKIE, device, max_age=DEVICE_COOKIE_MAX_AGE, httponly=True,
                            samesite="lax", path="/")
    return response


class PairBody(BaseModel):
    pair: str = ""


@router.post("/api/login/pair", include_in_schema=False)
async def login_pair(request: Request, body: PairBody) -> dict:
    """The app's way into `/login?token=..&pair=..`: the Bearer token is the only credential (no
    cookie, no query) and is checked before the code is looked at, so a bad token never uses a
    code. Answers the device id to send as the `harness_device` cookie and its state. A device the
    owner denied stays denied, and its code is left unused."""
    auth = request.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    principal = request.app.state.tokens.resolve(value.strip()) if scheme.lower() == "bearer" else None
    if principal is None or principal.kind != "owner":
        raise HTTPException(status_code=403, detail="bad token")
    if not device_gated(request):
        return {"device": None, "state": "allowed"}
    # The cookie's device is looked up without creating one: a new device is recorded only once
    # we know whether the code redeemed, so a used, expired or missing code still tells the owner
    # a device is waiting (as any other new device does).
    cookie = request.cookies.get(DEVICE_COOKIE)
    known = request.app.state.devices.get(cookie) if cookie else None
    redeemed = bool(body.pair) and (known is None or known["status"] != "denied") \
        and request.app.state.pair_codes.redeem(body.pair)
    device, state = see_device(request, quiet=redeemed)
    if redeemed:
        request.app.state.devices.allow(device, PAIRED_NAME)
        state = "allowed"
    return {"device": device, "state": state}
