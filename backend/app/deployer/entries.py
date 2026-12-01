"""A deploy server's services: the storage, validation rules or API it can reach, by id."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.services.local import parse_server_address
from app.services.names import _slug


class ServiceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    address: str | None = None
    takes_key: bool = False
    absent: bool = False

    _id = field_validator("id")(_slug)

    @model_validator(mode="after")
    def _one_of(self) -> "ServiceEntry":
        if self.absent:
            if self.address is not None or self.takes_key:
                raise ValueError("a service marked absent has no address and takes no key")
        elif self.address is None:
            raise ValueError("a service has an address, or is marked absent")
        else:
            parse_server_address(self.address)  # raises ValueError with the rule's text
        return self
