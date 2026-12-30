"""Sandboxed runs for workflow code: bwrap inside a systemd user service on Linux, a Seatbelt profile on a Mac."""
from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from .core import (Limits, Mount, Sandbox, SandboxUnavailable, Spawned, UnavailableSandbox, mb_text,
                   shares_loopback)

if TYPE_CHECKING:
    from app.config import Settings

__all__ = ["Limits", "Mount", "Sandbox", "SandboxUnavailable", "Spawned", "UnavailableSandbox", "get_sandbox",
           "mb_text", "set_sandbox", "shares_loopback", "start_sandbox"]

_sandbox: Sandbox = UnavailableSandbox("not started")


def get_sandbox() -> Sandbox:
    return _sandbox


def set_sandbox(s: Sandbox) -> None:
    global _sandbox
    _sandbox = s


async def start_sandbox(settings: Settings) -> Sandbox:
    """A started sandbox of this system (SystemdSandbox, MacSandbox), or an UnavailableSandbox carrying the failed check.

    Callers go through this module attribute (`app.sandbox.start_sandbox`): tests patch it.
    """
    try:
        if sys.platform == "darwin":
            from .macos import MacSandbox

            return await MacSandbox.start(settings)
        from .systemd import SystemdSandbox

        return await SystemdSandbox.start(settings)
    except SandboxUnavailable as e:
        return UnavailableSandbox(str(e))
