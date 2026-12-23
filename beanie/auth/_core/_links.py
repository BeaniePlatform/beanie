"""Signed links of `Auth`."""

from __future__ import annotations

from collections.abc import (
    Mapping,
)
from datetime import timedelta
from typing import Any, Literal, cast

from beanie._odm.queries.update import UpdateResponse
from beanie._time import as_utc
from beanie.auth._core._sessions import AuthSessions, UserT
from beanie.auth._models import (
    Identifier,
    User,
)
from beanie.auth._signed import Signer, password_stamps
from beanie.auth._tokens import ACCESS, API, REFRESH, SESSION
from beanie.exceptions import AuthSetupError


class AuthLinks(AuthSessions[UserT]):
    # -- signed links ---------------------------------------------------------------

    @staticmethod
    def _stamps(signer: Signer, user: User, bind: str) -> tuple[str, ...]:
        """The stamps a link bound this way may carry: the one of the current
        secret first, then one for each previous secret."""
        if bind == "password":
            raw_hash = (
                user.password_hash.reveal()
                if user.password_hash is not None
                else ""
            )
            return password_stamps(signer, raw_hash)
        if bind == "last_login":
            moment = as_utc(user.last_login)
            return (str(int(moment.timestamp())) if moment else "never",)
        raise AuthSetupError(
            f"cannot bind a link to {bind!r}",
            hint="Use bind='password', bind='last_login', or bind=None.",
        )

    @classmethod
    def _stamp(cls, signer: Signer, user: User, bind: str) -> str:
        return cls._stamps(signer, user, bind)[0]

    def issue_link(
        self,
        user: UserT,
        purpose: str,
        *,
        ttl: timedelta,
        bind: Literal["password", "last_login"] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> str:
        """
        A signed link for a user, nothing stored. `bind="password"` ends it
        when the password changes, `bind="last_login"` at the next login.
        """
        if self._signer is None:
            raise AuthSetupError(
                "links need a secret: Auth(secrets=Secrets(current=...)) with at least 32 bytes",
                hint="Configure Auth(secrets=Secrets(current=...)) with a secret of at least 32 bytes.",
            )
        return self._signer.sign(
            purpose,
            str(user.id),
            now=self._now(),
            ttl=ttl,
            data=data,
            bind=bind,
            stamp=self._stamp(self._signer, user, bind) if bind else None,
        )

    @property
    def can_sign(self) -> bool:
        """Whether `Auth` has a secret, so signed values can be made."""
        return self._signer is not None

    def issue_state(
        self,
        purpose: str,
        subject: str,
        *,
        ttl: timedelta,
        data: Mapping[str, Any] | None = None,
    ) -> str:
        """
        A signed value that is not about a user (the state of a login with a
        provider, for example), nothing stored. Needs `Auth(secrets=Secrets(current=...))`.
        """
        if self._signer is None:
            raise AuthSetupError(
                "signed values need a secret: Auth(secrets=Secrets(current=...)) with at "
                "least 32 bytes",
                hint="Configure Auth(secrets=Secrets(current=...)) with a secret of at least 32 bytes.",
            )
        return self._signer.sign(
            purpose, subject, now=self._now(), ttl=ttl, data=data
        )

    def read_state(
        self, token: str, purpose: str
    ) -> tuple[str, dict[str, Any]] | None:
        """The subject and the data of a valid signed value, or None."""
        if self._signer is None:
            return None
        payload = self._signer.peek(token, purpose, self._now())
        if payload is None:
            return None
        return payload.subject, payload.data

    async def read_link(
        self, token: str, purpose: str
    ) -> tuple[UserT, dict[str, Any]] | None:
        """The active user and the data of a valid link, or None."""
        return await self._read_link(token, purpose)

    async def _read_link(
        self,
        token: str,
        purpose: str,
        *,
        require_password_binding: bool = False,
    ) -> tuple[UserT, dict[str, Any]] | None:
        if self._signer is None:
            return None
        payload = self._signer.peek(token, purpose, self._now())
        if payload is None:
            return None
        if require_password_binding and payload.bind != "password":
            return None
        user_id = self._parse_user_id(payload.subject)
        if user_id is None:
            return None
        found = await self._user(user_id)
        if found is None or not found.is_active:
            return None
        if payload.bind and payload.stamp not in self._stamps(
            self._signer, found, payload.bind
        ):
            return None
        return found, payload.data

    async def user_for_link(self, token: str, purpose: str) -> UserT | None:
        found = await self.read_link(token, purpose)
        return found[0] if found else None

    async def request_reset(self, identifier: str) -> None:
        """
        Start a password reset. If the identifier belongs to an active user,
        `on_reset_requested(user, link)` is called, and you send the link.
        Always returns None, so nobody learns which names exist.
        """
        found = await self._find_by_any(identifier)
        if found is None or not found.is_active:
            return
        link = self.issue_link(
            found, "reset", ttl=self.reset_ttl, bind="password"
        )
        await self._call(self._on_reset_requested, found, link)

    async def reset_password(
        self, token: str, password: str, *, revoke_tokens: bool = True
    ) -> UserT | None:
        """
        Set a new password with a password-bound reset link, which then stops
        working. None if the link is invalid or lacks a password binding. A
        weak password raises `WeakPasswordError` and leaves the link as it was.

        Sessions, access tokens, refresh tokens and JWT access tokens of the
        person end, and with `revoke_tokens=True` (the default) so do their API
        tokens. `revoke_tokens=False` leaves the API tokens.
        The links to providers (social accounts) are not touched.
        """
        found = await self._read_link(
            token, "reset", require_password_binding=True
        )
        if found is None:
            return None
        kinds = (
            (SESSION, ACCESS, REFRESH, API)
            if revoke_tokens
            else (SESSION, ACCESS, REFRESH)
        )
        user = found[0]
        replacing = (
            user.password_hash.reveal()
            if user.password_hash is not None
            else None
        )
        stored, _ = await self._store_password(
            user, password, kinds, replacing=replacing
        )
        return user if stored else None

    def issue_verify_link(
        self,
        user: UserT,
        kind: str,
        value: str,
        *,
        ttl: timedelta | None = None,
    ) -> str:
        return self.issue_link(
            user,
            "verify",
            ttl=ttl or self.verify_ttl,
            data={"kind": kind, "value": value},
        )

    async def request_verification(self, user: UserT, kind: str) -> None:
        """
        Start the verification of one identifier of a user:
        `on_verify_requested(user, identifier, link)` is called.
        """
        if kind not in self._kinds:
            raise AuthSetupError(
                f"this Auth does not know the kind {kind!r}",
                hint="Pass an identifier kind listed in Auth(..., identifiers=[...]).",
            )
        with self._in_database():
            row = await self.identifier_model.find_one(
                {"user_id": user.id, "kind": kind}
            )
        if row is None:
            return
        link = self.issue_verify_link(user, kind, row.value)
        await self._call(self._on_verify_requested, user, row, link)

    async def verify_identifier(self, token: str) -> Identifier | None:
        """Mark the identifier of a verify link as verified, and return it."""
        found = await self.read_link(token, "verify")
        if found is None:
            return None
        user, data = found
        with self._in_database():
            updated = await self.identifier_model.find_one(
                {
                    "user_id": user.id,
                    "kind": data.get("kind"),
                    "value": data.get("value"),
                    "verified_at": None,
                }
            ).update(
                {"$set": {"verified_at": self._now()}},
                response_type=UpdateResponse.NEW_DOCUMENT,
            )
        return cast("Identifier | None", updated)
