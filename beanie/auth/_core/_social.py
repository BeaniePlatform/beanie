"""Login with a provider, for `Auth`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from beanie._time import as_utc
from beanie.auth._core._links import AuthLinks, UserT
from beanie.auth._models import (
    SocialAccount,
    User,
)
from beanie.auth._permissions import ADMINISTRATOR
from beanie.auth._result import AuthResult
from beanie.auth._social import (
    Authenticator,
    LinkPolicy,
    ProviderIdentity,
    RoleSync,
)
from beanie.auth._token_limit import TokenLimit
from beanie.auth._tokens import (
    Issued,
    LoginRefused,
    Token,
)
from beanie.exceptions import (
    AuthError,
    AuthSetupError,
    IdentifierError,
    IdentityConflictError,
    LastSignInMethodError,
    ReauthenticationRequiredError,
)

_LOGIN_NOTE_EVERY = timedelta(minutes=1)
RECENT_LOGIN = timedelta(minutes=10)
log = logging.getLogger("beanie.auth")


class AuthSocial(AuthLinks[UserT]):
    # -- login with a provider ----------------------------------------------------------

    def _authenticator(self, provider: str) -> Authenticator:
        for found in self.authenticators:
            if found.name == provider:
                return found
        known = ", ".join(a.name for a in self.authenticators) or "none"
        raise AuthSetupError(
            f"this Auth has no authenticator {provider!r}, it has: {known}",
            hint="Register the provider in Auth(social=SocialSettings(authenticators=[...])).",
        )

    async def _provider_second_factor(
        self,
        provider: object,
        user: UserT,
        identity: ProviderIdentity,
        policy: str,
    ) -> str | None:
        """Issue a single-use second-factor proof for a provider login only when:
        - a local MFA gate is attached,
        - the provider explicitly configures an `Assurance` rule with `factors >= 2`,
        - the `(provider, subject)` account is already linked to `user` (never on
          same-request `link_by_email`), and
        - `identity.amr` shows at least two factors."""
        gate = self._second_factor
        if gate is None:
            return None
        assurance = getattr(provider, "assurance", None)
        if assurance is None:
            return None
        from beanie.auth.oauth._assurance import Assurance

        if not isinstance(assurance, Assurance) or assurance.factors < 2:
            return None
        existing = await self._social(identity)
        if existing is None or existing.user_id != user.id:
            return None
        result: str | None = gate.proof_from_provider(
            user, identity.amr, policy
        )
        return result

    async def login_with(
        self,
        provider: str,
        proof: Any,
        *,
        policy: str = "web",
        limit: TokenLimit | None = None,
        name: str | None = None,
        user_agent: str | None = None,
        address: str | None = None,
    ) -> Issued | None:
        """
        Log in with a provider: the authenticator checks the proof, then the
        identity is resolved to a user (see `LinkPolicy`) and the policy
        hands out a session or a token. None if the proof is refused or no
        user may log in. Raises `IdentityConflictError` when the e-mail belongs to
        an unverified account.
        """
        authenticator = self._authenticator(provider)
        identity = await authenticator.identify(proof)
        if identity is None:
            return None
        found = await self._resolve(identity, None, link_after_login=True)
        if found is None:
            return None
        second = await self._provider_second_factor(
            authenticator, found, identity, policy
        )
        issued = await self.login(
            found,
            policy=policy,
            limit=limit,
            name=name,
            user_agent=user_agent,
            address=address,
            second_factor=second,
        )
        if isinstance(issued, LoginRefused):
            return None
        await self._sync_roles_after_login(found, identity, issued)
        return issued

    async def _social(
        self, identity: ProviderIdentity
    ) -> SocialAccount | None:
        with self._in_database():
            return await self.social_model.find_one(
                {"provider": identity.provider, "subject": identity.subject}
            )

    async def _note_social(
        self, account: SocialAccount, identity: ProviderIdentity
    ) -> None:
        """
        Keep the stored account in step with what the provider says now. Only
        what changed is written, and a value the provider does not give this
        time (no e-mail in a token, an empty name) never replaces the stored
        one: the profile is merged, not replaced. `last_login` moves on at
        most once a minute, so a token checked on every request is not a
        write on every request.
        """
        changes: dict[Any, Any] = {}
        if identity.email is not None and identity.email != account.email:
            changes["email"] = identity.email
        if (
            identity.email is not None
            and identity.email_verified != account.email_verified
        ):
            changes["email_verified"] = identity.email_verified
        if identity.name and identity.name != account.name:
            changes["name"] = identity.name
        given = {
            k: v for k, v in identity.profile.items() if v not in (None, "")
        }
        merged = {**account.profile, **given}
        if merged != account.profile:
            changes["profile"] = merged
        now = self._now()
        last = as_utc(account.last_login)
        if last is None or now - last >= _LOGIN_NOTE_EVERY:
            changes["last_login"] = now
        if changes:
            with self._in_database():
                await account.set(changes)

    async def _insert_social(
        self, user: User, identity: ProviderIdentity
    ) -> SocialAccount:
        user_id = user.id
        if user_id is None:
            raise AuthError(
                "the user is not saved",
                hint="Insert the user document before linking a social account.",
            )
        account = self.social_model(
            provider=identity.provider,
            subject=identity.subject,
            user_id=user_id,
            email=identity.email,
            email_verified=identity.email_verified,
            name=identity.name,
            profile=dict(identity.profile),
            created_at=self._now(),
            last_login=self._now(),
        )
        with self._in_database():
            await account.insert()
        return account

    async def _email_changed(
        self, user: UserT, old: str | None, identity: ProviderIdentity
    ) -> None:
        """Tell the hook that the provider now says another e-mail."""
        if identity.email is not None and old != identity.email:
            await self._call(
                self._on_provider_email_changed, user, old, identity.email
            )

    def _email_of(self, identity: ProviderIdentity) -> str | None:
        """The stored form of a verified e-mail of the provider, or None."""
        kind = self._kinds.get("email")
        if kind is None or not identity.email or not identity.email_verified:
            return None
        try:
            return kind.prepare(identity.email)
        except IdentifierError:
            return None

    async def find_user_by_social(
        self, provider: str, subject: str
    ) -> UserT | None:
        """
        The user linked to a provider account, or None. Makes no user and
        changes nothing, so it is the safe way to map a token of another
        service to a user.
        """
        with self._in_database():
            row = await self.social_model.find_one(
                {"provider": provider, "subject": subject}
            )
        return await self._user(row.user_id) if row is not None else None

    async def _administrators_who_can_sign_in(
        self,
        *,
        excluding: UserT | None = None,
        excluding_token_id: Any = None,
    ) -> list[UserT]:
        """
        The active holders of the administrator role who can sign in: they
        have a password, a linked provider account or an active token. One
        rule for the last administrator of the accounts and of a role sync.
        """
        query: dict[str, Any] = {
            "is_active": True,
            "roles": ADMINISTRATOR.name,
        }
        if excluding is not None:
            query["_id"] = {"$ne": excluding.id}
        with self._in_database():
            holders = await self.user_model.find(query).to_list()
            return [
                u
                for u in holders
                if await self._has_a_way_in(
                    u, excluding_token_id=excluding_token_id
                )
            ]

    async def _has_a_way_in(
        self, user: UserT, *, excluding_token_id: Any = None
    ) -> bool:
        if (
            user.password_hash
            and await self.identifier_model.find_one({"user_id": user.id})
            is not None
        ):
            return True
        # a service with no provider has no linked accounts to ask for
        if (
            self.authenticators
            and await self.social_model.find_one({"user_id": user.id})
            is not None
        ):
            return True
        tokens = await self.tokens(user)
        if excluding_token_id is not None:
            return any(t.id != excluding_token_id for t in tokens)
        return bool(tokens)

    @staticmethod
    def _log_kept_last_administrator(user: UserT) -> None:
        log.warning(
            "the groups of user %s no longer give the administrator "
            "role, kept because this is the last administrator",
            user.id,
        )

    @staticmethod
    def _role_sync_pipeline_expr(
        to_remove: list[str], to_add: list[str]
    ) -> Any:
        base: Any = {"$ifNull": ["$roles", []]}
        if to_remove:
            base = {
                "$filter": {
                    "input": base,
                    "as": "r",
                    "cond": {"$not": {"$in": ["$$r", to_remove]}},
                }
            }
        if not to_add:
            return base
        missing = {
            "$filter": {
                "input": to_add,
                "as": "r",
                "cond": {"$not": {"$in": ["$$r", base]}},
            }
        }
        return {"$concatArrays": [base, missing]}

    async def _sync_roles(self, user: UserT, sync: RoleSync) -> None:
        """
        Make the managed roles of a user follow the groups of the token.
        Only roles in `sync.managed` change, roles set by hand stay. An
        administrator role is not taken from the last administrator who can
        sign in when the sync asks for it (`keep_last_administrator`): it
        stays and the log says so.
        """
        to_remove = sorted(sync.managed - sync.granted)
        to_add = sorted(sync.granted)
        keep_admin = (
            sync.keep_last_administrator and ADMINISTRATOR.name in to_remove
        )
        kept_by_precheck = False
        if keep_admin and not await self._administrators_who_can_sign_in(
            excluding=user
        ):
            to_remove = [r for r in to_remove if r != ADMINISTRATOR.name]
            kept_by_precheck = True
        if not to_remove and not to_add:
            if kept_by_precheck and ADMINISTRATOR.name in user.roles:
                self._log_kept_last_administrator(user)
            return
        collection = self.user_model.get_pymongo_collection(
            self._pinned_database()
        )
        updated_expr = self._role_sync_pipeline_expr(to_remove, to_add)
        before = await collection.find_one_and_update(
            {"_id": user.id},
            [{"$set": {"roles": updated_expr}}],
            return_document=ReturnDocument.BEFORE,
        )
        before_roles = list((before or {}).get("roles") or ())
        had_admin = ADMINISTRATOR.name in before_roles
        if kept_by_precheck and had_admin:
            self._log_kept_last_administrator(user)
        remove_set = set(to_remove)
        kept = [r for r in before_roles if r not in remove_set]
        user.roles = [*kept, *[r for r in to_add if r not in kept]]
        if (
            keep_admin
            and not kept_by_precheck
            and had_admin
            and not await self._administrators_who_can_sign_in()
        ):
            self._log_kept_last_administrator(user)
            await collection.update_one(
                {"_id": user.id},
                {"$addToSet": {"roles": ADMINISTRATOR.name}},
            )
            user.roles = [ADMINISTRATOR.name, *user.roles]

    async def resolve_identity(
        self, identity: ProviderIdentity, *, policy: LinkPolicy | None = None
    ) -> UserT | None:
        """
        The user for a provider identity. Known: that user. Not known: link
        to the user with the same verified e-mail, or make a new user, as
        `link_policy` says (or `policy`, for this one call). None if no user
        may log in. When the identity carries a group map result
        (`role_sync`), the managed roles of the user follow it at once. A login
        with a provider (`login_with`, the OAuth service) changes them only
        after the login was accepted.
        """
        found = await self._resolve(identity, policy)
        await self._sync_identity_roles(found, identity)
        return found

    async def _sync_identity_roles(
        self, user: UserT | None, identity: ProviderIdentity
    ) -> None:
        if user is not None and identity.role_sync is not None:
            await self._sync_roles(user, identity.role_sync)

    async def _sync_roles_after_login(
        self, user: UserT, identity: ProviderIdentity, issued: Issued
    ) -> None:
        """
        The deferred e-mail link and managed roles of a browser or provider
        login are written only when `login` has accepted it, after the local
        factors. If the write fails, the login nobody received is ended.
        """
        try:
            if await self._social(identity) is None:
                with contextlib.suppress(DuplicateKeyError):
                    await self._insert_social(user, identity)
            await self._sync_identity_roles(user, identity)
        except Exception:
            await self._end_unseen(issued)
            raise

    def _link_by_email_for(self, provider: str) -> bool:
        for found in self.authenticators:
            if found.name == provider:
                override = getattr(found, "link_by_email", None)
                if isinstance(override, bool):
                    return override
                break
        return self.link_policy.link_by_email

    async def _resolve(
        self,
        identity: ProviderIdentity,
        policy: LinkPolicy | None,
        *,
        link_after_login: bool = False,
    ) -> UserT | None:
        rules = policy or self.link_policy
        link_by_email = (
            policy.link_by_email
            if policy is not None
            else self._link_by_email_for(identity.provider)
        )
        existing = await self._social(identity)
        if existing is not None:
            found = await self._user(existing.user_id)
            if found is not None:
                if not found.is_active:
                    return None
                old_email = existing.email
                await self._note_social(existing, identity)
                await self._email_changed(found, old_email, identity)
                return found
            with self._in_database():
                await existing.delete()  # its user is gone: start again
        email = self._email_of(identity)
        if email is not None and link_by_email:
            row = await self._identifier("email", email)
            local = await self._user(row.user_id) if row else None
            if row is not None and local is not None:
                if row.verified_at is None:
                    raise IdentityConflictError(
                        "an account with this e-mail exists but its e-mail "
                        "is not verified: log in to it first",
                        hint="Sign in to the existing account and verify its e-mail before linking the provider.",
                    )
                if not local.is_active:
                    return None
                if link_after_login:
                    return local
                try:
                    await self._insert_social(local, identity)
                except DuplicateKeyError:
                    return await self._after_race(identity)
                return local
        if not rules.create:
            return None
        return await self._create_from_identity(identity, email)

    async def _after_race(self, identity: ProviderIdentity) -> UserT | None:
        winner = await self._social(identity)
        return await self._user(winner.user_id) if winner else None

    async def _create_from_identity(
        self, identity: ProviderIdentity, email: str | None
    ) -> UserT | None:
        fields = (
            dict(self._social_fields(identity)) if self._social_fields else {}
        )
        user = self.user_model(**fields)
        with self._in_database():
            await user.insert()
        try:
            await self._insert_social(user, identity)
        except DuplicateKeyError:
            with self._in_database():
                await user.delete()
            return await self._after_race(identity)
        if (
            email is not None
            and await self._identifier("email", email) is None
        ):
            with contextlib.suppress(DuplicateKeyError), self._in_database():
                await self.identifier_model(
                    user_id=user.id,
                    kind="email",
                    value=email,
                    verified_at=self._now(),
                ).insert()
        await self._call(self._on_registered, user)
        return user

    async def confirm_presence(
        self,
        user: UserT,
        password: str | None = None,
        *,
        principal: AuthResult[UserT] | None = None,
    ) -> None:
        """
        The step before a sensitive account change (such as linking a provider
        account, enrolling TOTP, registering or removing a passkey, changing a
        password, or creating an API token): the password again, or, for a
        person who has no password, a login of the last ten minutes on the
        asking session (`principal`). A session that was only borrowed cannot
        add or remove a way in, and a fresh login on another device does not
        satisfy step-up for an older session. Wrong passwords are counted like
        wrong logins. Raises `ReauthenticationRequiredError` or
        `TooManyAttemptsError`.
        """
        if user.password_hash:
            key = f"step-up:{user.id}"
            await self.attempts_reserve(key, None)
            ok = False
            if isinstance(password, str) and password:
                verdict = await asyncio.to_thread(
                    self.hasher.verify, password, user.password_hash.reveal()
                )
                ok = verdict.ok
            if not ok:
                raise ReauthenticationRequiredError(
                    "the password is needed to confirm this action",
                    hint="Send the current password of the account with the request.",
                )
            await self._ask(self.throttle.succeeded(key))
            return
        issued_at: datetime | None = None
        if principal is not None and principal.user.id == user.id:
            if isinstance(principal.token, Token):
                issued_at = as_utc(principal.token.created_at)
            elif isinstance(principal.token, Mapping):
                raw_iat = principal.token.get("iat")
                if isinstance(raw_iat, (int, float)) and not isinstance(
                    raw_iat, bool
                ):
                    issued_at = datetime.fromtimestamp(raw_iat, UTC)
        if issued_at is None or self._now() - issued_at > RECENT_LOGIN:
            raise ReauthenticationRequiredError(
                "a person with no password must have signed in to this "
                "session a moment ago to confirm this action",
                hint="Sign in again in this session and pass principal=..., then try again.",
            )

    async def social_accounts(self, user: UserT) -> list[SocialAccount]:
        """The provider accounts linked to a user."""
        with self._in_database():
            return list(
                await self.social_model.find({"user_id": user.id}).to_list()
            )

    async def link_account(
        self, user: UserT, identity: ProviderIdentity
    ) -> SocialAccount:
        """
        Link a provider account to a user who is logged in. Linking it
        again changes nothing. An account of another user is a conflict.
        """
        existing = await self._social(identity)
        if existing is not None:
            if existing.user_id != user.id:
                raise IdentityConflictError(
                    "this account is already linked to another user",
                    hint="Unlink the provider account from the other user first, or sign in to that user.",
                )
            old_email = existing.email
            await self._note_social(existing, identity)
            await self._email_changed(user, old_email, identity)
            return existing
        try:
            return await self._insert_social(user, identity)
        except DuplicateKeyError as error:
            raise IdentityConflictError(
                "this account is already linked to another user",
                hint="Unlink the provider account from the other user first, or sign in to that user.",
            ) from error

    async def unlink_account(self, user: UserT, provider: str) -> bool:
        """
        Remove the accounts of a provider from a user. False if there was
        none. Refused if it would leave no way to log in.
        """
        mine = await self.social_accounts(user)
        removing = [a for a in mine if a.provider == provider]
        if not removing:
            return False
        if user.password_hash is None and len(removing) == len(mine):
            raise LastSignInMethodError(
                "this is the only way to log in, set a password or link "
                "another account first",
                hint="Set a password or link another account, then unlink.",
            )
        with self._in_database():
            for account in removing:
                await account.delete()
        return True
