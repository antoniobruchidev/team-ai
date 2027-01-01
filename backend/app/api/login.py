import json
import logging
import re
import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.api.devices import PAIRED_NAME
from app.api.identity import DEVICE_COOKIE, SESSION_COOKIE, SIGN_IN_MAX_AGE, device_cookie_header, device_gated, over_https, see_device
from app.engine.graph import slugify

router = APIRouter()

PAGE_KEY = "teamai.sign-in"  # in localStorage; frontend/src/api/signIn.ts reads it

_TOKEN_IN_URL = re.compile(r"((?:token|pair|unlock|media)=)[^&\s\"]*")


class HideUrlTokens(logging.Filter):
    """Masks `token=`, `pair=`, `unlock=` and `media=` in the URLs uvicorn logs (the sign-in link, WebSocket
    query tokens, the shell unlock, pictures and downloads)."""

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


def _sign_in_page(key: str, media: str, to: str) -> HTMLResponse:
    """Stores the page key where only this host and port can read it, then opens the canvas. The link with the token
    does not stay in the browser's history."""
    nonce = secrets.token_urlsafe(16)
    values = json.dumps({"key": key, "media": media, "to": to}).replace("<", "\\u003c")
    page = f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>TeamAI</title>
<p id="said">Signing in…</p><noscript><p>TeamAI needs JavaScript. Turn it on for this address and open the link again.</p></noscript>
<script nonce="{nonce}">
const signIn = {values}
try {{
  localStorage.setItem('{PAGE_KEY}', JSON.stringify({{key: signIn.key, media: signIn.media}}))
  location.replace(signIn.to)
}} catch {{
  document.getElementById('said').textContent =
    'This browser does not let TeamAI keep your sign-in. Allow site data for this address, or leave the private window, then open the link again.'
}}
</script></html>
"""
    return HTMLResponse(page, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; frame-ancestors 'none'; base-uri 'none'"})


@router.get("/login", include_in_schema=False)
async def login(request: Request, token: str = "", pair: str = "", workflow: str = "") -> HTMLResponse:
    """Signs this browser in, with its own two halves and never the token (app/browser_sessions.py). A valid one-time
    `pair` code (Connect phone) also allows the device signing in from another machine; a used or expired one leaves it
    to wait for Allow. `workflow` is the slug to open."""
    principal = request.app.state.tokens.resolve(token)
    if principal is None or principal.kind != "owner":
        raise HTTPException(status_code=403, detail="bad token")
    secure, device = over_https(request), None
    if device_gated(request):  # the sign-in belongs to this device from the start, and the owner hears of a new one
        paired = bool(pair) and request.app.state.pair_codes.redeem(pair)
        device, _ = see_device(request, quiet=paired)
        if paired:
            request.app.state.devices.allow(device, PAIRED_NAME)
    signed_in = request.app.state.browser_sessions.sign_in(principal.via, request.cookies.get(SESSION_COOKIE), device)
    response = _sign_in_page(signed_in.key, signed_in.media,
                             f"/?workflow={workflow}" if workflow and workflow == slugify(workflow) else "/")
    response.set_cookie(SESSION_COOKIE, signed_in.cookie, max_age=SIGN_IN_MAX_AGE, httponly=True, samesite="lax",
                        path="/", secure=secure)
    if device is not None:
        response.headers.append("set-cookie", device_cookie_header(device, secure))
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
