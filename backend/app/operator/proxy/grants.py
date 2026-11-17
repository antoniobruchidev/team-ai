"""Per-Start grants for the Operator key proxy: what one token may do and what it has spent."""

import secrets
from dataclasses import dataclass


@dataclass
class Grant:
    slug: str
    provider: str
    kind: str  # "anthropic" or "openai_compat"
    upstream: str  # the upstream base URL
    model: str  # the model id as the provider sees it
    input_per_m: float
    output_per_m: float
    cap_usd: float | None
    cache_write_per_m: float | None = None  # carried; the proxy prices cache tokens with them
    cache_read_per_m: float | None = None
    spent: float = 0.0
    blocked: bool = False


class Grants:
    def __init__(self) -> None:
        self._by_token: dict[str, Grant] = {}

    def issue(self, grant: Grant) -> str:
        token = secrets.token_urlsafe(32)
        self._by_token[token] = grant
        return token

    def revoke(self, token: str) -> None:
        self._by_token.pop(token, None)

    def get(self, token: str) -> Grant | None:
        return self._by_token.get(token)
