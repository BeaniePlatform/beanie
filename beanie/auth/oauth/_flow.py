"""What goes to the provider and what comes back, the parts every provider shares."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from beanie._b64 import b64url_encode


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """
    The redirect to the provider. `state`, `nonce` and `code_verifier` are
    secrets of this one login: the adapter keeps them in the signed cookie
    until the callback comes.
    """

    url: str
    state: str = field(repr=False)
    nonce: str = field(repr=False)
    code_verifier: str = field(repr=False)


class OAuthProof(BaseModel):
    """What the callback hands to `identify`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(repr=False)
    redirect_uri: str
    nonce: str = Field(repr=False)
    code_verifier: str = Field(repr=False)


def random_secret(size: int = 32) -> str:
    """256 bits by default, URL safe (the verifier of RFC 7636 needs 43 to 128)."""
    return secrets.token_urlsafe(size)


def code_challenge(verifier: str) -> str:
    """The S256 challenge of RFC 7636 section 4.2."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return b64url_encode(digest)
