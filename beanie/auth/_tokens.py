"""
Tokens: everything that can be revoked is a row of `Token`, with only the
hash of the secret stored. A policy says what a login hands out.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo import IndexModel

from beanie import Document
from beanie._time import utcnow
from beanie.auth._models import UserId
from beanie.exceptions import AuthSetupError
from beanie.fields import Sensitive

SESSION = "session"
API = "api"
ACCESS = "access"
REFRESH = "refresh"
KINDS = (SESSION, API, ACCESS, REFRESH)

PREFIXES = {
    SESSION: "bns_",
    API: "bna_",
    ACCESS: "bnt_",
    REFRESH: "bnr_",
}


def new_secret(kind: str, prefixes: Mapping[str, str] = PREFIXES) -> str:
    """A random secret with a prefix, so that a leak is easy to find."""
    return prefixes[kind] + secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class Token(Document):
    """A session, an API token, an access token or a refresh token."""

    kind: str
    secret_hash: Sensitive[str]
    hint: str  # the last characters of the secret, to tell tokens apart
    user_id: UserId
    policy: str
    # the wire form of the `TokenLimit` (`{"scope": ..., "collections":
    # [...]}`); None: nothing narrows the user
    limit: dict[str, Any] | None = None
    family: str | None = None  # access and refresh tokens of one login
    name: str | None = None
    user_agent: str | None = None
    address: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    last_used: datetime | None = None
    expires_at: datetime | None = None  # a TTL index removes the row after it
    absolute_at: datetime | None = None  # a session ends here whatever it does
    used_at: datetime | None = None  # a refresh token that was used
    revoked_at: datetime | None = None
    # the provider and its session ID for back-channel logout
    provider: str | None = None
    provider_sid: str | None = None

    class Settings:
        name = "auth_tokens"
        indexes = [
            IndexModel(
                [("secret_hash", 1)], name="secret_hash_unique", unique=True
            ),
            IndexModel([("user_id", 1)], name="by_user"),
            IndexModel([("family", 1)], name="by_family"),
            IndexModel(
                [("provider", 1), ("provider_sid", 1)], name="by_provider_sid"
            ),
            IndexModel(
                [("expires_at", 1)], name="expire", expireAfterSeconds=0
            ),
        ]


def _check_duration(duration_name: str, duration: timedelta) -> None:
    if not isinstance(duration, timedelta) or duration <= timedelta(0):
        raise AuthSetupError(
            f"{duration_name} must be a positive timedelta",
            hint="For example, use timedelta(minutes=15).",
        )


def _check_session(idle: Any, absolute: Any) -> None:
    _check_duration("Session.idle", idle)
    _check_duration("Session.absolute", absolute)
    if idle > absolute:
        raise AuthSetupError(
            "Session.idle cannot exceed Session.absolute",
            hint="Set idle to a duration at most as long as absolute.",
        )


class Session(BaseModel):
    """A browser session: a cookie, an idle timeout and an absolute limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    idle: timedelta = timedelta(hours=2)
    absolute: timedelta = timedelta(days=30)

    def __init__(self, **data: Any) -> None:
        _check_session(
            data.get("idle", timedelta(hours=2)),
            data.get("absolute", timedelta(days=30)),
        )
        super().__init__(**data)

    @model_validator(mode="after")
    def _check_policy(self) -> Self:
        _check_session(self.idle, self.absolute)
        return self


@dataclass(frozen=True, slots=True)
class Bearer:
    """A token for a script or a service: named, revocable, `ttl` or none."""

    ttl: timedelta | None = None

    def __post_init__(self) -> None:
        if self.ttl is not None:
            _check_duration("Bearer.ttl", self.ttl)


@dataclass(frozen=True, slots=True)
class AccessRefresh:
    """A short access token and a long refresh token that rotates."""

    access_ttl: timedelta = timedelta(minutes=15)
    refresh_ttl: timedelta = timedelta(days=30)
    access_format: Literal["opaque", "jwt"] = "opaque"

    def __post_init__(self) -> None:
        _check_duration("AccessRefresh.access_ttl", self.access_ttl)
        _check_duration("AccessRefresh.refresh_ttl", self.refresh_ttl)
        if self.access_format not in ("opaque", "jwt"):
            raise AuthSetupError(
                "AccessRefresh.access_format is unknown",
                hint="Set access_format to 'opaque' or 'jwt'.",
            )


Policy = Session | Bearer | AccessRefresh


@dataclass(frozen=True, slots=True)
class RefreshRetry:
    """
    The answer of `Auth.refresh` for a valid refresh token when the pair could
    not be returned in time: the storage was slow and the new access JWT had
    run out before it could be handed over. No pair was issued and the same
    refresh token still works, so the caller waits a little and sends it
    again. It holds no data. A refresh token that is invalid, ended or used
    before gives `None` (or `TokenReusedError`), not this.
    """


@dataclass(frozen=True, slots=True)
class LoginRefused:
    """A deliberate credential refusal with no login details."""


class Issued(BaseModel):
    """
    What a login gives to the client. The secrets exist only here. A frozen
    pydantic model: it is built by name, an unknown key is an error.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    # the secrets are left out of repr: it goes to logs and debug output
    token: str = Field(repr=False)
    kind: str
    expires_at: datetime | None
    refresh_token: str | None = Field(default=None, repr=False)
    refresh_expires_at: datetime | None = None
