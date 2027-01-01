"""Preview of a plan ticket's pull request: its branch head on a Codespace, tested, then served."""

import asyncio
import logging
import secrets

from app.codespaces.service import CodespaceError

log = logging.getLogger(__name__)

MACHINE = "basicLinux32gb"
MINUTES = 60
READY_WAIT_S = 120
TEST_TIMEOUT_S = 1800
TOKENS = "/tmp/preview-tokens"
_ENV = (f"HARNESS_DATA_DIR=/tmp/preview-data HARNESS_TOKENS_DIR={TOKENS} "
        "HARNESS_TICKETS_DIR=/tmp/preview-tickets HARNESS_DEVICE_APPROVAL=false")
_WRITE_TOKEN = f"umask 077 && mkdir -p {TOKENS} && cat > {TOKENS}/owner_token && echo '[]' > {TOKENS}/browser-sessions.json"
_START = (
    f"cd backend && {_ENV} nohup .venv/bin/uvicorn app.main:app --port 7440 >/tmp/preview-backend.log 2>&1 </dev/null & "
    "cd frontend && nohup npm run dev >/tmp/preview-web.log 2>&1 </dev/null & "
    "sleep 1"
)
_WAIT = (
    f"for i in $(seq 1 {READY_WAIT_S}); do curl -s localhost:7441 >/dev/null && exit 0; sleep 1; done; exit 1"
)


def job_name(ticket_id: int) -> str:
    return f"ticket-{ticket_id}-preview"


def _word(code: int) -> str:
    return "pass" if code == 0 else "fail"


def _reason(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, CodespaceError) else type(exc).__name__


async def run_preview(ticket_id: int, tickets, codespaces, notify) -> None:
    job = job_name(ticket_id)
    try:
        row = tickets.get(ticket_id)
        name = await codespaces.start(job, row["branch"], machine=MACHINE, minutes=MINUTES)
        code, out = await codespaces.run(name, "git rev-parse HEAD", push=False, timeout_s=120)
        commit = out.strip().splitlines()[-1] if code == 0 and out.strip() else ""
        if not commit:
            raise CodespaceError("could not read the branch head")
        back, _ = await codespaces.run(name, "scripts/test.sh", push=False, timeout_s=TEST_TIMEOUT_S)
        web, _ = await codespaces.run(name, "scripts/test-web.sh", push=False, timeout_s=TEST_TIMEOUT_S)
        tests = f"backend: {_word(back)} · web: {_word(web)}"
        token = secrets.token_urlsafe(32)
        code, _ = await codespaces.run(name, _WRITE_TOKEN, stdin=token, push=False, timeout_s=60)
        if code != 0:
            raise CodespaceError("could not prepare the preview")
        code, _ = await codespaces.run(name, _START, push=False, timeout_s=60)
        if code != 0:
            raise CodespaceError("could not start TeamAI in the Codespace")
        code, _ = await codespaces.run(name, _WAIT, push=False, timeout_s=READY_WAIT_S + 30)
        if code != 0:
            raise CodespaceError(f"the preview did not answer within {READY_WAIT_S} seconds")
        url = f"https://{name}-7441.app.github.dev"
        login = f"{url}/login?token={token}"
        codespaces.set_extra(job, login=login)
        row = await tickets.finish_preview(ticket_id, name, url, commit, tests)
        try:
            await notify(f"Preview ready for ticket {ticket_id}: {login}", row["workflow"])
        except Exception:  # noqa: BLE001 - the link is on the ticket either way
            log.info("preview notice for ticket %s not sent", ticket_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("preview of ticket %s failed (%s)", ticket_id, type(exc).__name__)
        try:
            await tickets.preview_failed(ticket_id, _reason(exc))
        except Exception:  # noqa: BLE001 - stopped or merged meanwhile
            pass
        try:
            await codespaces.finish(job)
        except Exception:  # noqa: BLE001 - the reaper retries
            pass
