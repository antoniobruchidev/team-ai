"""A deployed package's whole settings.json, as the deploy command's `settings` verb writes it: the
addresses it listens on, how it reaches TeamAI, its agents and, for a package that names them, the
services its server reaches. Names and addresses only: no key value is ever part of it."""

from __future__ import annotations

from app.deployer.entries import ServerView

HEARTBEAT_S = 300


def settings_file(*, listen: list[str], teamai_url: str | None, instance: str, agents: dict | None,
                  manifest: dict, view: ServerView, folders: dict[str, str] | None = None) -> dict:
    """The file for the version whose `manifest` is given. `view`: that manifest's services as the
    server lists them; an id the server does not list is left out."""
    out: dict = {"listen": list(listen), "heartbeat_s": HEARTBEAT_S,
                 "teamai": {"url": teamai_url, "instance": instance}, "agents": agents}
    if manifest.get("local_services"):
        out["local_services"] = view.services
        out["local_services_absent"] = view.absent
    if manifest.get("folders"):
        out["folders"] = folders or {}
    return out
