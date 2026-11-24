import json
import secrets
from collections.abc import Iterable
from pathlib import Path

from app.store.private_file import write_private_json


class WebhookSecrets:
    """One signing secret per webhook name, in a file only the owner can read.

    Rotation grace, in a second file beside this one: `sent` is the secret each deployment
    ("<server>/<slug>") was last sent for each webhook it posts to, and `held` is, per webhook, each
    deployment still holding an older secret after a rotation. A held secret stays accepted until a
    write sends that deployment the webhook's current secret (`landed`), or the deployment is removed
    (`forget`)."""

    def __init__(self, path: Path):
        self.path = path
        self.grace_path = path.with_name(path.stem + ".grace.json")

    def _read(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text())

    def _write(self, data: dict[str, str]) -> None:
        write_private_json(self.path, data)

    def _grace(self) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        """(held: webhook -> {deployment: older secret}, sent: deployment -> {webhook: secret})"""
        try:
            data = json.loads(self.grace_path.read_text())
        except (OSError, ValueError):
            return {}, {}
        if not isinstance(data, dict):
            return {}, {}
        held, sent = data.get("held"), data.get("sent")
        return (held if isinstance(held, dict) else {}), (sent if isinstance(sent, dict) else {})

    def _write_grace(self, held: dict, sent: dict) -> None:
        held = {k: v for k, v in held.items() if v}
        sent = {k: v for k, v in sent.items() if v}
        if held or sent or self.grace_path.exists():
            write_private_json(self.grace_path, {"held": held, "sent": sent})

    def get(self, name: str) -> str | None:
        return self._read().get(name)

    def set(self, name: str, value: str) -> None:
        data = self._read()
        data[name] = value
        self._write(data)

    def delete(self, name: str) -> None:
        data = self._read()
        if data.pop(name, None) is not None:
            self._write(data)
        held, sent = self._grace()
        if held.pop(name, None) is not None or any(name in m for m in sent.values()):
            for m in sent.values():
                m.pop(name, None)
            self._write_grace(held, sent)

    def rotate(self, name: str, held_by: Iterable[str]) -> str:
        """A new secret for `name`. Each deployment in `held_by` (those posting to this webhook)
        keeps valid the secret it was sent (the current one when nothing was recorded), or the
        older one it was never sent past."""
        old = self.get(name)
        new = secrets.token_urlsafe(32)
        held_all, sent = self._grace()
        held = dict(held_all.get(name) or {})
        accepted = self.accepted(name)
        for who in held_by:
            secret = (sent.get(who) or {}).get(name)
            if secret not in accepted:  # what it was sent is no longer valid: it holds the current one at most
                secret = old
            if secret:
                held.setdefault(who, secret)
        held_all[name] = held
        self._write_grace(held_all, sent)  # first: a crash before the next write leaves the old secret valid anyway
        self.set(name, new)
        return new

    def accepted(self, name: str) -> list[str]:
        """The current secret, then the older ones a deployment still holds; none without a current one."""
        current = self.get(name)
        if not current:
            return []
        out = [current]
        for secret in (self._grace()[0].get(name) or {}).values():
            if secret and secret not in out:
                out.append(secret)
        return out

    def landed(self, holder: str, sent_now: Iterable[tuple[str, str]]) -> None:
        """A write to `holder` sent these (webhook, secret) pairs, for the whole set of its
        destinations: a webhook it no longer posts to keeps no grace or record for it. A secret equal to the webhook's
        current one ends that webhook's grace for it; an older one the webhook still accepts keeps it
        held for this deployment too; one it does not accept is not recorded (it was never this webhook's). Compared with
        the current secret here, with no await in between: a rotation that raced the write keeps
        the grace it recorded."""
        held, sent = self._grace()
        sent_now = list(sent_now)
        names = {name for name, _ in sent_now}
        for name, by in held.items():  # the write carried every destination: one it left out is gone
            if name not in names:
                by.pop(holder, None)
        mine = {name: s for name, s in (sent.get(holder) or {}).items() if name in names}
        for name, secret in sent_now:
            accepted = self.accepted(name)
            if secret and secret == (accepted[0] if accepted else None):
                (held.get(name) or {}).pop(holder, None)
            elif secret and secret in accepted:  # sent an older secret still in its grace: it holds it too
                held.setdefault(name, {})[holder] = secret
            if secret and secret in accepted:
                mine[name] = secret
            else:
                mine.pop(name, None)
        sent[holder] = mine
        self._write_grace(held, sent)

    def holding(self, holder: str) -> list[str]:
        """The webhooks whose older secret `holder` still holds: their grace is open for it."""
        return sorted(name for name, by in self._grace()[0].items() if isinstance(by, dict) and by.get(holder))

    def forget(self, holder: str) -> None:
        """`holder` was removed: it holds no secret any more."""
        held, sent = self._grace()
        changed = sent.pop(holder, None) is not None
        for m in held.values():
            if m.pop(holder, None) is not None:
                changed = True
        if changed:
            self._write_grace(held, sent)
