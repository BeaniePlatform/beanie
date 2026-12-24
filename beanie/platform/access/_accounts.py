"""
Accounts of a server: users, roles and tokens of the admin panel and the MCP
server, kept by the auth core (`beanie.auth`).

A role is an `AccessRole`: how it chooses its collections, a ceiling of the
mode on them, the rights it holds and the collections it never reaches. A
person has one or several roles (Role objects) and, for the admin login, a
password. What a person may do is the merge of their roles (`effective()`);
a token is one client of one person (a laptop, a script) and carries a
`TokenLimit` that only narrows it.

The only built-in role is `ADMINISTRATOR` of `beanie.auth`. Roles are stored
as they are (the rights by name, the collections as wire forms), and read back
into objects; nothing is a string bridge.

The people live in collections of their own (`_beanie_admin_users`, ...,
named after the service collection), apart from the users of an application.
The service collection itself keeps the saved queries.

Nothing is written until something has to be stored: reading finds nothing in
a database that has no such collections, and the collections and their
indexes are made by the first write.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
from collections import OrderedDict
from collections.abc import (
    Callable,
    Coroutine,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum, StrEnum
from typing import Annotated, Any, TypeVar

from bson.errors import InvalidId
from pydantic import AfterValidator, Field, TypeAdapter, ValidationError
from pymongo import IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie import Document, init_beanie
from beanie._modes import Mode
from beanie._odm import process_state
from beanie._rights import DATA_RIGHTS, NOT_A_HOLDER, SELF_GRANT, Right
from beanie._rights_patterns import Matcher, Name, Prefix
from beanie._session_defaults import DEFAULT_ABSOLUTE, DEFAULT_IDLE
from beanie._time import as_utc, utcnow
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    LoginRefused,
    MFARealm,
    PasswordHasher,
    RightsSettings,
    Role,
    StoredRole,
    Throttle,
    TokenLimit,
    TokenSettings,
)
from beanie.auth import Session as SessionPolicy
from beanie.auth import Token as AuthToken
from beanie.auth import (
    User as AuthUser,
)
from beanie.auth._core import _services
from beanie.auth._right_names import RightRegistry
from beanie.auth._throttle import SHARED_COLLECTION as THROTTLE_COLLECTION
from beanie.auth._tokens import (
    ACCESS,
    API,
    REFRESH,
    SESSION,
    hash_secret,
)
from beanie.embedding_worker import TOKEN_COLLECTION as EMBEDDING_COLLECTION
from beanie.exceptions import (
    AccessError,
    AuthError,
    AuthRefusedError,
    AuthSetupError,
    IdentifierTakenError,
    PolicyError,
    PolicySettingsError,
    RoleNotFoundError,
    TokenNotFoundError,
    UserNotFoundError,
)
from beanie.fields import PydanticObjectId
from beanie.platform.access._principal import MCP, TOKEN, Principal
from beanie.platform.access._role import (
    AccessRole,
    Collections,
    Effective,
    effective,
    refuse_blind_writes,
)

SERVICE_COLLECTION = "_beanie_admin"


def _check_service_collection_name(name: str) -> str:
    if "\x00" in name:
        raise PolicySettingsError(
            "service_collection must not contain a null byte ('\\x00')",
            hint="Use a plain collection name without null bytes.",
        )
    if "$" in name:
        raise PolicySettingsError(
            "service_collection must not contain '$'",
            hint="Use a plain collection name without '$'.",
        )
    if name.startswith("system."):
        raise PolicySettingsError(
            "service_collection must not start with 'system.' (reserved by MongoDB)",
            hint="Pick a collection name that does not start with 'system.'.",
        )
    return name


# The deny entry of the policy is the prefix `<name>`: an empty or very short
# name would hide every collection. One definition for AdminConfig, McpConfig
# and the commands (Connection).
ServiceCollectionName = Annotated[
    str, Field(min_length=3), AfterValidator(_check_service_collection_name)
]
LAST_ADMINISTRATOR = "this is the last administrator"
LAST_WAY_IN = "this is the last way in of the last administrator"
FULL_SET_IS_ADMIN = "the full set of rights belongs to the built-in role admin"
TOKEN_PREFIX = "bmcp_"
MIN_PASSWORD = 10
# the farthest a token expiry or a history span may be: 100 years, a cap we
# chose (it also keeps every sum with a date inside the calendar)
MAX_SPAN_DAYS = 36500
DEFAULT_TOKEN_EXPIRY_DAYS = 90
DEFAULT_TOKEN_EXPIRY = f"{DEFAULT_TOKEN_EXPIRY_DAYS}d"


class _DefaultExpiry(Enum):
    DEFAULT = "default"


_USE_DEFAULT_EXPIRY = _DefaultExpiry.DEFAULT
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_MATCHERS = TypeAdapter(tuple[Matcher, ...])

hash_token = hash_secret
_Row = TypeVar("_Row", bound=Document)


def _too_far() -> AccessError:
    return AccessError(
        f"an expiry can be at most {MAX_SPAN_DAYS} days away",
        hint="Give an earlier date, or no expiry.",
    )


def check_expiry(day: dt.date, today: dt.date) -> dt.date:
    """The day a token may end on: not before `today`, not more than
    `MAX_SPAN_DAYS` days away. One rule for the command line, the panel and
    `create_token`."""
    if day < today:
        raise AccessError(
            f"the expiry {day.isoformat()} is already over",
            hint="Give today or a later date, or no expiry.",
        )
    if (day - today).days > MAX_SPAN_DAYS:
        raise _too_far()
    return day


def parse_expiry(text: str, today: dt.date) -> dt.date | None:
    """`90d`, `12w`, `1y` (days, weeks or years from today), `never`,
    or a date like 2027-01-31."""
    cleaned = text.strip().lower()
    if cleaned == "never":
        return None
    match = re.fullmatch(r"(\d+)([dwy])", cleaned)
    if match:
        digits = match.group(1).lstrip("0") or "0"
        if len(digits) > len(str(MAX_SPAN_DAYS)):
            raise _too_far()  # also keeps `int` from refusing a huge number
        unit = match.group(2)
        factor = 365 if unit == "y" else 7 if unit == "w" else 1
        days = int(digits) * factor
        if days > MAX_SPAN_DAYS:
            raise _too_far()
        return today + dt.timedelta(days=days)
    try:
        day = dt.date.fromisoformat(text.strip())
    except ValueError as error:
        raise AccessError(
            f"{text!r} is not an expiry",
            hint="Use 90d, 12w, 1y, never or a date such as 2027-01-31.",
        ) from error
    return check_expiry(day, today)


# ------------------------------------------------------------------- shapes


@dataclass(frozen=True, slots=True)
class User:
    name: str
    roles: tuple[str, ...]
    password_hash: str | None = None
    created: dt.datetime | None = None
    # the id of the person, which saved queries and the like belong to (a name
    # can be given again to someone else, an id never is)
    id: str | None = None


@dataclass(frozen=True, slots=True)
class Token:
    name: str
    user: str
    # what it only narrows; None is a token that is its person
    limit: TokenLimit | None = None
    expires: dt.date | None = None
    created: dt.datetime | None = None
    last_used: dt.datetime | None = None


@dataclass(frozen=True, slots=True)
class Session:
    """A person logged in to the panel: the user, their roles, what the
    merge of the roles gives, the session id."""

    user: User
    roles: tuple[Role, ...]
    effective: Effective
    session_id: str


# ------------------------------------------------------------ the documents


@dataclass(frozen=True, slots=True)
class Models:
    """The documents of the people of one service collection."""

    user: type[Any]
    identifier: type[Identifier]
    token: type[AuthToken]
    role: type[Any]

    @property
    def all(self) -> list[Any]:
        return [self.user, self.identifier, self.token, self.role]


def people_collections(service: str = SERVICE_COLLECTION) -> tuple[str, ...]:
    """The collections that keep the people of a service collection."""
    return tuple(
        f"{service}_{kind}"
        for kind in ("users", "identifiers", "tokens", "roles")
    )


def protected_collections(
    service: str = SERVICE_COLLECTION,
) -> tuple[str, ...]:
    """The collections of a service collection and internal Beanie services
    that no agent and no cell of a notebook may read: the people, the role
    concurrency guard, the cards of the notebooks, the login
    throttle, and the embedding worker leases."""
    return (
        *people_collections(service),
        f"{service}_roles_guard",
        f"{service}_notebooks",
        THROTTLE_COLLECTION,
        EMBEDDING_COLLECTION,
    )


def service_deny_matchers(
    service: str = SERVICE_COLLECTION,
    *,
    exclude: Iterable[Matcher] = (),
) -> tuple[Matcher, ...]:
    """The single deny rule shared by DataService policies and notebook
    login plans: `system.*`, the entire `service` collection prefix, internal
    service collections, and any configured exclusions."""
    return (
        Prefix("system."),
        Prefix(service),
        Name(THROTTLE_COLLECTION),
        Name(EMBEDDING_COLLECTION),
        *exclude,
    )


_KEPT_MODELS = 16
_MODELS: OrderedDict[tuple[str, Any], Models] = OrderedDict()
process_state.register(
    "beanie/platform/access/_accounts.py:_MODELS", _MODELS.clear
)


def models_for(
    service: str = SERVICE_COLLECTION, database: Any = None
) -> Models:
    """
    The documents of a service collection, bound to their own names. One set
    of classes for each service collection and database: the classes are
    bound to a database by `init_beanie`, so two databases must not share
    them (the second binding would move the first Accounts to a foreign
    database). The last 16 pairs are kept; an older one is let go with its
    database, so a long run does not grow without a bound (an Accounts holds
    its own classes).
    """
    key = (service, database)
    found = _MODELS.get(key)
    if found is None:
        found = _make_models(service)
        _MODELS[key] = found
        while len(_MODELS) > _KEPT_MODELS:
            _MODELS.popitem(last=False)
    else:
        _MODELS.move_to_end(key)
    return found


def _make_models(service: str) -> Models:
    users, identifiers, tokens, roles = people_collections(service)

    class AdminUser(AuthUser):
        """A person who may use the admin panel or the MCP server."""

        name: str

        class Settings(AuthUser.Settings):
            name = users

    class AdminIdentifier(Identifier):
        class Settings(Identifier.Settings):
            name = identifiers

    class AdminToken(AuthToken):
        class Settings(AuthToken.Settings):
            name = tokens
            indexes = [
                *AuthToken.Settings.indexes,
                IndexModel(
                    [("user_id", 1), ("name", 1)],
                    name="token_name_per_user",
                    unique=True,
                    partialFilterExpression={"kind": API},
                ),
            ]

    class AdminRole(StoredRole):
        """A role as the database keeps it: the rights by name, the mode and
        the way of choosing collections by their words, the matchers as wire
        forms (`{"name": ...}`, `{"prefix": ...}`)."""

        mode: str = Mode.READ_ONLY.value
        collections: str = Collections.SELECTED.value
        select: list[dict[str, str]] = Field(default_factory=list)
        exclude: list[dict[str, str]] = Field(default_factory=list)
        # may be the pattern of a token
        for_tokens: bool = False
        # the name of the login of the notebook of this role
        notebook_login: str | None = None

        class Settings(StoredRole.Settings):
            name = roles

        def to_role(self, registry: RightRegistry) -> AccessRole:
            try:
                mode = Mode(self.mode)
            except ValueError as error:
                valid = ", ".join(m.value for m in Mode)
                raise AccessError(
                    f"role {self.name!r} has unknown mode {self.mode!r}",
                    hint=f"Valid modes: {valid}. Replace or delete the role.",
                ) from error
            try:
                collections = Collections(self.collections)
            except ValueError as error:
                valid = ", ".join(c.value for c in Collections)
                raise AccessError(
                    f"role {self.name!r} has unknown collections "
                    f"{self.collections!r}",
                    hint=(
                        f"Valid collections values: {valid}. "
                        "Replace or delete the role."
                    ),
                ) from error
            return AccessRole(
                name=self.name,
                description=self.description,
                rights=frozenset(
                    registry.member(r, role=self.name) for r in self.rights
                ),
                mode=mode,
                collections=collections,
                select=_MATCHERS.validate_python(self.select),
                exclude=_MATCHERS.validate_python(self.exclude),
                for_tokens=self.for_tokens,
                notebook_login=self.notebook_login,
            )

        @classmethod
        def fields_of(cls, role: Role) -> dict[str, Any]:
            if not isinstance(role, AccessRole):
                raise AccessError(
                    f"the role {role.name!r} is not an AccessRole",
                    hint="Accounts keeps AccessRole objects: AccessRole("
                    "name=..., collections=..., rights={...}).",
                )
            return {
                **super().fields_of(role),
                "mode": role.mode.value,
                "collections": role.collections.value,
                "select": list(_MATCHERS.dump_python(role.select)),
                "exclude": list(_MATCHERS.dump_python(role.exclude)),
                "for_tokens": role.for_tokens,
                "notebook_login": role.notebook_login,
            }

    return Models(AdminUser, AdminIdentifier, AdminToken, AdminRole)


log = logging.getLogger("beanie.platform.access")

ROLE_NAMES_HINT = "Give a list of role names: roles=['support']."
NOT_GIVEN = (
    "you cannot give or change rights that you do not hold yourself: a role "
    "with rights you lack, or a person who holds such a role"
)


def role_names(roles: object) -> tuple[str, ...]:
    """
    The roles of a person as a tuple of role names (`str`). A bare string,
    Role objects, non-strings, empty names, an empty list, or duplicates
    are refused: a person without a role holds nothing.
    """
    if isinstance(roles, str) or not isinstance(roles, Sequence):
        raise AccessError(
            "the roles of a person are a list of role names, not a bare string",
            hint=ROLE_NAMES_HINT,
        )
    found = tuple(roles)
    if not all(isinstance(role, str) for role in found):
        raise AccessError(
            "the roles of a person are role names (str), not Role objects",
            hint=ROLE_NAMES_HINT,
        )
    if not found:
        raise AccessError(
            "a person needs at least one role", hint=ROLE_NAMES_HINT
        )
    if any(not name.strip() for name in found):
        raise AccessError("a role name cannot be empty", hint=ROLE_NAMES_HINT)
    twice = sorted({name for name in found if found.count(name) > 1})
    if twice:
        raise AccessError(
            f"the role {', '.join(map(repr, twice))} is given twice in the "
            "list of roles",
            hint="Give each role once.",
        )
    return found


def _check_name(name: str, what: str) -> None:
    if not _NAME.fullmatch(name):
        raise AccessError(
            f"{name!r} is not a usable {what} name",
            hint="Use 1 to 64 letters, digits, dots, dashes or underscores.",
        )


def _end_of(day: dt.date) -> dt.datetime:
    """A token is valid through its last day, so it ends when the day does."""
    return dt.datetime.combine(
        day + dt.timedelta(days=1), dt.time.min, tzinfo=dt.UTC
    )


# ----------------------------------------------------------------- accounts


def full_set_error() -> AccessError:
    """The refusal of a custom role that holds the full set."""
    return AccessError(
        FULL_SET_IS_ADMIN,
        hint="Give this role at least one right fewer, or use the built-in "
        "admin role.",
    )


class Accounts:
    def __init__(
        self,
        database: AsyncDatabase[Any],
        collection: str = SERVICE_COLLECTION,
        *,
        throttle: Throttle | None = None,
        hasher: PasswordHasher | None = None,
        clock: Callable[[], dt.datetime] = utcnow,
        session_idle: timedelta = DEFAULT_IDLE,
        session_absolute: timedelta = DEFAULT_ABSOLUTE,
    ) -> None:
        self._database = database
        self._clock = clock
        self._collection = database[collection]
        self._models = models_for(collection, database)
        self.auth: Auth[Any] = Auth(
            user_model=self._models.user,
            identifier_model=self._models.identifier,
            token_model=self._models.token,
            identifiers=[Identifiers.username(min_length=1)],
            hasher=PasswordHasher(min_length=MIN_PASSWORD)
            if hasher is None
            else hasher,
            throttle=throttle,
            clock=clock,
            mfa=MFARealm.disabled(),
            tokens=TokenSettings(
                policies={
                    "api": Bearer(ttl=None),
                    "web": SessionPolicy(
                        idle=session_idle, absolute=session_absolute
                    ),
                },
                prefixes={API: TOKEN_PREFIX},
                backends=[],
            ),
            rights=RightsSettings(
                role_model=self._models.role,
                roles=(),
                roles_ttl=timedelta(0),
            ),
            database=database,
        )
        self._bound = False
        self._ready = False
        self._start_lock = asyncio.Lock()
        self._dummy: str | None = None

    async def _start(self, *, indexes: bool = True) -> None:
        """
        Bind the documents to the database and, with `indexes`, make the
        collections and their indexes. The code that owns the accounts calls
        it once, at its own start (the panel, the MCP server, a `beanie`
        command); nothing starts by itself at a first call.
        Without `indexes` the accounts can be read but not written: a
        database user that only reads starts them so.
        """
        async with self._start_lock:
            if not self._bound:
                await init_beanie(
                    database=self._database,
                    document_models=self._models.all,
                    skip_indexes=True,
                    skip_search_indexes=True,
                )
                self._bound = True
            if indexes and not self._ready:
                for model in self._models.all:
                    found = [
                        i.index for i in model.beanie_model.settings.indexes
                    ]
                    if found:
                        await self._make_indexes(model, found)
                self._ready = True

    async def _make_indexes(self, model: Any, found: list[IndexModel]) -> None:
        try:
            await model.get_pymongo_collection(self._database).create_indexes(
                found
            )
        except PyMongoError as error:
            raise AccessError(
                f"the accounts could not make their indexes: {error}",
                hint="The database user must be allowed to create indexes "
                "(the createIndex privilege on the service collection), or "
                "somebody with that right starts the panel once.",
            ) from error

    def _need_bound(self) -> None:
        if not self._bound:
            raise AccessError(
                "the accounts are not started",
                hint="The panel, the MCP server and the beanie commands "
                "start them; code that builds Accounts itself calls "
                "`await accounts._start()` first.",
            )

    def _need_indexes(self) -> None:
        self._need_bound()
        if not self._ready:
            raise AccessError(
                "the accounts were started without their indexes, so they "
                "cannot be written",
                hint="Start them with indexes (`_start()`) in a process "
                "whose database user may write.",
            )

    # ------------------------------------------------------------------ roles

    @property
    def database(self) -> AsyncDatabase[Any]:
        """The database that holds the accounts (the edit log is kept there)."""
        return self._database

    @property
    def collection_name(self) -> str:
        return self._collection.name

    # ------------------------------------------------------------------ roles

    def _read_role(self, doc: Any) -> AccessRole:
        return doc.to_role(self.auth.registry)

    async def roles(self) -> list[Role]:
        """The built-in role and the stored ones by name. A stored role that
        cannot be read (a right no enum of the Auth has, a broken field) is
        logged with the way out and left out; `get_role` names it."""
        self._need_bound()
        found: list[Role] = []
        for doc in await self._models.role.find_all().to_list():
            try:
                found.append(self._read_role(doc))
            except (AuthSetupError, AccessError, ValidationError) as error:
                log.warning(
                    "the stored role %r is left out: %s", doc.name, error
                )
        return [ADMINISTRATOR, *sorted(found, key=lambda r: r.name)]

    async def roles_by_name(self) -> dict[str, Role]:
        """THE ONE place that builds the roles by name from `roles()`; a
        caller that needs them in several steps may pass the result on."""
        return {r.name: r for r in await self.roles()}

    async def _role_doc(self, name: str) -> Any:
        self._need_bound()
        doc = await self._models.role.find_one({"name": name})
        if doc is None:
            known = ", ".join(r.name for r in await self.roles())
            raise RoleNotFoundError(
                f"there is no role '{name}'",
                hint=f"Roles: {known}. Create one with `role create NAME --preset viewer`.",
            )
        return doc

    async def get_role(self, name: str) -> Role:
        if name == ADMINISTRATOR.name:
            return ADMINISTRATOR
        return self._read_role(await self._role_doc(name))

    @staticmethod
    def refuse_role(role: AccessRole) -> None:
        """Refuse a role that cannot be stored (a bad name, the built-in
        name, the full set, blind writes). The panel and the command line
        call it before any edit-log entry, so a refusal writes none."""
        _check_name(role.name, "role")
        if role.name == ADMINISTRATOR.name:
            raise AccessError(
                f"'{role.name}' is a built-in role and cannot be changed",
                hint="Choose another name for your own role.",
            )
        if role.is_full_set:
            raise full_set_error()
        refuse_blind_writes(role.rights, f"the role '{role.name}'")

    async def check_role_write(
        self,
        role: AccessRole,
        *,
        replace: bool = False,
        replace_hint: str | None = None,
    ) -> None:
        """Validate a role write and refuse a taken name unless `replace` is True."""
        self.refuse_role(role)
        if (
            not replace
            and await self._models.role.find_one({"name": role.name})
            is not None
        ):
            raise AccessError(
                f"the role {role.name} already exists",
                hint=replace_hint or "Pass replace=True to change it.",
            )

    async def create_role(
        self,
        role: AccessRole,
        *,
        replace: bool = False,
        replace_hint: str | None = None,
    ) -> AccessRole:
        """
        Store a role (refusing a taken name unless `replace=True`). A role
        with the full set of rights is refused: only the built-in
        `ADMINISTRATOR` holds it.
        """
        await self.check_role_write(
            role, replace=replace, replace_hint=replace_hint
        )
        self._need_indexes()
        await self.auth.save_role(role)
        return role

    async def set_role_notebook_login(
        self, name: str, login: str | None
    ) -> None:
        """The login of the database that the notebook of a role uses, by its
        name. Only a role that holds the direct notebook may name one, and
        such a role must keep a valid login name."""
        role = await self._stored_role(name, "name a login")
        updated = AccessRole(
            name=role.name,
            description=role.description,
            rights=role.rights,
            mode=role.mode,
            collections=role.collections,
            select=role.select,
            exclude=role.exclude,
            for_tokens=role.for_tokens,
            notebook_login=login,
        )
        await self.create_role(updated, replace=True)

    async def set_role_for_tokens(self, name: str, value: bool) -> None:
        """Mark a role as a pattern for tokens, or take the mark away."""
        role = await self._stored_role(name, "change")
        await self.create_role(
            role.model_copy(update={"for_tokens": value}), replace=True
        )

    async def _stored_role(self, name: str, what: str) -> AccessRole:
        if name == ADMINISTRATOR.name:
            raise AccessError(
                f"'{name}' is a built-in role and cannot be changed",
                hint=f"Create a role of your own to {what}.",
            )
        doc = await self._models.role.find_one({"name": name})
        if doc is None:
            raise RoleNotFoundError(
                f"there is no role '{name}'", hint="Create it first."
            )
        return doc.to_role(self.auth.registry)

    async def delete_role(self, name: str) -> None:
        if name == ADMINISTRATOR.name:
            raise AccessError(
                f"'{name}' is a built-in role and stays",
                hint="Create a role with another name and change that one.",
            )
        await self._role_doc(name)
        users = sorted(
            doc.name
            for doc in await self._models.user.find({"roles": name}).to_list()
        )
        if users:
            raise AccessError(
                f"the role '{name}' is used by "
                + ", ".join(f"'{user}'" for user in users),
                hint="Give those users another role first.",
            )
        await self.auth.delete_role(name)

    @staticmethod
    def grant_problems(giver: Effective, target: Role) -> list[str]:
        """What `giver` may not give with `target`, in words (empty: all of it).
        Checks administrator status, data rights/mode/collections/exclusions,
        `Right.NOTEBOOK`, and `notebook_login` matching."""
        if target is ADMINISTRATOR:
            return (
                []
                if giver.administrator
                else ["the administrator role: only an administrator gives it"]
            )
        if not isinstance(target, AccessRole):
            lacking = target.rights - giver.rights_somewhere()
            return [
                f"{r.value}: you do not hold it"
                for r in sorted(lacking, key=lambda r: r.value)
            ]
        return giver.problems(target)

    @staticmethod
    def check_grant(
        giver: Effective,
        targets: Sequence[Role],
        *,
        to_me: bool = False,
    ) -> None:
        """Refuse granting `targets` when `giver` lacks rights, collections,
        ceiling, `Right.NOTEBOOK`, or a matching `notebook_login`, or when
        granting `Right.NOTEBOOK` to themselves (`to_me`)."""
        held_logins = giver._notebook_logins()
        for target in targets:
            if target is ADMINISTRATOR:
                if not giver.administrator:
                    raise PolicyError(
                        NOT_GIVEN,
                        hint="Ask a person who holds the rights to do it, or choose rights that you hold.",
                    )
                continue
            if not isinstance(target, AccessRole):
                if target.rights - giver.rights_somewhere():
                    raise PolicyError(
                        NOT_GIVEN,
                        hint="Ask a person who holds the rights to do it, or choose rights that you hold.",
                    )
                continue
            has_notebook = Right.NOTEBOOK in target.rights
            non_notebook = target.model_copy(
                update={
                    "rights": target.rights - {Right.NOTEBOOK},
                    "notebook_login": None,
                }
            )
            if giver.problems(non_notebook):
                raise PolicyError(
                    NOT_GIVEN,
                    hint="Ask a person who holds the rights to do it, or choose rights that you hold.",
                )
            if has_notebook:
                if not giver.holds(Right.NOTEBOOK):
                    raise PolicyError(
                        NOT_A_HOLDER,
                        hint="Ask a person who holds the right to the notebook with direct database access.",
                    )
                if to_me:
                    raise PolicyError(
                        SELF_GRANT,
                        hint="Ask another person who holds the right to give it.",
                    )
                if (
                    not giver.administrator
                    and target.notebook_login not in held_logins
                ):
                    raise PolicyError(
                        f"cannot grant role '{target.name}' with notebook "
                        f"login '{target.notebook_login}': you do not hold "
                        "that notebook login",
                        hint="Ask an administrator or a holder of the same "
                        "notebook login to grant this role.",
                    )

    async def _need_stored(
        self, names: Sequence[str], known: Mapping[str, Role] | None
    ) -> tuple[Role, ...]:
        """Every role name is one that exists; `known` are the roles the caller
        already read, else they are read now (once, not once per role)."""
        found = await self.roles_by_name() if known is None else known
        resolved: list[Role] = []
        for name in names:
            if name not in found:
                raise RoleNotFoundError(
                    f"there is no role '{name}'",
                    hint="Roles: "
                    + ", ".join(found)
                    + ". Create one with `role create NAME --preset viewer`.",
                )
            resolved.append(found[name])
        return tuple(resolved)

    # ------------------------------------------------------------------ users

    @staticmethod
    def _user(doc: Any) -> User:
        return User(
            name=doc.name,
            roles=tuple(doc.roles),
            password_hash=(
                doc.password_hash.reveal()
                if doc.password_hash is not None
                else None
            ),
            created=as_utc(doc.created_at),
            id=str(doc.id),
        )

    async def directory(self) -> dict[str, str]:
        """Who is who: the id of every person and their name."""
        self._need_bound()
        return {
            str(doc.id): doc.name
            for doc in await self._models.user.find_all().to_list()
        }

    async def _find(self, name: str) -> Any:
        try:
            return await self.auth.find_user("username", name)
        except AuthError:
            return None

    async def users(self) -> list[User]:
        self._need_bound()
        found = await self._models.user.find_all().to_list()
        return sorted((self._user(d) for d in found), key=lambda u: u.name)

    async def get_user(self, name: str) -> User:
        self._need_bound()
        doc = await self._find(name)
        if doc is None:
            raise self._unknown(name)
        return self._user(doc)

    @staticmethod
    def _unknown(name: str) -> UserNotFoundError:
        return UserNotFoundError(
            f"there is no user '{name}'",
            hint="Create one with `beanie mcp user create`.",
        )

    async def create_user(
        self,
        name: str,
        roles: Sequence[str],
        *,
        password: str | None = None,
        giver: Effective | None = None,
    ) -> User:
        _check_name(name, "user")
        given = role_names(roles)
        resolved = await self._need_stored(given, None)
        if giver is not None:
            self.check_grant(giver, resolved, to_me=False)
        self._need_indexes()
        try:
            doc = await self.auth.register(
                identifiers={"username": name},
                password=password,
                name=name.casefold(),
                roles=list(given),
            )
        except IdentifierTakenError as error:
            raise AccessError(
                f"the user '{name}' already exists",
                hint="Remove it first, or change its role or password.",
            ) from error
        except AuthError as error:
            raise AccessError(
                str(error),
                hint="Read the text above: it names the field that was refused.",
            ) from error
        return self._user(doc)

    async def _need(self, name: str) -> Any:
        await self.get_user(name)
        return await self._find(name)

    async def administrators(self) -> set[str]:
        """The names of the roles that make a person an administrator: the
        built-in one, nothing else."""
        return {ADMINISTRATOR.name}

    async def _who_can_administer(self) -> set[str]:
        """The names of the active administrators who can sign in: a
        password, a linked provider account or an active token."""
        self._need_bound()
        found = await _services.administrators_who_can_sign_in(self.auth)
        return {doc.name for doc in found}

    async def admin_count(self) -> int:
        """How many administrators can sign in: active holders of the
        built-in administrator role with a password, a linked provider
        account or an active token."""
        return len(await self._who_can_administer())

    async def keep_an_administrator(
        self,
        name: str,
        new_roles: Sequence[str] | None = None,
    ) -> None:
        """
        Refuse a change that would leave nobody who holds the administrator
        role and can sign in: the user `name` changes to `new_roles`, or goes
        when `new_roles` is None. An administrator who cannot sign in is not
        protected. The admin panel and the commands say it with the same
        words.
        """
        given = None if new_roles is None else role_names(new_roles)
        user = await self.get_user(name)
        if ADMINISTRATOR.name not in user.roles:
            return
        if given is not None and ADMINISTRATOR.name in given:
            return
        counted = await self._who_can_administer()
        if user.name in counted and len(counted) <= 1:
            raise AccessError(
                LAST_ADMINISTRATOR,
                hint="Make another user an administrator first.",
            )

    async def set_roles(
        self,
        name: str,
        roles: Sequence[str],
        known: Mapping[str, Role] | None = None,
        *,
        giver: Effective | None = None,
        to_me: bool = False,
    ) -> None:
        """Replace the whole list of roles of a person. `known` are the roles
        the caller already read."""
        given = role_names(roles)
        doc = await self._need(name)
        resolved = await self._need_stored(given, known)
        if giver is not None:
            self.check_grant(giver, resolved, to_me=to_me)
        await doc.set({self._models.user.roles: list(given)})

    async def set_roles_keeping_an_administrator(
        self,
        name: str,
        roles: Sequence[str],
        known: Mapping[str, Role] | None = None,
        *,
        giver: Effective | None = None,
        to_me: bool = False,
    ) -> None:
        """
        Change the roles, and keep one administrator even when two people
        lower the last two at the same moment: the check before the change
        cannot see the other change, so the count is taken again after it and
        the change is taken back when nobody is left (both may be refused,
        never both kept). `known` are the roles the caller already read.
        """
        found = await self.roles_by_name() if known is None else known
        user = await self.get_user(name)
        before = user.roles
        was_counted = user.name in await self._who_can_administer()
        await self.keep_an_administrator(name, roles)
        await self.set_roles(name, roles, found, giver=giver, to_me=to_me)
        if was_counted and await self.admin_count() == 0:
            await self._restore(name, before)
            raise AccessError(
                LAST_ADMINISTRATOR,
                hint="Make another user an administrator first.",
            )

    async def _restore(self, name: str, names: Sequence[str]) -> None:
        """Put the stored names of the roles of a person back."""
        doc = await self._need(name)
        await doc.set({self._models.user.roles: list(names)})

    async def delete_user_keeping_an_administrator(self, name: str) -> None:
        """
        Delete a user, and keep one administrator even when two people delete
        the last two at the same moment. A removal cannot be taken back, so
        the user first drops all roles, the count is taken again, and the
        roles come back (with a refusal) when nobody is left, or when the
        removal fails. The removal ends once it has begun, also when the
        caller is cancelled: the person is deleted or as they were.
        """
        user = await self.get_user(name)
        counted = user.name in await self._who_can_administer()
        await self.keep_an_administrator(name, None)
        await _to_the_end(self._remove_keeping(name, user, counted))

    async def _remove_keeping(
        self, name: str, user: User, counted: bool
    ) -> None:
        try:
            await self._restore(name, ())
            if counted and await self.admin_count() == 0:
                raise AccessError(
                    LAST_ADMINISTRATOR,
                    hint="Make another user an administrator first.",
                )
            await self._delete_user(name)
        except BaseException:
            try:
                await self._restore(name, user.roles)
            except Exception:
                log.warning(
                    "the roles of '%s' could not be put back after a failed "
                    "removal",
                    name,
                    exc_info=True,
                )
            raise

    async def set_password(
        self, name: str, password: str, *, end_tokens: bool = False
    ) -> None:
        """
        Set the password. The sessions and the logins end with the old one;
        the API tokens (the `bmcp_` tokens of the MCP) stay unless
        `end_tokens` says so: a token is managed by its name, and a person who
        changes their own password does not want their client cut off.
        """
        doc = await self._need(name)
        try:
            if end_tokens:
                await self.auth.set_password(
                    doc, password, revoke=(SESSION, ACCESS, REFRESH, API)
                )
            else:
                await self.auth.set_password(doc, password)
        except AuthError as error:
            raise AccessError(
                str(error),
                hint="Read the text above: it names the field that was refused.",
            ) from error

    async def check_password(self, name: str, password: str) -> bool:
        """
        Whether a password is right, for a person who is already logged in
        (changing the password). An unknown name costs the same time.
        """
        self._need_bound()
        doc = await self._find(name)
        stored = (
            doc.password_hash.reveal()
            if doc is not None
            and doc.is_active
            and doc.password_hash is not None
            else None
        )
        if self._dummy is None:
            self._dummy = await asyncio.to_thread(
                self.auth.hasher.hash, "not-a-real-password"
            )
        try:
            verdict = await asyncio.to_thread(
                self.auth.hasher.verify, password, stored or self._dummy
            )
        except AuthError:
            return False
        return stored is not None and verdict.ok

    async def sign_in(
        self,
        name: str,
        password: str,
        *,
        address: str | None = None,
        user_agent: str | None = None,
    ) -> str | None:
        """
        The secret of a new session for a right name and password, else None.
        Too many wrong tries raise `TooManyAttemptsError` with the seconds to wait.
        """
        self._need_indexes()  # a session ends by an index
        doc = await self.auth.authenticate(name, password, address=address)
        if doc is None:
            return None
        issued = await self.auth.login(
            doc, policy="web", address=address, user_agent=user_agent
        )
        return None if isinstance(issued, LoginRefused) else issued.token

    async def sign_out(self, secret: str) -> None:
        """End one session."""
        self._need_bound()
        await self.auth.logout(secret)

    async def roles_of(self, person: str) -> tuple[Role, ...]:
        """The roles a person (their id, see `Principal.person_key`) holds now, as
        objects. A role that no longer exists is named in the error. THE ONE
        place that says why a person holds no rights: one warning on
        `beanie.platform.access` and the error, so every reader of the roles
        is covered once."""
        self._need_bound()
        try:
            doc = await self.auth.find_user_by_id(PydanticObjectId(person))
        except InvalidId:
            doc = None
        if doc is None:
            raise self._unknown(person)
        return await self._roles_of(doc)

    async def _roles_of(self, doc: Any) -> tuple[Role, ...]:
        try:
            found = await self.roles_by_name()
            missing = [n for n in doc.roles if n not in found]
            if missing:
                await self.get_role(missing[0])  # says why, and which
            return tuple(found[n] for n in doc.roles)
        except (
            AccessError,
            RoleNotFoundError,
            AuthSetupError,
            ValidationError,
        ) as error:
            log.warning("the rights of '%s' are refused: %s", doc.name, error)
            raise

    async def find_session(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Session | None:
        """
        The person of a session secret, with their roles read now, or None
        when the session is unknown, over, or its user is gone or inactive.
        `non_sensitive` are the collections whose models hold no sensitive
        field, the one index the caller owns.
        """
        if not secret:
            return None
        self._need_bound()
        found = await self.auth.principal_for_token(secret, kinds=(SESSION,))
        if found is None or found.token is None:
            return None
        owner = found.user
        try:
            roles = await self._roles_of(owner)
        except (
            AccessError,
            RoleNotFoundError,
            AuthSetupError,
            ValidationError,
        ):
            return None  # `_roles_of` has said why
        return Session(
            self._user(owner),
            roles,
            effective(roles, non_sensitive=non_sensitive),
            str(found.token.id),
        )

    async def delete_user(self, name: str) -> None:
        """Delete a person with their tokens and identifiers. When the
        database refuses a step, what was deleted before is put back, so the
        person is whole again. The removal ends once it has begun, also when
        the caller is cancelled."""
        await _to_the_end(self._delete_user(name))

    async def _delete_user(self, name: str) -> None:
        # by the stored name, not by an identifier: a person whose
        # identifiers are gone (a removal cut short) is still removable
        self._need_bound()
        doc = await self._models.user.find_one({"name": name.casefold()})
        if doc is None:
            raise self._unknown(name)
        tokens = await self._models.token.find({"user_id": doc.id}).to_list()
        identifiers = await self._models.identifier.find(
            {"user_id": doc.id}
        ).to_list()
        try:
            await self._models.token.find({"user_id": doc.id}).delete()
            await self._models.identifier.find({"user_id": doc.id}).delete()
            await doc.delete()
        except Exception:
            # a cancel at the end of the loop is not caught here: it cannot
            # tell whether a held delete will still apply, so nothing is put
            # back and a repeat of delete_user finishes the job.
            # each on its own: one that cannot be put back skips no other
            await _put_back(self._models.token, doc.id, tokens)
            await _put_back(self._models.identifier, doc.id, identifiers)
            raise

    # ----------------------------------------------------------------- tokens

    def _token(self, row: AuthToken, owner: str) -> Token:
        ends = as_utc(row.expires_at)
        return Token(
            name=row.name or "",
            user=owner,
            limit=None
            if row.limit is None
            else TokenLimit.from_wire(
                row.limit, right_types=self.auth.registry.types
            ),
            expires=(ends - dt.timedelta(days=1)).date() if ends else None,
            created=as_utc(row.created_at),
            last_used=as_utc(row.last_used),
        )

    async def tokens(self, user: str) -> list[Token]:
        self._need_bound()
        doc = await self._find(user)
        if doc is None:
            return []
        rows = await self.auth.tokens(doc, kinds=(API,))
        found = [self._token(row, doc.name) for row in rows]
        return sorted(found, key=lambda token: token.name)

    async def all_tokens(self) -> list[Token]:
        """The tokens of everyone, for the holder of Manage tokens."""
        self._need_bound()
        found: list[Token] = []
        for doc in await self._models.user.find_all().to_list():
            for row in await self.auth.tokens(doc, kinds=(API,)):
                found.append(self._token(row, doc.name))
        return sorted(found, key=lambda t: (t.user, t.name))

    async def create_token(
        self,
        user: str,
        name: str,
        *,
        mode: Mode | None = None,
        rights: Iterable[StrEnum] | None = None,
        collections: Sequence[Matcher] | None = None,
        expires: dt.date | None | _DefaultExpiry = _USE_DEFAULT_EXPIRY,
        non_sensitive: frozenset[str] = frozenset(),
    ) -> tuple[str, Token]:
        """
        Create a token. The secret is returned once and is not kept. A token
        only narrows its person: a ceiling of the mode, the data rights it
        names and, optionally, the collections it may reach. Without any of
        the three it holds the person's data rights only (a token is never an
        administrator). Defaults to 90-day expiry; pass `expires=None` for a
        token that does not expire. `non_sensitive` are the collections whose
        models hold no sensitive field.
        """
        _check_name(name, "token")
        today = as_utc(self._clock()).date()
        until: dt.date | None = (
            today + dt.timedelta(days=DEFAULT_TOKEN_EXPIRY_DAYS)
            if isinstance(expires, _DefaultExpiry)
            else expires
        )
        if until is not None:
            check_expiry(until, today)
        await self.get_user(user)
        doc = await self._find(user)
        roles = await self._roles_of(doc)
        person = effective(roles, non_sensitive=non_sensitive)
        limit = self._limit_for(person, mode, rights, collections)
        self._need_indexes()
        taken = await self._models.token.find_one(
            {"user_id": doc.id, "kind": API, "name": name}
        )
        if taken is not None:
            raise self._already(user, name)
        try:
            issued = await self.auth.login(
                doc,
                policy="api",
                limit=limit,
                name=name,
                expires_at=_end_of(until) if until else None,
            )
        except DuplicateKeyError as error:
            raise self._already(user, name) from error
        if isinstance(issued, LoginRefused):
            raise AuthRefusedError(
                "login was refused"
                if doc.is_active
                else "this user is not active",
                hint="Check whether this user may sign in.",
            )
        row = await self._models.token.find_one(
            {"secret_hash": hash_secret(issued.token)}
        )
        if row is None:
            raise AccessError(
                "the token was not saved",
                hint="Try again; if it repeats, look at the log of the database.",
            )
        return issued.token, self._token(row, doc.name)

    @staticmethod
    def _limit_for(
        person: Effective,
        mode: Mode | None,
        rights: Iterable[StrEnum] | None,
        collections: Sequence[Matcher] | None,
    ) -> TokenLimit | None:
        """The limit a token is made with, or the refusal of what the person
        does not hold."""
        if mode is None and rights is None and collections is None:
            return None
        held = person.rights_somewhere()
        data = frozenset(DATA_RIGHTS)
        wanted: frozenset[StrEnum]
        if rights is None:
            wanted = (
                mode.rights if mode is not None else frozenset(DATA_RIGHTS)
            ) & held
        else:
            wanted = frozenset(rights)
        outside = sorted(wanted - data, key=lambda r: r.value)
        if outside:
            raise AccessError(
                f"a token cannot hold "
                f"{', '.join(_label(r) for r in outside)}: "
                "it holds data rights only",
                hint="A token narrows the data rights of the roles of its "
                "person. Choose from: "
                + ", ".join(r.label for r in DATA_RIGHTS)
                + ".",
            )
        refuse_blind_writes(wanted, "the token")
        above = sorted(wanted - held, key=lambda r: r.value)
        if above:
            raise AccessError(
                f"the token cannot hold "
                f"{', '.join(_label(r) for r in above)}: the roles of the "
                "person do not",
                hint="Leave these rights out, or give the person a role "
                "that holds them.",
            )
        outside_collections = [
            c for c in collections or () if not person.reaches(c)
        ]
        if outside_collections:
            raise AccessError(
                "the token names collections the person does not reach: "
                + ", ".join(repr(c) for c in outside_collections),
                hint="A person gives only the collections they hold: name "
                "collections of their roles.",
            )
        ceiling = person.top_mode()
        if mode is not None and mode > ceiling:
            raise AccessError(
                f"the mode {mode.value} of the token is above the mode of "
                f"the person ({ceiling.value})",
                hint=f"Ask for {ceiling.value} or lower.",
            )
        return TokenLimit(
            mode=ceiling if mode is None else mode,
            rights=wanted,
            collections=None if collections is None else tuple(collections),
        )

    @staticmethod
    def _already(user: str, name: str) -> AccessError:
        return AccessError(
            f"'{user}' already has a token named '{name}'",
            hint="Revoke it first, or use another name.",
        )

    async def revoke_token(self, user: str, name: str) -> None:
        """Revoke a token by its name. Refused when it is the last way in of
        the last administrator."""
        self._need_bound()
        doc = await self._find(user)
        row = (
            await self._models.token.find_one(
                {"user_id": doc.id, "kind": API, "name": name}
            )
            if doc is not None
            else None
        )
        if doc is None or row is None:
            raise TokenNotFoundError(
                f"'{user}' has no token named '{name}'",
                hint="List the tokens of the user to see the names.",
            )
        counted = doc.name in await self._who_can_administer()
        if counted and not await _services.administrators_who_can_sign_in(
            self.auth, excluding_token_id=row.id
        ):
            raise AccessError(
                LAST_WAY_IN,
                hint="Create another token, set a password or make another "
                "user an administrator first.",
            )
        await row.delete()
        if counted and await self.admin_count() == 0:
            # the count after the delete also sees a revoke made at the same
            # moment: both may be refused, never both kept
            await _put_back(self._models.token, doc.id, [row])
            raise AccessError(
                LAST_WAY_IN,
                hint="Create another token, set a password or make another "
                "user an administrator first.",
            )

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Principal | None:
        """
        Who a token belongs to, or None. The roles are read now, so a lowered
        role or a deleted user takes effect on the very next request.
        """
        if not secret:
            return None
        self._need_bound()
        await _services.refresh_roles(self.auth)
        found = await self.auth.principal_for_token(secret, kinds=(API,))
        if found is None or found.token is None:
            return None
        row: AuthToken = found.token
        owner = found.user
        try:
            roles = await self._roles_of(owner)
        except (
            AccessError,
            RoleNotFoundError,
            AuthSetupError,
            ValidationError,
        ):
            return None  # `_roles_of` has said why
        return Principal.of(
            owner.name,
            roles,
            limit=found.limit,
            non_sensitive=non_sensitive,
            source=MCP,
            entered=TOKEN,
            token=row.name,
            token_id=f"token:{row.secret_hash.reveal()}",
            user_id=str(owner.id),
        )


async def _to_the_end(work: Coroutine[Any, Any, None]) -> None:
    """Run `work` to its end even when the caller is cancelled meanwhile (a
    request the server already has cannot be called back, so what follows it
    must run too). The caller still gets its `CancelledError`."""
    await asyncio.shield(asyncio.ensure_future(work))


async def _put_back(model: type[_Row], user_id: Any, rows: list[_Row]) -> None:
    """Insert again the rows of a person that a failed removal deleted. When
    it cannot, say so in the log: the error of the removal stays the answer."""
    try:
        kept = {
            row.id for row in await model.find({"user_id": user_id}).to_list()
        }
        missing = [row for row in rows if row.id not in kept]
        if missing:
            await model.insert_many(missing)
    except Exception:
        log.warning(
            "the %s of a person could not be put back after a failed removal",
            model.__name__,
            exc_info=True,
        )


def _label(right: StrEnum) -> str:
    return right.label if isinstance(right, Right) else right.value
