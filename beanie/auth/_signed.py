"""
Signed links: reset, e-mail verification, magic link. Nothing is stored. A
link says what it is for, who it is for and when it ends, and carries an HMAC.
The key is made from the secret and the purpose, so a link of one purpose is
no link of another.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from beanie._b64 import b64url_decode, b64url_encode
from beanie.auth._json_text import loads_utf8
from beanie.auth._secrets import Secrets
from beanie.exceptions import TokenError
from beanie.exceptions._auth import _SignedLinkTooLongError

PREFIX = "bnl_"
MAX_LENGTH = 2048


@dataclass(frozen=True, slots=True)
class LinkPayload:
    purpose: str
    subject: str
    expires_at: datetime
    data: dict[str, Any] = field(default_factory=dict)
    bind: str | None = None  # "password" or "last_login"
    stamp: str | None = None  # what `bind` was when the link was made


def _read(text: str) -> bytes:
    return b64url_decode(text, TokenError)


class Signer:
    """
    Signs with the current secret and checks against the current and every
    previous one. Give the `Secrets` of the `Auth`.
    """

    def __init__(self, secrets: Secrets) -> None:
        self.secrets = secrets

    def _signatures(self, purpose: str, body: str) -> list[bytes]:
        return [
            hmac.new(key, body.encode(), hashlib.sha256).digest()
            for key in self.secrets.derive_all(f"link:{purpose}")
        ]

    def _signature(self, purpose: str, body: str) -> bytes:
        return self._signatures(purpose, body)[0]

    def sign(
        self,
        purpose: str,
        subject: str,
        *,
        now: datetime,
        ttl: timedelta,
        data: Mapping[str, Any] | None = None,
        bind: str | None = None,
        stamp: str | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "p": purpose,
            "s": subject,
            "e": int((now + ttl).timestamp()),
        }
        if data:
            payload["d"] = dict(data)
        if bind is not None:
            payload["b"] = bind
            payload["h"] = stamp
        body = b64url_encode(
            json.dumps(payload, separators=(",", ":")).encode()
        )
        token = (
            f"{PREFIX}{body}.{b64url_encode(self._signature(purpose, body))}"
        )
        if len(token) > MAX_LENGTH:
            raise _SignedLinkTooLongError(
                f"the signed link has {len(token)} characters, exceeding "
                f"the maximum of {MAX_LENGTH}",
                hint="Put less data in the signed link.",
            )
        return token

    def peek(
        self, token: str, purpose: str, now: datetime
    ) -> LinkPayload | None:
        """The payload of a valid link of this purpose, or None."""
        if not token.startswith(PREFIX) or len(token) > MAX_LENGTH:
            return None
        body, dot, signature = token[len(PREFIX) :].partition(".")
        if not dot:
            return None
        try:
            given = _read(signature)
            matched = [
                hmac.compare_digest(given, expected)
                for expected in self._signatures(purpose, body)
            ]
            if not any(matched):
                return None
            raw = loads_utf8(_read(body))
        except (TokenError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("p") != purpose:
            return None
        subject = raw.get("s")
        ends = raw.get("e")
        if (
            not isinstance(subject, str)
            or isinstance(ends, bool)
            or not isinstance(ends, int)
        ):
            return None
        if now.timestamp() >= ends:
            return None
        data = raw.get("d")
        return LinkPayload(
            purpose=purpose,
            subject=subject,
            expires_at=datetime.fromtimestamp(ends, tz=UTC),
            data=data if isinstance(data, dict) else {},
            bind=raw.get("b") if isinstance(raw.get("b"), str) else None,
            stamp=raw.get("h") if isinstance(raw.get("h"), str) else None,
        )


def password_stamps(signer: Signer, stored_hash: str) -> tuple[str, ...]:
    """The password-state stamp under the current secret, then under each
    previous one: a link made before a rotation still matches."""
    return tuple(
        hmac.new(
            hmac.digest(key, b"beanie.auth.link-stamp:password", "sha256"),
            stored_hash.encode(),
            hashlib.sha256,
        ).hexdigest()[:16]
        for key in signer.secrets.derive_all("link-stamp")
    )


def password_stamp(signer: Signer, stored_hash: str) -> str:
    """Key the password-state stamp separately from a link signature."""
    return password_stamps(signer, stored_hash)[0]
