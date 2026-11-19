from __future__ import annotations

import re

from app.store.secrets import SECRET_NAME

SERVICE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _secret_name(v: str | None) -> str | None:
    if v is not None and not SECRET_NAME.match(v):
        raise ValueError("key must be a secret name: capital letters, digits and underscores")
    return v


def _slug(v: str) -> str:
    if not SERVICE_ID.match(v):
        raise ValueError("id must be a slug: lower-case letters, digits and hyphens")
    return v
