"""What the Operator key proxy asks for a provider's real key. KeySource (app.providers.keys) answers it."""

from typing import Protocol


class CredentialSource(Protocol):
    async def header(self, provider: str) -> tuple[str, str]:
        """The header name and value that authenticate a request to `provider`."""
        ...
