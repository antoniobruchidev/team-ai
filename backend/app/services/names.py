from __future__ import annotations

import hashlib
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

LOCAL_KEY_PREFIX = "LOCAL_SERVICE_"


def local_key_name(service_id: str) -> str:
    """The secret name a local service's key goes by on a deploy server."""
    name = LOCAL_KEY_PREFIX + service_id.upper().replace("-", "_")
    if len(name) > 64:
        name = LOCAL_KEY_PREFIX + hashlib.sha256(service_id.encode()).hexdigest()[:24].upper()
    return name
