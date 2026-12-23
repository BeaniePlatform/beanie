"""
The secrets of an `Auth`, in one object.

    Auth(..., secrets=Secrets(current="new-key...", previous=("old-key...",)))

Every key that `Auth` and what hangs on it needs (the signature of links, the
sealing and the recovery keys of the second step, the keys of the panel) is
derived from a secret and a label, so no key serves two purposes. A value that
was signed or sealed with a previous secret is still read; new ones use the
current secret. To rotate: put the old secret in `previous`, deploy, and take
it out once nothing made with it is wanted any more.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from beanie.exceptions import AuthSetupError

MIN_SECRET = 32  # bytes

# text is read as UTF-8; pydantic checks the type and the length in bytes
_Secret = Annotated[bytes, Field(min_length=MIN_SECRET)]


class Secrets(BaseModel):
    """The current secret and the older ones that are still accepted. Text
    and bytes are both taken (text as UTF-8), each of at least 32 bytes;
    `previous` is a list or a tuple of them. Pydantic checks all of this."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", hide_input_in_errors=True
    )

    current: _Secret = Field(repr=False)
    previous: tuple[_Secret, ...] = Field(default=(), repr=False)

    def __init__(
        self, current: str | bytes, previous: Sequence[str | bytes] = ()
    ) -> None:
        super().__init__(current=current, previous=previous)

    @model_validator(mode="after")
    def _distinct(self) -> Secrets:
        if self.current in self.previous:
            raise PydanticCustomError(
                "secret_in_previous",
                "the current secret is also in previous: previous holds the "
                "older ones only",
            )
        if len(set(self.previous)) != len(self.previous):
            raise PydanticCustomError(
                "secret_twice",
                "the same secret is twice in previous: list each once",
            )
        return self

    @staticmethod
    def _key(secret: bytes, label: str) -> bytes:
        return hmac.new(
            secret, b"beanie.auth.secrets:" + label.encode(), hashlib.sha256
        ).digest()

    @staticmethod
    def _checked(label: str) -> str:
        if not isinstance(label, str) or not label:
            raise AuthSetupError(
                "the label of a derived key must be a non-empty text",
                hint="Name the purpose of the key, such as 'mfa.seal'.",
            )
        return label

    def derive(self, label: str) -> bytes:
        """The key of one purpose, from the current secret (32 bytes)."""
        return self._key(self.current, self._checked(label))

    def derive_all(self, label: str) -> tuple[bytes, ...]:
        """The keys of one purpose: the current one first, then one for each
        previous secret. Sign with the first, check against all."""
        self._checked(label)
        return tuple(
            self._key(secret, label)
            for secret in (self.current, *self.previous)
        )
