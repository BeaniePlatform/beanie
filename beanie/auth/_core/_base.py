"""The state of `Auth`, accounts and the password login."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import (
    Callable,
    Mapping,
    Sequence,
)
from datetime import datetime
from enum import StrEnum
from typing import Any, Generic, cast

from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie._odm.database_context import (
    Database,
    default_database,
)
from beanie._time import utcnow
from beanie.auth._address import SharedAddressWatch
from beanie.auth._backends import (
    Backend,
    BearerTransport,
    CookieTransport,
    SessionStrategy,
    TokenStrategy,
)
from beanie.auth._identifiers import (
    MAX_RAW,
    IdentifierKind,
    Identifiers,
    canonical_name,
)
from beanie.auth._jwt import looks_like_jwt
from beanie.auth._mfa_realm import MFARealm
from beanie.auth._models import (
    Identifier,
    _ProviderFamily,
    bson_user_id,
    user_id_adapter,
)
from beanie.auth._passwords import PasswordHasher
from beanie.auth._permissions import (
    _NO_OBJECT,
    ADMINISTRATOR,
    Authorizer,
    Role,
    RoleBased,
    Rule,
    check_authorizer,
)
from beanie.auth._result import AuthResult
from beanie.auth._right_names import RightRegistry
from beanie.auth._secrets import Secrets
from beanie.auth._settings import (
    Hooks,
    LinkSettings,
    RightsSettings,
    SocialSettings,
    TokenSettings,
    UserT,
    check_group,
)
from beanie.auth._signed import Signer
from beanie.auth._social import (
    LinkPolicy,
    check_authenticators,
)
from beanie.auth._throttle import (
    AttemptAllowed,
    AttemptDeferred,
    LoginThrottle,
    MongoThrottle,
    Throttle,
    _AccountThrottleKey,
    _EmailThrottleKey,
    _InternalThrottleKey,
)
from beanie.auth._tokens import (
    PREFIXES,
    AccessRefresh,
    Bearer,
    Policy,
    Session,
    Token,
)
from beanie.exceptions import (
    AuthError,
    AuthSetupError,
    CollectionNotInitializedError,
    IdentifierError,
    IdentifierTakenError,
    InitError,
    TooManyAttemptsError,
)
from beanie.fields import Sensitive

log = logging.getLogger("beanie.auth")


def _storable(text: str) -> bool:
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


class AuthBase(Generic[UserT]):
    def __init__(
        self,
        *,
        user_model: type[UserT],
        identifier_model: type[Identifier] = Identifier,
        token_model: type[Token] = Token,
        identifiers: Sequence[IdentifierKind] = (),
        hasher: PasswordHasher | None = None,
        throttle: Throttle | None = None,
        clock: Callable[[], datetime] = utcnow,
        authorizer: Authorizer | None = None,
        mfa: MFARealm | None = None,
        secrets: Secrets | None = None,
        tokens: TokenSettings | None = None,
        links: LinkSettings[UserT] | None = None,
        hooks: Hooks[UserT] | None = None,
        social: SocialSettings | None = None,
        rights: RightsSettings | None = None,
        right_types: Sequence[type[StrEnum]] = (),
        database: AsyncDatabase[Any] | None = None,
    ) -> None:
        if database is not None and not isinstance(database, AsyncDatabase):
            raise AuthSetupError(
                f"database= must be a PyMongo AsyncDatabase, not "
                f"{type(database).__name__}",
                hint=(
                    "Pass a PyMongo AsyncDatabase (for example client['mydb']), "
                    "or omit database= to use the database of init_beanie()."
                ),
            )
        self._database: AsyncDatabase[Any] | None = database
        check_group(tokens, TokenSettings, "tokens")
        check_group(links, LinkSettings, "links")
        check_group(hooks, Hooks, "hooks")
        check_group(social, SocialSettings, "social")
        check_group(rights, RightsSettings, "rights")
        tokens = tokens or TokenSettings()
        links = links or LinkSettings()
        hooks = hooks or Hooks()
        social = social or SocialSettings()
        rights = rights or RightsSettings()
        policies = tokens.policies
        jwt = tokens.jwt
        self.prefixes: dict[str, str] = dict(PREFIXES)
        for kind, prefix in (tokens.prefixes or {}).items():
            if kind not in PREFIXES:
                known = ", ".join(PREFIXES)
                raise InitError(
                    f"there is no token kind {kind!r}, the kinds are: {known}",
                    hint=f"Use one of the known token kinds: {known}.",
                )
            if not isinstance(prefix, str) or not prefix:
                raise AuthSetupError(
                    f"the prefix for {kind!r} must be non-empty text",
                    hint="For example, use a prefix such as 'myapp_'.",
                )
            if jwt is not None and looks_like_jwt(prefix):
                raise AuthSetupError(
                    f"the prefix for {kind!r} has two dots, giving it JWT form",
                    hint="Use a prefix such as 'myapp_' with JWT enabled.",
                )
            self.prefixes[kind] = prefix
        self.user_model = user_model
        self._user_id_adapter = user_id_adapter(user_model)
        self.identifier_model = identifier_model
        self.token_model = token_model
        self.policies: dict[str, Policy] = dict(
            policies
            if policies is not None
            else {"web": Session(), "api": Bearer(), "mobile": AccessRefresh()}
        )
        self._clock = clock
        self.cookie_name = tokens.cookie_name
        self.jwt = jwt
        self.jwt_revoked_model = tokens.jwt_revoked_model
        self.logout_jti_model = social.logout_jti_model
        if secrets is not None and not isinstance(secrets, Secrets):
            raise AuthSetupError(
                f"secrets= must be a Secrets, not {type(secrets).__name__}",
                hint="Write Auth(secrets=Secrets(current='...')).",
            )
        self._signer = Signer(secrets) if secrets is not None else None
        self.reset_ttl = links.reset_ttl
        self.verify_ttl = links.verify_ttl
        self._on_reset_requested = links.on_reset_requested
        self._on_verify_requested = links.on_verify_requested
        self.backends: list[Backend] = list(
            tokens.backends
            if tokens.backends is not None
            else [
                Backend(
                    CookieTransport(tokens.cookie_name), SessionStrategy()
                ),
                Backend(BearerTransport(), TokenStrategy()),
            ]
        )
        kinds = identifiers or (Identifiers.email(),)
        self._kinds = {kind.name: kind for kind in kinds}
        self.hasher = hasher or PasswordHasher()
        if throttle is not None:
            self._check_throttle(throttle)
        # None: the shared throttle of the database, made at the first use
        # (the database is known only after `init_beanie`)
        self._throttle: Throttle | None = throttle
        # the gate of the second factor: set by `MFA(auth, ...)`
        self._second_factor: Any = None
        if not isinstance(mfa, MFARealm):
            raise AuthSetupError(
                "mfa= is required and must be an MFARealm"
                if mfa is None
                else "mfa must be an MFARealm",
                hint=(
                    "Pass mfa=MFARealm.required() or mfa=MFARealm.disabled(), "
                    "the same object for every Auth of the realm."
                ),
            )
        self.mfa_realm: MFARealm = mfa
        self._watch = SharedAddressWatch()
        self._on_registered = hooks.on_registered
        self._on_login = hooks.on_login
        self._on_provider_email_changed = hooks.on_provider_email_changed
        self._dummy_hash: str | None = None
        role_model = rights.role_model
        if role_model is not None and authorizer is not None:
            raise AuthSetupError(
                "role_model and an own authorizer do not mix: the roles of "
                "the database belong to the built-in authorizer",
                hint="Set either rights=RightsSettings(role_model=...) or authorizer=..., not both.",
            )
        self.role_model = role_model
        self.social_model = social.social_model
        check_authenticators(social.authenticators)
        self.authenticators = list(social.authenticators)
        self.link_policy = social.link_policy or LinkPolicy()
        self._social_fields = social.social_fields
        self.roles_ttl = rights.roles_ttl
        self.registry = RightRegistry(right_types)
        self._code_roles = _code_roles(rights.roles or ())
        self._rules: dict[StrEnum, Rule] = dict(rights.rules or {})
        for right in self._rules:
            self.registry.check(right)
        self._roles_loaded_at: datetime | None = None
        self._roles_stamp: tuple[int, datetime | None] | None = None
        if authorizer is not None:
            check_authorizer(authorizer)
        self.authorizer: Authorizer = authorizer or RoleBased(
            self._code_roles, self._rules, self.registry
        )

    @property
    def models(self) -> list[type[Document]]:
        """What to give to `init_beanie`."""
        found: list[type[Document]] = [
            self.user_model,
            self.identifier_model,
            self.token_model,
            self.social_model,
        ]
        if self.role_model is not None:
            found.append(self.role_model)
        if self.jwt_revoked_model is not None:
            found.append(self.jwt_revoked_model)
            found.append(_ProviderFamily)
        if self.logout_jti_model is not None:
            found.append(self.logout_jti_model)
        return found

    # -- identifiers ------------------------------------------------------------

    def _prepare(
        self, identifiers: Mapping[str, str]
    ) -> list[tuple[str, str]]:
        prepared = []
        for name, raw in identifiers.items():
            kind = self._kinds.get(name)
            if kind is None:
                known = ", ".join(self._kinds)
                raise AuthSetupError(
                    f"this Auth does not know the identifier kind {name!r}, "
                    f"it knows: {known}",
                    hint="Use one of those names, or add the kind to "
                    "Auth(identifiers=[...]).",
                )
            prepared.append((name, kind.prepare(raw)))
        return prepared

    def _pinned_database(self) -> AsyncDatabase[Any]:
        if self._database is not None:
            return self._database
        return cast("AsyncDatabase[Any]", default_database(self.user_model))

    def _in_database(self) -> Database:
        return Database(self._pinned_database())

    async def _identifier(self, kind: str, value: str) -> Identifier | None:
        with self._in_database():
            return await self.identifier_model.find_one(
                {"kind": kind, "value": value}
            )

    async def find_user(self, kind: str, value: str) -> UserT | None:
        """The user who has this identifier, or None."""
        known = self._kinds.get(kind)
        if known is None:
            raise AuthSetupError(
                f"this Auth does not know the kind {kind!r}",
                hint="Use a configured identifier kind or add it to Auth(identifiers=[...]).",
            )
        with self._in_database():
            found = await self._identifier(kind, known.prepare(value))
            if found is None:
                return None
            return await self._user(found.user_id)

    def _parse_user_id(self, raw: str) -> Any | None:
        """Parse a serialized user id string using `user_model`'s `id` field
        type, or return None if it does not validate."""
        try:
            return self._user_id_adapter.validate_python(raw)
        except ValidationError:
            return None

    async def _user(self, user_id: Any) -> UserT | None:
        with self._in_database():
            return cast(
                "UserT | None",
                await self.user_model.get(user_id, with_children=True),
            )

    # -- register ----------------------------------------------------------------

    async def register(
        self,
        *,
        identifiers: Mapping[str, str],
        password: str | None = None,
        **fields: Any,
    ) -> UserT:
        """
        Create a user. `identifiers` is what they log in with, like
        `{"email": "ann@example.com"}`. Without a password the user can log
        in only through a provider. Pass fields of your user model as keyword
        arguments. Passing `password_hash` raises `AuthSetupError`.
        """
        if "password_hash" in fields:
            raise AuthSetupError(
                "register manages password_hash internally",
                hint="Use the password= argument to set a password.",
            )
        prepared = self._prepare(identifiers)
        password_hash: Sensitive[str] | None = None
        if password is not None:
            if not prepared:
                raise AuthSetupError(
                    "a user with a password needs at least one identifier "
                    "to log in with",
                    hint="Pass at least one entry in identifiers={...} when registering with a password.",
                )
            self.hasher.check_policy(password)
            password_hash = Sensitive(
                await asyncio.to_thread(self.hasher.hash, password)
            )
        with self._in_database():
            for kind, value in prepared:
                if await self._identifier(kind, value) is not None:
                    raise IdentifierTakenError(
                        f"this {kind} is already in use",
                        hint=f"Sign in with this {kind} or register with a different one.",
                    )
            user = self.user_model(**fields, password_hash=password_hash)
            await user.insert()
            user_id = user.id
            if user_id is None:
                raise AuthError(
                    "the user was not saved",
                    hint="Ensure the user model is initialized with init_beanie() and inserts cleanly.",
                )
            try:
                for kind, value in prepared:
                    document = self.identifier_model(
                        user_id=user_id, kind=kind, value=value
                    )
                    await document.insert()
            except BaseException as error:
                # whatever the failure or cancellation is, no person is left
                # without names to log in with
                await asyncio.shield(self._undo_registration(user))
                if isinstance(error, DuplicateKeyError):
                    raise IdentifierTakenError(
                        "an identifier is already in use",
                        hint="Sign in with this identifier or register with a different one.",
                    ) from error
                raise
        await self._call(self._on_registered, user)
        return user

    async def _undo_registration(self, user: UserT) -> None:
        """Delete what a failed or cancelled registration wrote: every
        identifier row of the new person (also one whose write is not known
        to have failed) and the person. A step that fails is logged and the
        next one is still tried; the error of the registration is the one
        the caller needs."""
        with self._in_database():
            try:
                await self.identifier_model.find({"user_id": user.id}).delete()
            except Exception:
                log.exception(
                    "could not undo the identifiers of a registration"
                )
            try:
                await user.delete()
            except Exception:
                log.exception("could not undo the user of a registration")

    @staticmethod
    def _check_throttle(throttle: Any) -> None:
        missing = [
            name
            for name in (
                "attempt",
                "failed_address",
                "wait",
                "failed",
                "succeeded",
            )
            if not callable(getattr(throttle, name, None))
        ]
        if missing:
            raise AuthSetupError(
                "the throttle has no " + ", ".join(missing),
                hint=(
                    "A throttle has attempt(user, address) that answers "
                    "AttemptAllowed() or AttemptDeferred(seconds), "
                    "failed_address(address), wait, failed and succeeded. "
                    "Use LoginThrottle() for one process or "
                    "MongoThrottle(database) to share the limits."
                ),
            )

    @property
    def throttle(self) -> Throttle:
        """
        The login throttle. Without one given, the limits are kept in the
        database of the user model, so every worker shares them.
        """
        if self._throttle is None:
            try:
                database = self._pinned_database()
            except CollectionNotInitializedError as error:
                raise InitError(
                    "no throttle was given and the database of the users is "
                    "not ready",
                    hint=(
                        "Call init_beanie before the first login, or give "
                        "throttle=LoginThrottle() (one process only) or a "
                        "throttle of your own."
                    ),
                ) from error
            self._throttle = MongoThrottle(database, clock=self._clock)
        return self._throttle

    @throttle.setter
    def throttle(self, value: Throttle) -> None:
        self._check_throttle(value)
        self._throttle = value

    @staticmethod
    async def _call(hook: Callable[..., Any] | None, *args: Any) -> None:
        if hook is None:
            return
        result = hook(*args)
        if inspect.isawaitable(result):
            await result

    @staticmethod
    async def _ask(result: Any) -> Any:
        if inspect.isawaitable(result):
            return await result
        return result

    # -- authenticate --------------------------------------------------------------

    async def authenticate(
        self,
        identifier: str,
        password: str,
        *,
        address: str | None = None,
    ) -> UserT | None:
        """
        The user when the identifier and the password are right, else None.
        Raises `TooManyAttemptsError` while the name or the address is locked.
        """
        if not _storable(identifier):
            # text that no account can have and a throttle cannot store (an
            # unpaired surrogate): refused before it reaches the database or
            # any counter of a real name; it does not count against the address
            return None
        if len(identifier) > MAX_RAW:
            # no name is this long: refused before it is folded (the folding
            # can make text longer), and a wrong try of the address
            overlong_key = _InternalThrottleKey("too-long")
            await self.attempts_reserve(overlong_key, address)
            await self._after_wrong_attempt(address)
            return None
        key = self._prelookup_key(identifier)
        wait = await self._lock_wait(key, address)
        if wait > 0:
            raise TooManyAttemptsError(wait)
        user = await self._find_by_any(identifier)
        # check the account hard lock before hashing, while letting a valid
        # password succeed when only the per-name slow-down is active; wrong
        # passwords still go through attempts_reserve and honor slow-down
        counted: str = (
            key if user is None else _AccountThrottleKey(str(user.id))
        )
        if user is not None:
            wait = await self._lock_wait(counted, address)
            if wait > 0:
                raise TooManyAttemptsError(wait)
        stored = (
            user.password_hash.reveal()
            if user and user.is_active and user.password_hash is not None
            else None
        )
        if stored is None:
            # the same work for an unknown name, so timing tells nothing
            await asyncio.to_thread(
                self.hasher.verify, password, await self._dummy()
            )
            await self.attempts_reserve(counted, address)
            await self._after_wrong_attempt(address)
            return None
        verdict = await asyncio.to_thread(self.hasher.verify, password, stored)
        if not verdict.ok:
            await self.attempts_reserve(counted, address)
            await self._after_wrong_attempt(address)
            return None
        if verdict.needs_rehash and user is not None:
            fresh = await asyncio.to_thread(self.hasher.hash, password)
            hash_field = str(self.user_model.password_hash)
            updated = await self.user_model.get_pymongo_collection(
                self._pinned_database()
            ).update_one(
                {"_id": bson_user_id(user.id), hash_field: stored},
                {"$set": {hash_field: fresh}},
            )
            if updated.modified_count == 1:
                user.password_hash = Sensitive(fresh)
        await self._ask(self.throttle.succeeded(key))
        await self._ask(self.throttle.succeeded(counted))
        if user is not None:
            self._watch.seen(address, str(user.id))
        return user

    def _prelookup_key(self, identifier: str) -> str:
        email = self._kinds.get("email")
        if email is not None and email == Identifiers.email():
            try:
                return _EmailThrottleKey(email.prepare(identifier))
            except IdentifierError:
                pass
        return canonical_name(identifier)

    async def attempts_reserve(self, key: str, address: str | None) -> None:
        """Reserve one try of something that is limited like a login, in
        one step. Raises `TooManyAttemptsError` when the limit is full. A
        wrong try then needs no second call for the key; a right one calls
        the throttle `succeeded`."""
        result = await self._ask(self.throttle.attempt(key, address))
        if isinstance(result, AttemptDeferred):
            raise TooManyAttemptsError(result.seconds)
        if not isinstance(result, AttemptAllowed):
            raise AuthSetupError(
                f"the throttle answered {result!r} to attempt",
                hint="The method attempt answers AttemptAllowed() or AttemptDeferred(seconds).",
            )

    async def attempts_failed_address(self, address: str | None) -> None:
        """Count one wrong try against the address and no name."""
        await self._ask(self.throttle.failed_address(address))

    async def _after_wrong_attempt(self, address: str | None) -> None:
        """Count the address after a reserved try failed, only for custom
        throttles that do not reserve the address inside `attempt`."""
        if not isinstance(self.throttle, (LoginThrottle, MongoThrottle)):
            await self.attempts_failed_address(address)

    async def _release_address(self, address: str | None) -> None:
        """Return the per-address reservation after a right credential."""
        if isinstance(self.throttle, (LoginThrottle, MongoThrottle)):
            await self._ask(self.throttle._release_address(address))

    async def _lock_wait(self, key: str, address: str | None) -> float:
        """Seconds to wait for a hard lock before checking credentials."""
        if (
            isinstance(self.throttle, LoginThrottle)
            and type(self.throttle).wait is LoginThrottle.wait
        ) or (
            isinstance(self.throttle, MongoThrottle)
            and type(self.throttle).wait is MongoThrottle.wait
        ):
            return float(
                await self._ask(self.throttle._lock_wait(key, address))
            )
        return float(await self._ask(self.throttle.wait(key, address)))

    async def attempts_wait(self, key: str, address: str | None) -> float:
        """Seconds to wait before another try of something that is limited
        like a login (a registration, say), 0 when it may go on."""
        return float(await self._ask(self.throttle.wait(key, address)))

    async def attempts_failed(self, key: str, address: str | None) -> None:
        """Count one try against the limit of `key` and `address`."""
        await self._ask(self.throttle.failed(key, address))

    async def _find_by_any(self, raw: str) -> UserT | None:
        for name, kind in self._kinds.items():
            try:
                value = kind.prepare(raw)
            except IdentifierError:
                continue
            found = await self._identifier(name, value)
            if found is not None:
                return await self._user(found.user_id)
        return None

    async def _dummy(self) -> str:
        if self._dummy_hash is None:
            self._dummy_hash = await asyncio.to_thread(
                self.hasher.hash, "a password nobody uses"
            )
        return self._dummy_hash

    # -- permissions ---------------------------------------------------------------

    def can(
        self,
        subject: UserT | AuthResult[UserT],
        right: StrEnum,
        obj: Any = _NO_OBJECT,
    ) -> bool:
        """
        Whether a user, or the principal of a request, holds a right: a
        member of one of the enums of `right_types` (or our own `Right`).
        With an object, the rule of that right runs too. Passing `None`
        explicitly when an object rule is registered raises `UsageError`.
        A rule that is async needs `acan`.
        """
        if obj is _NO_OBJECT:
            return self.authorizer.can(subject, right)
        return self.authorizer.can(subject, right, obj)

    async def acan(
        self,
        subject: UserT | AuthResult[UserT],
        right: StrEnum,
        obj: Any = _NO_OBJECT,
    ) -> bool:
        """Like `can`, and awaits rules that are async."""
        asked = getattr(self.authorizer, "acan", None)
        if asked is not None:
            if obj is _NO_OBJECT:
                return bool(await asked(subject, right))
            return bool(await asked(subject, right, obj))
        if obj is _NO_OBJECT:
            return self.authorizer.can(subject, right)
        return self.authorizer.can(subject, right, obj)

    def is_administrator(self, subject: UserT | AuthResult[UserT]) -> bool:
        """Whether the person holds the built-in role `ADMINISTRATOR`. The
        one answer to "may do everything"; a host with its own authorizer
        gives the hook `is_administrator(subject)`."""
        return self.authorizer.is_administrator(subject)

    def _now(self) -> datetime:
        return self._clock()


def _code_roles(roles: Sequence[Role]) -> dict[str, Role]:
    """The roles in code by name, and the built-in one. A name is used once,
    and the name of the built-in role is its own."""
    found: dict[str, Role] = {ADMINISTRATOR.name: ADMINISTRATOR}
    for role in roles:
        if role is ADMINISTRATOR:
            continue
        if role.name == ADMINISTRATOR.name:
            raise AuthSetupError(
                f"the name {role.name!r} is the name of the built-in role "
                "ADMINISTRATOR",
                hint="Choose another name for your role.",
            )
        if role.name in found:
            raise AuthSetupError(
                f"the role {role.name!r} is listed twice",
                hint="Give each role one name.",
            )
        found[role.name] = role
    return found


def auth_now(auth: AuthBase[Any]) -> datetime:
    """Read the Auth clock for another module inside the Auth package."""
    return auth._now()
