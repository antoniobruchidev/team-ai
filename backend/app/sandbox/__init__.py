"""Sandboxed runs for workflow code: bwrap inside a systemd user service in a shared slice."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .core import Limits, Mount, Sandbox, SandboxUnavailable, Spawned, UnavailableSandbox, mb_text

if TYPE_CHECKING:
    from app.config import Settings

__all__ = ["Limits", "Mount", "Sandbox", "SandboxUnavailable", "Spawned", "UnavailableSandbox", "get_sandbox",
           "mb_text", "set_sandbox", "start_sandbox"]

_sandbox: Sandbox = UnavailableSandbox("not started")


def get_sandbox() -> Sandbox:
    return _sandbox


def set_sandbox(s: Sandbox) -> None:
    global _sandbox
    _sandbox = s


async def start_sandbox(settings: Settings) -> Sandbox:
    """A started SystemdSandbox, or an UnavailableSandbox carrying the failed check.

    Callers go through this module attribute (`app.sandbox.start_sandbox`): tests patch it.
    """
    from .systemd import SystemdSandbox

    try:
        return await SystemdSandbox.start(settings)
    except SandboxUnavailable as e:
        return UnavailableSandbox(str(e))
