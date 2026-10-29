import json
import stat

import httpx
import pytest

from app.build.routine import ROUTINE_API_VERSION, RoutineRefused, RoutineService, RoutineUnknown
from app.config import Settings

TOKEN = "sk-SECRETROUTINETOKEN"
RID = "trig_abc123"
SESSION = "https://claude.ai/code/session_1"


@pytest.fixture
def settings(tmp_path):
    return Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", tickets_dir=tmp_path / "tickets",
    )


def make(settings, handler, configured=True):
    svc = RoutineService(settings, transport=httpx.MockTransport(handler))
    if configured:
        svc.configure(RID, TOKEN)
    return svc


async def test_fire_returns_the_session_url(settings):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"claude_code_session_url": SESSION})

    assert await make(settings, handler).fire("t") == SESSION
    req = seen[0]
    assert req.method == "POST"
    assert req.url.path == f"/v1/claude_code/routines/{RID}/fire"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert req.headers["anthropic-version"] == ROUTINE_API_VERSION
    assert json.loads(req.content) == {"text": "t"}


async def test_fire_unconfigured_is_refused(settings):
    with pytest.raises(RoutineRefused):
        await make(settings, lambda r: httpx.Response(200), configured=False).fire("t")


async def test_fire_4xx_is_refused_and_5xx_unknown(settings):
    with pytest.raises(RoutineRefused, match="401"):
        await make(settings, lambda r: httpx.Response(401)).fire("t")
    with pytest.raises(RoutineUnknown, match="502"):
        await make(settings, lambda r: httpx.Response(502)).fire("t")


async def test_fire_timeout_is_unknown(settings):
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(RoutineUnknown, match="ReadTimeout"):
        await make(settings, handler).fire("t")


async def test_fire_connect_error_is_refused(settings):
    def handler(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(RoutineRefused):
        await make(settings, handler).fire("t")


async def test_fire_without_a_claude_url_is_unknown(settings):
    h = lambda r: httpx.Response(200, json={"claude_code_session_url": "https://evil.example"})  # noqa: E731
    with pytest.raises(RoutineUnknown):
        await make(settings, h).fire("t")
    with pytest.raises(RoutineUnknown):
        await make(settings, lambda r: httpx.Response(200, json={})).fire("t")


async def test_configure_rejects_a_bad_id_and_keeps_the_token_private(settings):
    svc = make(settings, lambda r: httpx.Response(200), configured=False)
    for bad in ["abc", "trig_", "trig_a b", "trig_" + "a" * 101]:
        with pytest.raises(ValueError):
            svc.configure(bad, TOKEN)
    with pytest.raises(ValueError):
        svc.configure(RID, "bad token")
    assert svc.status() == {"configured": False, "routine_id": None}
    status = svc.configure(RID, TOKEN)
    assert status == {"configured": True, "routine_id": RID}
    assert TOKEN not in json.dumps(svc.status())
    assert stat.S_IMODE((settings.tokens_dir / "routine.json").stat().st_mode) == 0o600
    svc.forget()
    assert svc.status()["configured"] is False


async def test_errors_never_contain_the_token(settings):
    cases = [
        lambda r: httpx.Response(403, text=f"bad {TOKEN}"),
        lambda r: httpx.Response(500, text=f"bad {TOKEN}"),
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout(TOKEN, request=r)),
        lambda r: (_ for _ in ()).throw(httpx.ConnectError(TOKEN, request=r)),
    ]
    for handler in cases:
        with pytest.raises((RoutineRefused, RoutineUnknown)) as exc:
            await make(settings, handler).fire("t")
        assert TOKEN not in str(exc.value)
