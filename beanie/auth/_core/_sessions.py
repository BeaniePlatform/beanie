"""Tokens, requests and JWT of `Auth`."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, cast

from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from beanie._modes import Mode
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._rights_patterns import Matcher
from beanie._time import as_utc
from beanie.auth._backends import (
    NOBODY,
    RequestInfo,
)
from beanie.auth._core import _services
from beanie.auth._core._roles import AuthRoles, UserT
from beanie.auth._jwt import (
    JWTConfig,
    decode,
    encode,
    looks_like_jwt,
)
from beanie.auth._models import (
    RevokedJWT,
    User,
    _ProviderFamily,
    bson_user_id,
)
from beanie.auth._result import AuthResult, Identified, IdentifyReason
from beanie.auth._token_limit import TokenLimit
from beanie.auth._tokens import (
    ACCESS,
    API,
    REFRESH,
    SESSION,
    AccessRefresh,
    Bearer,
    Issued,
    LoginRefused,
    Policy,
    RefreshRetry,
    Session,
    Token,
    hash_secret,
    new_secret,
)
from beanie.exceptions import (
    AuthError,
    AuthRefusedError,
    AuthSetupError,
    DocumentNotFoundError,
    MFANotConfiguredError,
    SecondFactorRequiredError,
    TokenError,
    TokenExpiredError,
    TokenReusedError,
)
from beanie.fields import Sensitive

log = logging.getLogger("beanie.auth")


def family_key(family: str) -> str:
    """The `jti` of the deny list row that ends a whole family of JWTs."""
    return f"family:{family}"


@dataclass(frozen=True)
class _KeptLogin:
    """The part of the logins of a person that `set_password(keep=...)` leaves
    alone: the Mongo condition that excludes it, and the claims of a kept JWT."""

    excluded: dict[str, Any]
    claims: dict[str, Any] | None


class _Unchecked:
    """The password write has no condition on the old hash."""


_UNCHECKED = _Unchecked()


@dataclass(frozen=True, slots=True)
class _PreparedJWT:
    token: str = field(repr=False)
    now: datetime


class _LoginSecondFactorRequiredError(SecondFactorRequiredError):
    """The login gate issued a challenge before issuing credentials.
    `_from_on_login` is set when the error went out of the application hook
    (a nested login there): the challenge then belongs to the hook, and a
    web route lets it pass as it is, the same object."""

    _from_on_login: bool = False


class AuthSessions(AuthRoles[UserT]):
    # -- tokens ---------------------------------------------------------------------

    def _policy(self, name: str) -> Policy:
        found = self.policies.get(name)
        if found is None:
            known = ", ".join(self.policies)
            raise AuthSetupError(
                f"this Auth has no policy {name!r}, it has: {known}",
                hint="Pass a policy name configured in TokenSettings(policies={...}).",
            )
        return found

    async def _store(
        self,
        kind: str,
        user: User,
        policy: str,
        *,
        limit: TokenLimit | None,
        family: str | None,
        name: str | None,
        user_agent: str | None,
        address: str | None,
        expires_at: datetime | None,
        absolute_at: datetime | None = None,
        provider: str | None = None,
        provider_sid: str | None = None,
    ) -> str:
        secret = new_secret(kind, self.prefixes)
        user_id = user.id
        if user_id is None:
            raise AuthError(
                "the user is not saved",
                hint="Insert the user document before issuing a session or token.",
            )
        await self.token_model(
            kind=kind,
            secret_hash=Sensitive(hash_secret(secret)),
            hint=secret[-4:],
            user_id=user_id,
            policy=policy,
            limit=limit.wire() if limit is not None else None,
            family=family,
            name=name,
            user_agent=user_agent,
            address=address,
            created_at=self._now(),
            expires_at=expires_at,
            absolute_at=absolute_at,
            provider=provider,
            provider_sid=provider_sid,
        ).insert()
        return secret

    async def _second_factor_required(self, user: UserT) -> bool:
        """
        Whether this person needs a second factor on this `Auth`: asks the
        installed `MFA` gate when present, or the `MFARealm` store when this
        `Auth` has no verifier installed.
        """
        gate = self._second_factor
        if gate is not None:
            return bool(await gate.required(user))
        realm = self.mfa_realm
        if realm.is_disabled:
            return False
        return bool(
            await realm.enrolled(user, database=self._pinned_database())
        )

    async def _ask_second_factor(
        self, user: UserT, policy: str, proof: str | None
    ) -> None:
        """
        The one place where a login is refused for a person with a confirmed
        second factor who has not proved it. Every way in ends in
        `login`, so none is a way around.
        """
        if not await self._second_factor_required(user):
            return
        gate = self._second_factor
        if gate is None:
            # this process cannot check a code, so the password alone
            # must not be enough
            raise MFANotConfiguredError(
                "this account has an MFA factor, but this Auth has no "
                "MFA configured",
                hint=(
                    "Add MFA(auth, ...) to this Auth, or let only the "
                    "processes that can check the code log people in."
                ),
            )
        if await gate.accepts(user, proof, policy):
            return
        raise _LoginSecondFactorRequiredError(
            await gate.challenge(user, policy=policy)
        )

    def _limit_of(self, wire: dict[str, Any] | None) -> TokenLimit | None:
        """The limit a stored wire form says (None: nothing narrows)."""
        if wire is None:
            return None
        return TokenLimit.from_wire(wire, right_types=self.registry.types)

    def _limit_of_claims(self, claims: dict[str, Any]) -> TokenLimit | None:
        scope = claims.get("scope")
        if not isinstance(scope, str):
            return None
        wire: dict[str, Any] = {"scope": scope}
        if "collections" in claims:
            wire["collections"] = claims["collections"]
        return self._limit_of(wire)

    async def create_token(
        self,
        user: UserT,
        *,
        mode: Mode,
        rights: Iterable[StrEnum],
        collections: Sequence[Matcher] | None = None,
        name: str | None = None,
        policy: str = "api",
        expires_at: datetime | None = None,
    ) -> str:
        """
        The secret of a new token that only narrows its person: a ceiling of
        the mode, the rights it names and, optionally, the collections it may
        reach. A person gives only what they hold, so a right the person does
        not hold is refused here; a right lost later is narrowed away when
        the rights are read.
        """
        limit = TokenLimit(
            mode=mode,
            rights=frozenset(rights),
            collections=None if collections is None else tuple(collections),
        )
        for right in limit.rights:
            self.registry.check(right)
        lacking = sorted(
            r.value for r in limit.rights if not self.can(user, r)
        )
        if lacking:
            raise AuthSetupError(
                f"the token names rights the person does not hold: "
                f"{', '.join(lacking)}",
                hint="A person gives only what they hold: name rights of "
                "their roles, or give them the role first.",
            )
        issued = await self.login(
            user,
            policy=policy,
            limit=limit,
            name=name,
            expires_at=expires_at,
        )
        if isinstance(issued, LoginRefused):
            raise AuthRefusedError(
                "login was refused",
                hint="Check whether this user may sign in.",
            )
        return issued.token

    async def login(
        self,
        user: UserT,
        *,
        policy: str = "web",
        limit: TokenLimit | None = None,
        name: str | None = None,
        user_agent: str | None = None,
        address: str | None = None,
        expires_at: datetime | None = None,
        second_factor: str | None = None,
        provider: str | None = None,
        provider_sid: str | None = None,
    ) -> Issued | LoginRefused:
        """
        Hand out what the policy says: a session, a bearer token, or an
        access and refresh pair. `limit` narrows what the token may do.
        A future timezone-aware `expires_at` can end a bearer token sooner.
        Return `LoginRefused` for an inactive user. The MFA challenge
        and exceptions raised by application hooks still propagate.
        `provider` and `provider_sid` identify the provider and its session
        for back-channel logout.
        """
        if not user.is_active:
            return LoginRefused()
        expected_hash = (
            user.password_hash.reveal()
            if user.password_hash is not None
            else None
        )
        expected_valid_after = as_utc(user.tokens_valid_after)
        chosen = None
        if expires_at is not None:
            chosen = self._policy(policy)
            if not isinstance(chosen, Bearer):
                raise AuthSetupError(
                    "expires_at requires a Bearer policy",
                    hint="Choose a Bearer policy or omit expires_at.",
                )
            if (
                not isinstance(expires_at, datetime)
                or expires_at.utcoffset() is None
                or expires_at <= self._now()
            ):
                raise AuthSetupError(
                    "expires_at must be a future timezone-aware datetime",
                    hint="For example, use datetime.now(UTC) + timedelta(hours=1).",
                )
        await self._ask_second_factor(user, policy, second_factor)
        if chosen is None:
            chosen = self._policy(policy)
        now = self._now()
        common: dict[str, Any] = {
            "limit": limit,
            "name": name,
            "user_agent": user_agent,
            "address": address,
            "provider": provider,
            "provider_sid": provider_sid,
        }
        with self._in_database():
            if isinstance(chosen, Session):
                absolute = now + chosen.absolute
                expires = min(now + chosen.idle, absolute)
                secret = await self._store(
                    SESSION,
                    user,
                    policy,
                    family=None,
                    expires_at=expires,
                    absolute_at=absolute,
                    **common,
                )
                issued = Issued(token=secret, kind=SESSION, expires_at=expires)
            elif isinstance(chosen, Bearer):
                ends = now + chosen.ttl if chosen.ttl is not None else None
                if expires_at is not None:
                    ends = (
                        expires_at if ends is None else min(ends, expires_at)
                    )
                secret = await self._store(
                    API, user, policy, family=None, expires_at=ends, **common
                )
                issued = Issued(token=secret, kind=API, expires_at=ends)
            else:
                family = secrets.token_hex(8)
                prepared_jwt = self._prepare_jwt_access(
                    user, policy, chosen, family=family, limit=limit
                )
                issued = await self._issue_pair(
                    user,
                    policy,
                    chosen,
                    family=family,
                    prepared_jwt=prepared_jwt,
                    now=prepared_jwt.now if prepared_jwt else self._now(),
                    **common,
                )
            current = await self.user_model.get_pymongo_collection(
                self._pinned_database()
            ).find_one(
                {"_id": bson_user_id(user.id)},
                {"password_hash": 1, "tokens_valid_after": 1, "is_active": 1},
            )
            if (
                current is None
                or not current.get("is_active", True)
                or current.get("password_hash") != expected_hash
                or as_utc(current.get("tokens_valid_after"))
                != expected_valid_after
            ):
                await self._end_unseen(issued)
                return LoginRefused()
        try:
            with self._in_database():
                await user.set({self.user_model.last_login: now})
            try:
                await self._call(self._on_login, user)
            except _LoginSecondFactorRequiredError as error:
                # A nested login's challenge belongs to the application hook
                # here.
                error._from_on_login = True
                raise
        except Exception:
            # no one got the secrets: do not leave them live
            await self._end_unseen(issued)
            raise
        return issued

    async def _end_unseen(self, issued: Issued) -> None:
        """End a login nobody received. A failure here is logged: the first
        error is the one the caller needs."""
        try:
            await self.logout(issued.refresh_token or issued.token)
        except Exception:
            log.exception("could not end a login that was not handed out")

    def _prepare_jwt_access(
        self,
        user: User,
        policy: str,
        chosen: AccessRefresh,
        *,
        family: str,
        limit: TokenLimit | None,
    ) -> _PreparedJWT | None:
        if chosen.access_format != "jwt":
            return None
        if self.jwt is None:
            raise AuthSetupError(
                "the access format 'jwt' needs the jwt setting of Auth: "
                "Auth(tokens=TokenSettings(jwt=JWTConfig(secret=..., issuer=..., audience=...)))",
                hint="Configure Auth(tokens=TokenSettings(jwt=JWTConfig(secret=..., issuer=..., audience=...))).",
            )
        now = self._now()
        access_ends = now + chosen.access_ttl
        token = self._jwt_for(
            self.jwt, user, policy, limit, now, access_ends, family
        )
        return _PreparedJWT(token=token, now=now)

    async def _issue_pair(
        self,
        user: User,
        policy: str,
        chosen: AccessRefresh,
        *,
        family: str,
        prepared_jwt: _PreparedJWT | None,
        now: datetime,
        limit: TokenLimit | None,
        name: str | None,
        user_agent: str | None,
        address: str | None,
        provider: str | None = None,
        provider_sid: str | None = None,
    ) -> Issued:
        access_starts = prepared_jwt.now if prepared_jwt is not None else now
        access_ends = access_starts + chosen.access_ttl
        refresh_ends = now + chosen.refresh_ttl
        if (
            provider is not None
            and chosen.access_format == "jwt"
            and self.jwt_revoked_model is not None
            and self.jwt is not None
        ):
            # the deny list is on: remember the family before its first JWT
            # exists, so that a provider logout can always end it
            await self._note_provider_family(
                user,
                family,
                provider,
                provider_sid,
                access_ends + self.jwt.leeway,
            )
        common: dict[str, Any] = {
            "limit": limit,
            "family": family,
            "name": name,
            "user_agent": user_agent,
            "address": address,
            "provider": provider,
            "provider_sid": provider_sid,
        }
        if prepared_jwt is not None:
            access = prepared_jwt.token
        else:
            access = await self._store(
                ACCESS, user, policy, expires_at=access_ends, **common
            )
        refresh = await self._store(
            REFRESH, user, policy, expires_at=refresh_ends, **common
        )
        return Issued(
            token=access,
            kind=ACCESS,
            expires_at=access_ends,
            refresh_token=refresh,
            refresh_expires_at=refresh_ends,
        )

    @wrap_driver_errors
    async def _note_provider_family(
        self,
        user: User,
        family: str,
        provider: str,
        provider_sid: str | None,
        until: datetime,
    ) -> None:
        """Remember the family of a provider sign-in until `until`, when its
        last JWT is refused anyway. A refresh moves the end later,
        never back."""
        await _ProviderFamily.get_pymongo_collection(
            self._pinned_database()
        ).update_one(
            {"family": family},
            {
                "$max": {"expires_at": until},
                "$setOnInsert": {
                    "provider": provider,
                    "provider_sid": provider_sid,
                    "user_id": bson_user_id(user.id),
                },
            },
            upsert=True,
        )

    async def _end_provider_logins(self, query: dict[str, Any]) -> int:
        """End the logins that match `query`: the stored tokens, and with the
        deny list the JWTs of their families. The deny rows
        are written BEFORE the tokens are revoked, so a refresh that has not
        yet handed out its pair sees them, and AGAIN after, so a family whose
        end moved meanwhile (a refresh that was already past that check) is
        covered to its new end. Returns the number of token rows revoked."""
        await self._deny_families(query)
        ended = await self._revoke_where(query)
        await self._deny_families(query)
        return ended

    def _family_deny_end(self, policy: str | None = None) -> datetime:
        """When a family deny row may expire: after any JWT of that policy
        (or of any configured AccessRefresh policy) plus leeway has ended."""
        chosen = self.policies.get(policy) if policy is not None else None
        if isinstance(chosen, AccessRefresh):
            ttl = chosen.access_ttl
        else:
            ttls = [
                p.access_ttl
                for p in self.policies.values()
                if isinstance(p, AccessRefresh)
            ]
            ttl = max(ttls, default=timedelta(0))
        leeway = self.jwt.leeway if self.jwt is not None else timedelta(0)
        return self._now() + ttl + leeway

    @wrap_driver_errors
    async def _deny_family(self, family: str, expires_at: datetime) -> bool:
        """Write one deny-list row for `family`, lasting at least until
        `expires_at`. Returns True when the row is newly inserted."""
        model = self.jwt_revoked_model
        if model is None:
            return False
        collection = model.get_pymongo_collection(self._pinned_database())
        result = await collection.update_one(
            {"jti": family_key(family)},
            {
                "$max": {"expires_at": as_utc(expires_at)},
                "$setOnInsert": {"revoked_at": self._now()},
            },
            upsert=True,
        )
        return result.upserted_id is not None

    @wrap_driver_errors
    async def _deny_families(self, query: dict[str, Any]) -> None:
        """One deny list row per family of the provider sign-ins that match
        `query`, lasting to the end of the family as it is NOW (never shorter
        than an earlier row: a row is only ever moved later)."""
        if self.jwt_revoked_model is None:
            return
        with self._in_database():
            found = await _ProviderFamily.find(
                {**query, "expires_at": {"$gt": self._now()}}
            ).to_list()
        for row in found:
            await self._deny_family(row.family, row.expires_at)

    async def _family_ended(self, family: str) -> bool:
        """Whether a provider logout has put this family on the deny list."""
        model = self.jwt_revoked_model
        if model is None:
            return False
        with self._in_database():
            row = await model.find_one({"jti": family_key(family)})
        return row is not None

    async def lookup(
        self, secret: str, *, kinds: Iterable[str] | None = None
    ) -> Token | None:
        """
        The row of a valid secret: known, not revoked, not expired. Not the
        user: a caller that needs the user checks it is active.
        """
        row, _ = await self._lookup_why(secret, kinds)
        return row

    async def _lookup_why(
        self, secret: str, kinds: Iterable[str] | None
    ) -> tuple[Token | None, IdentifyReason | None]:
        """`lookup`, and when there is no row, why: EXPIRED for a known row
        whose time is over, INVALID for everything else."""
        if not secret or not secret.startswith(tuple(self.prefixes.values())):
            return None, IdentifyReason.INVALID
        with self._in_database():
            row = await self.token_model.find_one(
                {"secret_hash": hash_secret(secret)}
            )
        if row is None or row.revoked_at is not None:
            return None, IdentifyReason.INVALID
        if kinds is not None and row.kind not in set(kinds):
            return None, IdentifyReason.INVALID
        now = self._now()
        expires = as_utc(row.expires_at)
        absolute = as_utc(row.absolute_at)
        if expires is not None and expires <= now:
            return None, IdentifyReason.EXPIRED
        if absolute is not None and absolute <= now:
            return None, IdentifyReason.EXPIRED
        return row, None

    @wrap_driver_errors
    async def _revoke_where(self, query: dict[str, Any]) -> int:
        collection = self.token_model.get_pymongo_collection(
            self._pinned_database()
        )
        encoded = (
            {**query, "user_id": bson_user_id(query["user_id"])}
            if "user_id" in query
            else query
        )
        result = await collection.update_many(
            {**encoded, "revoked_at": None},
            {"$set": {"revoked_at": self._now()}},
        )
        return int(result.modified_count)

    async def logout(self, secret: str) -> bool:
        """
        End a token. An access or a refresh token ends its whole login (the
        family: the access token and the refresh token that go together), so
        a refresh token cannot bring the login back. A session or an API
        token ends alone. A JWT access token ends the refresh token of its
        login; the JWT itself works until it expires, unless the deny list
        is on (`Auth(tokens=TokenSettings(jwt_revoked_model=...))`), which stops it at once. False
        if the token is unknown or ended. For a JWT, True only when this call
        ended a stored login or newly put the JWT on the deny list; a repeat
        call changes nothing and gives False.
        """
        if self.jwt is not None and looks_like_jwt(secret):
            return await self._logout_jwt(secret)
        row = await self.lookup(secret)
        if row is None:
            return False
        if row.family is not None:
            await self._deny_family(
                row.family, self._family_deny_end(row.policy)
            )
            return await self._revoke_where({"family": row.family}) >= 1
        return await self._revoke_where({"_id": row.id}) == 1

    async def _logout_jwt(self, token: str) -> bool:
        if self.jwt is None:
            return False
        try:
            claims = decode(self.jwt, token, self._now())
        except TokenError:
            return False
        changed = False
        family = claims.get("sid")
        if isinstance(family, str):
            policy = claims.get("client_id")
            if self.jwt_revoked_model is not None:
                changed = (
                    await self._deny_family(
                        family,
                        self._family_deny_end(
                            policy if isinstance(policy, str) else None
                        ),
                    )
                    or changed
                )
            changed = (
                await self._revoke_where({"family": family}) >= 1 or changed
            )
        elif self.jwt_revoked_model is not None:
            changed = (
                await self._deny(
                    self.jwt, self.jwt_revoked_model, claims, only_new=True
                )
                or changed
            )
        return changed

    async def revoke_all(
        self, user: UserT, *, kinds: Iterable[str] | None = None
    ) -> int:
        """End every token of a user, or only of some kinds."""
        kind_list = list(kinds) if kinds is not None else None
        ending_access = kind_list is None or ACCESS in kind_list
        if ending_access:
            if self.jwt_revoked_model is not None:
                with self._in_database():
                    active = await self.token_model.find(
                        {
                            "user_id": user.id,
                            "family": {"$ne": None},
                            "revoked_at": None,
                        }
                    ).to_list()
                seen: set[str] = set()
                for row in active:
                    if row.family is not None and row.family not in seen:
                        seen.add(row.family)
                        await self._deny_family(
                            row.family, self._family_deny_end(row.policy)
                        )
            with self._in_database():
                await self._invalidate_jwts(user)
        query: dict[str, Any] = {"user_id": user.id}
        if kind_list is not None:
            query["kind"] = {"$in": kind_list}
        return await self._revoke_where(query)

    async def tokens(
        self, user: UserT, *, kinds: Iterable[str] | None = None
    ) -> list[Token]:
        """The active tokens of a user, for a list of devices or keys."""
        query: dict[str, Any] = {
            "user_id": user.id,
            "revoked_at": None,
            # a refresh token that was used is spent, not active
            "used_at": None,
            "$or": [
                {"expires_at": None},
                {"expires_at": {"$gt": self._now()}},
            ],
        }
        if kinds is not None:
            query["kind"] = {"$in": list(kinds)}
        with self._in_database():
            return list(await self.token_model.find(query).to_list())

    @wrap_driver_errors
    async def refresh(
        self,
        refresh_token: str,
        *,
        user_agent: str | None = None,
        address: str | None = None,
    ) -> Issued | RefreshRetry | None:
        """
        A new access and refresh pair for a refresh token, which is used up.
        None if the token is unknown, ended or the user is not active.
        Raises `TokenReusedError` if the token was used before: the whole login
        is revoked then.

        `RefreshRetry` when the storage was so slow that the new JWT access
        token ran out before the pair could be returned.
        No pair is issued and the refresh token you sent works again: wait a
        little and send it again. If the write that gives the token back also
        fails (the process stops, the network is gone), the token stays used
        up, the next try ends the login as a reuse, and the person signs in
        again.
        """
        row = await self.lookup(refresh_token, kinds=(REFRESH,))
        if row is None or row.family is None:
            return None
        chosen = self.policies.get(row.policy)
        owner = await self._user(row.user_id)
        if not isinstance(chosen, AccessRefresh) or owner is None:
            return None
        if not owner.is_active:
            return None
        if row.used_at is not None:
            await self._deny_family(
                row.family, self._family_deny_end(row.policy)
            )
            await self._revoke_where({"family": row.family})
            raise TokenReusedError(
                "a used refresh token came again",
                hint="The token family was revoked; ask the user to log in again.",
            )
        # Sign and check the replacement before using up the old token.
        prepared_jwt = self._prepare_jwt_access(
            owner,
            row.policy,
            chosen,
            family=row.family,
            limit=self._limit_of(row.limit),
        )
        collection = self.token_model.get_pymongo_collection(
            self._pinned_database()
        )
        marked_at = self._now()
        marked = await collection.update_one(
            {"_id": row.id, "used_at": None, "revoked_at": None},
            {"$set": {"used_at": marked_at}},
        )
        if marked.modified_count != 1:
            with self._in_database():
                current = await self.token_model.find_one({"_id": row.id})
            if current is not None and current.used_at is None:
                if current.revoked_at is None:
                    # a request that holds the same token gave it back
                    # after we lost the mark: it works, try again
                    return RefreshRetry()
                return None  # ended on its own after the read
            if current is None:
                return None
            await self._deny_family(
                row.family, self._family_deny_end(row.policy)
            )
            await self._revoke_where({"family": row.family})
            raise TokenReusedError(
                "a used refresh token came again",
                hint="The token family was revoked; ask the user to log in again.",
            )
        await self._revoke_where({"family": row.family, "kind": ACCESS})
        if self._ran_out(prepared_jwt, chosen):
            return await self._give_back(row, marked_at)
        with self._in_database():
            issued = await self._issue_pair(
                owner,
                row.policy,
                chosen,
                family=row.family,
                prepared_jwt=prepared_jwt,
                now=self._now(),
                limit=self._limit_of(row.limit),
                name=row.name,
                user_agent=user_agent or row.user_agent,
                address=address or row.address,
                provider=row.provider,
                provider_sid=row.provider_sid,
            )
            consumed = await self.token_model.find_one(
                {"_id": row.id, "revoked_at": None}
            )
        if consumed is None or await self._family_ended(row.family):
            # a revocation or provider logout overtook this refresh: end the
            # family (including any newly inserted pair and JWT deny row) and
            # hand nothing out
            await self._deny_family(
                row.family, self._family_deny_end(row.policy)
            )
            await self._revoke_where({"family": row.family})
            return None
        if self._ran_out(prepared_jwt, chosen):
            if issued.refresh_token is not None:
                spent = await self.lookup(issued.refresh_token)
                if spent is not None:
                    await self._revoke_where({"_id": spent.id})
            return await self._give_back(row, marked_at)
        return issued

    def _ran_out(
        self, prepared_jwt: _PreparedJWT | None, chosen: AccessRefresh
    ) -> bool:
        """True when the JWT signed for this rotation is no longer valid."""
        if prepared_jwt is None:
            return False
        return prepared_jwt.now + chosen.access_ttl <= self._now()

    async def _give_back(
        self, row: Token, marked_at: datetime
    ) -> RefreshRetry | None:
        """
        Take the "used" mark off the incoming refresh token, only if it is
        still the mark of this rotation and the login was not ended on its
        own meanwhile. RefreshRetry when given back, None when the login is
        over (a retry could not work).
        """
        collection = self.token_model.get_pymongo_collection(
            self._pinned_database()
        )
        restored = await collection.update_one(
            {"_id": row.id, "used_at": marked_at, "revoked_at": None},
            {"$set": {"used_at": None}},
        )
        return RefreshRetry() if restored.modified_count == 1 else None

    async def set_password(
        self,
        user: UserT,
        password: str,
        *,
        revoke: Iterable[str] = (SESSION, ACCESS, REFRESH),
        keep: str | None = None,
    ) -> Issued | None:
        """
        Change the password. Sessions and the stored access and refresh
        tokens end at once. API tokens stay, they are managed by name.

        A JWT access token is not stored, so it ends by the boundary
        `tokens_valid_after` of the user: this call moves it to now (whole
        seconds), and a JWT issued in an earlier second is not accepted any
        more. `iat` has the resolution of one second, so a JWT issued in the
        same second as the change still works. The deny list of JWTs is not
        used for this; `revoke_jwt` ends one token you hold.

        `keep` is the login of the person who changes their own password: the
        secret of their session, access, refresh or API token, or their JWT.
        That login stays, with its refresh token, and every other login of
        the person ends (the default of allauth and Django). A kept JWT ends
        with the others (the boundary moves), so the call returns a new JWT
        of the same login, with the same limit, policy and end time; for a
        stored secret nothing changes for the caller and it returns None.
        A `keep` that is not a valid login of this person raises
        `TokenError` and changes nothing. Without `keep` the caller ends too.
        """
        _, renewed = await self._store_password(
            user, password, revoke, keep=keep
        )
        return renewed

    async def _store_password(
        self,
        user: UserT,
        password: str,
        revoke: Iterable[str],
        *,
        keep: str | None = None,
        replacing: str | None | _Unchecked = _UNCHECKED,
    ) -> tuple[bool, Issued | None]:
        """
        Write a new password hash and end the logins, except the `keep` one.
        Returns whether the password was written and the renewed JWT of a
        kept JWT login. With `replacing`, the write happens only if the
        stored hash is still that one (None: no hash); (False, None) when
        another request changed the password first, and then nothing is
        written and no login is ended (a reset link works once,
        also for requests that run at the same time).
        """
        self.hasher.check_policy(password)
        if not isinstance(replacing, _Unchecked):
            # a collection that cannot say who won is refused before the
            # time and the memory of a hash are spent
            user._refuse_unacknowledged()
        kept = await self._kept_login(user, keep) if keep is not None else None
        fresh = await asyncio.to_thread(self.hasher.hash, password)
        # the new hash and the boundary of the JWTs are one write: a write that
        # fails leaves both as they were, never a new password with the old
        # tokens still valid
        key = str(self.user_model.password_hash)
        written: dict[Any, Any] = {
            key: Sensitive(fresh),
            str(self.user_model.tokens_valid_after): self._jwt_boundary(user),
        }
        with self._in_database():
            if isinstance(replacing, _Unchecked):
                await user.set(written)
            else:
                try:
                    applied = await user._update_if(
                        {key: replacing}, {"$set": written}
                    )
                except DocumentNotFoundError:
                    # the user was deleted since the link was read: like a link
                    # that is no good, nothing is written
                    return False, None
                if not applied:
                    return False, None
        query: dict[str, Any] = {
            "user_id": user.id,
            "kind": {"$in": list(revoke)},
        }
        if kept is not None:
            query.update(kept.excluded)
        await self._revoke_where(query)
        if kept is None or kept.claims is None or self.jwt is None:
            return True, None
        return True, self._renewed_jwt(self.jwt, user, kept.claims)

    async def _kept_login(self, user: UserT, secret: str) -> _KeptLogin:
        """What `set_password(keep=secret)` keeps, checked before anything
        changes: a login of this person, still valid."""
        if self.jwt is not None and looks_like_jwt(secret):
            found = await self.principal_for_jwt(secret)
            if (
                found is not None
                and found.user.id == user.id
                and isinstance(found.token, dict)
            ):
                claims = found.token
                family = claims.get("sid")
                if isinstance(family, str) and not await self._login_lives(
                    user, family
                ):
                    # the login was ended: its JWT works until it expires
                    # (no deny list), but it is not a login to keep
                    raise self._not_kept()
                excluded = (
                    {"family": {"$ne": family}}
                    if isinstance(family, str)
                    else {}
                )
                return _KeptLogin(excluded, claims)
        else:
            row = await self.lookup(secret)
            if (
                row is not None
                and row.user_id == user.id
                and row.used_at is None
                and user.is_active
            ):
                alone: dict[str, Any] = (
                    {"family": {"$ne": row.family}}
                    if row.family is not None
                    else {"_id": {"$ne": row.id}}
                )
                return _KeptLogin(alone, None)
        raise self._not_kept()

    @staticmethod
    def _not_kept() -> TokenError:
        return TokenError(
            "keep is not a valid login of this person",
            hint=(
                "Pass the secret of a session or token of this person that "
                "has not ended or been used, or their JWT, taken from the "
                "request."
            ),
        )

    async def _login_lives(self, user: UserT, family: str) -> bool:
        """Whether a login (a family of rows) of the person has a row that
        is not revoked."""
        with self._in_database():
            row = await self.token_model.find_one(
                {"user_id": user.id, "family": family, "revoked_at": None}
            )
        return row is not None

    def _renewed_jwt(
        self, config: JWTConfig, user: UserT, claims: dict[str, Any]
    ) -> Issued:
        """A JWT of the login of `claims` issued now, with the same limit,
        policy and end time."""
        ends = datetime.fromtimestamp(int(claims["exp"]), UTC)
        limit = self._limit_of_claims(claims)
        now = self._now()
        boundary = as_utc(user.tokens_valid_after)
        if boundary is not None:
            # a clock that went back must not date the token before the
            # boundary that this call has just set
            now = max(now, boundary)
        token = self._jwt_for(
            config,
            user,
            str(claims["client_id"]),
            limit,
            now,
            ends,
            claims.get("sid"),
        )
        return Issued(token=token, kind=ACCESS, expires_at=ends)

    def _jwt_boundary(self, user: UserT) -> datetime:
        """The new `tokens_valid_after` of the user: now, in whole seconds, so
        a JWT access token issued in an earlier second stops working. `iat` has
        the resolution of one second, so a token issued in the same second as
        the change is not ended. It never moves back (a clock that went back
        would let ended tokens in again)."""
        boundary = datetime.fromtimestamp(int(self._now().timestamp()), UTC)
        if user.tokens_valid_after is not None:
            boundary = max(boundary, as_utc(user.tokens_valid_after))
        return boundary

    async def _invalidate_jwts(self, user: UserT) -> None:
        """End the JWT access tokens issued before now (see `_jwt_boundary`)."""
        with self._in_database():
            await user.set(
                {self.user_model.tokens_valid_after: self._jwt_boundary(user)}
            )

    # -- requests -------------------------------------------------------------------

    async def find_user_by_id(self, user_id: Any) -> UserT | None:
        """A user by id, or None."""
        return await self._user(user_id)

    async def principal_for_token(
        self, secret: str, *, kinds: Iterable[str]
    ) -> AuthResult[UserT] | None:
        """
        The principal of a valid token of these kinds, whose user is active.
        Notes the use, so that sessions slide and `last_used` is kept.
        """
        found = await self._token_verdict(secret, kinds)
        if not isinstance(found, AuthResult):
            return None
        await self._note_use(found.token)
        return found

    async def _token_verdict(
        self, secret: str, kinds: Iterable[str]
    ) -> AuthResult[UserT] | IdentifyReason:
        row, why = await self._lookup_why(secret, kinds)
        if row is None:
            return why or IdentifyReason.INVALID
        found = await self._user(row.user_id)
        if found is None or not found.is_active:
            return IdentifyReason.INVALID
        try:
            limit = self._limit_of(row.limit)
        except (AuthSetupError, ValidationError):
            # a right that no enum has any more: the token holds nothing
            log.warning("the limit of a token cannot be read, it is refused")
            return IdentifyReason.INVALID
        return AuthResult(
            user=found,
            limit=limit,
            token=row,
            method=row.kind,
        )

    @wrap_driver_errors
    async def _note_use(self, row: Token) -> None:
        now = self._now()
        chosen = self.policies.get(row.policy)
        changes: dict[str, Any] = {"last_used": now}
        if row.kind == SESSION and isinstance(chosen, Session):
            interval = min(timedelta(minutes=1), chosen.idle / 10)
            ends = now + chosen.idle
            absolute = as_utc(row.absolute_at)
            if absolute is not None:
                ends = min(ends, absolute)
            changes["expires_at"] = ends
        else:
            interval = timedelta(minutes=1)
        last = as_utc(row.last_used)
        if last is None and row.kind == SESSION:
            last = as_utc(row.created_at)
        if last is not None and now - last < interval:
            return
        collection = self.token_model.get_pymongo_collection(
            self._pinned_database()
        )
        await collection.update_one({"_id": row.id}, {"$set": changes})

    async def identify(self, request: RequestInfo) -> Identified[UserT]:
        """
        Who sends this request, as an `Identified`: the principal, or the
        reason there is none. Every backend whose transport finds a credential
        is asked, in order.

        - A credential that was sent and that no backend accepted (a bearer
          token, an API key, a Basic password) refuses the request, with the
          reason of that refusal, even when another credential of the request
          is good (RFC 6750 section 3.1; no fall-through to the next
          authenticator). A refused cookie is only a stale one and does not
          veto a good credential.
        - Otherwise the first principal wins.
        - Otherwise the first refusal tells why; nothing sent is NONE.

        A strategy does not raise for a refusal: an exception out of a
        strategy is a bug of the program and is not hidden.
        """
        await _services.refresh_roles(self)
        accepted: list[Identified[Any]] = []
        refusals: list[Identified[Any]] = []
        for backend in self.backends:
            found = await backend.identify(self, request)
            if found.reason is IdentifyReason.NONE:
                continue
            (accepted if found.principal is not None else refusals).append(
                found
            )
        taken = {
            f.credential.value for f in accepted if f.credential is not None
        }
        vetoes = [
            refusal
            for refusal in refusals
            # a stale cookie does not veto a good credential: a browser keeps
            # one after a session ended
            if refusal.credential is None
            or (
                refusal.credential.cookie is None
                and refusal.credential.value not in taken
            )
        ]
        if vetoes:
            return cast("Identified[UserT]", _most_specific_refusal(vetoes))
        if accepted:
            # the use is noted of the credential that won, and only then: a
            # request that is refused does not slide a session
            winner = accepted[0]
            if winner.principal is not None and isinstance(
                winner.principal.token, Token
            ):
                await self._note_use(winner.principal.token)
            return cast("Identified[UserT]", winner)
        if refusals:
            return cast("Identified[UserT]", _most_specific_refusal(refusals))
        return cast("Identified[UserT]", NOBODY)

    # -- JWT ------------------------------------------------------------------------

    @staticmethod
    def _jwt_for(
        config: JWTConfig,
        user: User,
        policy: str,
        limit: TokenLimit | None,
        now: datetime,
        ends: datetime,
        family: str | None = None,
    ) -> str:
        claims: dict[str, Any] = {
            "iss": config.issuer,
            "sub": str(user.id),
            "aud": config.audience,
            "exp": int(ends.timestamp()),
            "iat": int(now.timestamp()),
            "jti": secrets.token_hex(16),
            "client_id": policy,
        }
        if limit is not None:
            claims.update(limit.wire())
        if family is not None:
            claims["sid"] = family  # the login, so a logout can end it
        return encode(config, claims)

    async def principal_for_jwt(self, token: str) -> AuthResult[UserT] | None:
        """The principal of a valid JWT access token, or None."""
        found = await self._jwt_verdict(token)
        return found if isinstance(found, AuthResult) else None

    async def _jwt_verdict(
        self, token: str
    ) -> AuthResult[UserT] | IdentifyReason:
        if self.jwt is None or not looks_like_jwt(token):
            return IdentifyReason.INVALID
        try:
            claims = decode(self.jwt, token, self._now())
            subject = claims.get("sub")
            if not isinstance(subject, str):
                return IdentifyReason.INVALID
            user_id = self._parse_user_id(subject)
            if user_id is None:
                return IdentifyReason.INVALID
        except TokenExpiredError:
            return IdentifyReason.EXPIRED
        except TokenError:
            # a bad token. Only this: a setup error is a bug of the app and
            # must be seen
            return IdentifyReason.INVALID
        if await self._jwt_is_revoked(claims):
            return IdentifyReason.INVALID
        found = await self._user(user_id)
        if found is None or not found.is_active:
            return IdentifyReason.INVALID
        valid_after = as_utc(found.tokens_valid_after)
        if valid_after is not None and claims["iat"] < valid_after.timestamp():
            return IdentifyReason.INVALID
        try:
            limit = self._limit_of_claims(claims)
        except (AuthSetupError, ValidationError):
            return IdentifyReason.INVALID  # a limit that cannot be read
        return AuthResult(user=found, limit=limit, token=claims, method="jwt")

    async def _jwt_is_revoked(self, claims: dict[str, Any]) -> bool:
        if self.jwt_revoked_model is None:
            return False
        keys = [claims["jti"]]
        family = claims.get("sid")
        if isinstance(family, str):
            keys.append(family_key(family))
        with self._in_database():
            row = await self.jwt_revoked_model.find_one({"jti": {"$in": keys}})
        return row is not None

    async def revoke_jwt(self, token: str) -> bool:
        """
        Put a JWT access token on the deny list, so it stops working before
        it ends. True if the token is now revoked. False if it is not a valid
        token of ours or has ended already (nothing to revoke). Needs
        `Auth(tokens=TokenSettings(jwt_revoked_model=...))`. Costs one query on every request that
        carries a JWT.
        """
        model = self.jwt_revoked_model
        if model is None:
            raise AuthSetupError(
                "the deny list is off: Auth(tokens=TokenSettings(jwt_revoked_model=RevokedJWT)) "
                "turns it on",
                hint="Set Auth(tokens=TokenSettings(jwt_revoked_model=RevokedJWT)) to enable JWT revocation.",
            )
        if self.jwt is None:
            return False
        now = self._now()
        try:
            claims = decode(self.jwt, token, now)
        except TokenError:
            return False
        return await self._deny(self.jwt, model, claims)

    async def _deny(
        self,
        jwt: JWTConfig,
        model: type[RevokedJWT],
        claims: dict[str, Any],
        *,
        only_new: bool = False,
    ) -> bool:
        """
        Put a JWT on the deny list. True when it is on the list afterwards;
        with `only_new`, True only when this call put it there.
        """
        ends = datetime.fromtimestamp(float(claims["exp"]), tz=UTC)
        ends += jwt.leeway  # a token is still accepted for the leeway
        try:
            with self._in_database():
                await model(jti=claims["jti"], expires_at=ends).insert()
        except DuplicateKeyError:
            return not only_new
        return True


_REFUSAL_PRIORITY: dict[IdentifyReason | None, int] = {
    IdentifyReason.INVALID: 1,
    IdentifyReason.EXPIRED: 2,
    IdentifyReason.SECOND_FACTOR: 3,
    IdentifyReason.THROTTLED: 4,
    IdentifyReason.UNAVAILABLE: 5,
}


def _most_specific_refusal(
    refusals: Sequence[Identified[Any]],
) -> Identified[Any]:
    """Pick the most specific refusal (UNAVAILABLE > THROTTLED > SECOND_FACTOR
    > EXPIRED > INVALID), keeping the first refusal on ties."""
    return max(refusals, key=lambda r: _REFUSAL_PRIORITY.get(r.reason, 0))
