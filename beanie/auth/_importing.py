"""
Moving users from another system into `Auth`, for example from the Beanie
adapter of fastapi-users. The ids are kept, so references from other
collections stay valid, and the old password hashes keep working: they are
verified as they are and replaced at the next login.
"""

from __future__ import annotations

from collections.abc import (
    AsyncIterable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
)
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie.auth._core import Auth, _services
from beanie.auth._models import User, user_id_adapter
from beanie.auth._permissions import ADMINISTRATOR
from beanie.auth._social import ProviderIdentity
from beanie.exceptions import (
    AuthError,
    IdentifierError,
    ImportInterruptedError,
)


class ImportedUser(BaseModel):
    """One user to bring in, whatever the source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identifiers: Mapping[str, str]  # kind to value
    password_hash: str | None = None
    id: Any = None
    is_active: bool = True
    is_superuser: bool = False
    verified: frozenset[str] = frozenset()  # kinds that were verified
    social: tuple[ProviderIdentity, ...] = ()
    fields: Mapping[str, Any] = Field(default_factory=dict)  # your fields
    roles: tuple[str, ...] = ()


class ImportRowFailure(BaseModel):
    """
    A row that could not be imported. `source_id` is the id the source gave
    (None if it gave none), `code` is a short name of the reason
    (`missing_email`, `invalid_identifier`, `identifier_taken`,
    `unsupported_hash`, `import_failed`), `message` says what is wrong. It
    never holds a stored hash, a raw row or a credential. A model: build it
    by keyword, `ImportRowFailure(source_id=..., code=..., message=...)`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: Any
    code: str
    message: str


@dataclass(slots=True)
class ImportReport:
    created: int = 0
    skipped: int = 0  # already there
    failed: list[ImportRowFailure] = field(default_factory=list)


def fastapi_users_records(
    documents: Iterable[Mapping[str, Any]],
    *,
    fields: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
) -> Iterator[ImportedUser | ImportRowFailure]:
    """
    The users of `fastapi-users-db-beanie` as `ImportedUser`. `documents` are
    the raw documents of its collection, `fields` picks your own fields. A
    document that cannot be read comes out as an `ImportRowFailure` and the
    rest goes on; `import_users` puts it in the report.
    """
    for document in documents:
        email = document.get("email")
        if not isinstance(email, str) or not email:
            yield ImportRowFailure(
                source_id=document.get("_id"),
                code="missing_email",
                message="the source row has no email address"
                if email is None or email == ""
                else "the email of the source row is not text",
            )
            continue
        social = tuple(
            ProviderIdentity(
                provider=account["oauth_name"],
                subject=account["account_id"],
                email=account.get("account_email"),
                email_verified=False,
            )
            for account in document.get("oauth_accounts", [])
        )
        yield ImportedUser(
            id=document.get("_id"),
            identifiers={"email": email},
            password_hash=document.get("hashed_password") or None,
            is_active=document.get("is_active", True),
            is_superuser=document.get("is_superuser", False),
            verified=(
                frozenset({"email"})
                if document.get("is_verified")
                else frozenset()
            ),
            social=social,
            fields=fields(document) if fields else {},
        )


def _same_kept_user_id(
    user_model: type[User], supplied_id: Any, existing_id: Any
) -> bool:
    try:
        normalized = user_id_adapter(user_model).validate_python(supplied_id)
    except ValidationError:
        return False
    return bool(existing_id == normalized)


class _RefusedError(AuthError):
    """A row that is refused for a reason of its own (not a failure of the
    database): it becomes an `ImportRowFailure`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.reason = message


_CONVERT = (
    " Convert the hash to a kind that can be verified (scrypt, Django "
    "pbkdf2_sha256, bcrypt, or argon2 within the ceilings), or import the "
    "person without a hash so that they reset the password."
)


async def _import_one(
    auth: Auth[Any], record: ImportedUser, keep_ids: bool
) -> bool:
    """True if made, False if it was there already."""
    if record.password_hash:
        problem = auth.hasher.import_problem(record.password_hash)
        if problem is not None:
            raise _RefusedError("unsupported_hash", problem + "." + _CONVERT)
    try:
        prepared = _services.prepare(auth, record.identifiers)
    except IdentifierError as error:
        raise _RefusedError("invalid_identifier", str(error)) from error
    for kind, value in prepared:
        held = await _services.find_identifier(auth, kind, value)
        if held is None:
            continue
        if record.id is not None and held.user_id != record.id:
            if keep_ids and _same_kept_user_id(
                auth.user_model, record.id, held.user_id
            ):
                return False
            # not a repeat of this record: the identifier is another person's
            raise _RefusedError(
                "identifier_taken",
                f"the {kind} {value!r} belongs to another user already",
            )
        return False
    values: dict[str, Any] = {
        **record.fields,
        "password_hash": record.password_hash,
        "is_active": record.is_active,
        # a superuser of the other system is an administrator here
        "roles": [
            *record.roles,
            *([ADMINISTRATOR.name] if record.is_superuser else []),
        ],
    }
    if keep_ids and record.id is not None:
        if await auth.user_model.get(record.id) is not None:
            return False
        values["id"] = record.id
    user = auth.user_model(**values)
    await user.insert()
    user_id = user.id
    if user_id is None:
        raise AuthError(
            "the user was not saved",
            hint="Ensure the user model is initialized with init_beanie() and inserts cleanly.",
        )
    made: list[Any] = []
    try:
        for kind, value in prepared:
            row = auth.identifier_model(
                user_id=user_id,
                kind=kind,
                value=value,
                verified_at=_services.now(auth)
                if kind in record.verified
                else None,
            )
            await row.insert()
            made.append(row)
        for identity in record.social:
            try:
                made.append(
                    await _services.insert_social(auth, user, identity)
                )
            except DuplicateKeyError as error:
                raise _RefusedError(
                    "import_failed",
                    f"the {identity.provider} account {identity.subject!r} "
                    "belongs to another user already",
                ) from error
    except DuplicateKeyError:
        await _undo(user, made)
        return False
    except BaseException:
        # whatever went wrong, nothing stays half made, so a second run can
        # try this record again
        await _undo(user, made)
        raise
    return True


async def _undo(user: Any, made: list[Any]) -> None:
    for row in made:
        await row.delete()
    await user.delete()


def _describe(error: Exception) -> str:
    """What may be told about an unexpected error: our own text, or the name
    of the error and nothing it carries (it may hold a value of the row)."""
    if isinstance(error, AuthError):
        return str(error) or repr(error)
    if isinstance(error, ValidationError):
        names = sorted(
            {".".join(str(p) for p in e["loc"]) for e in error.errors()}
        )
        return "these fields are not valid: " + ", ".join(names)
    return f"the record could not be saved ({type(error).__name__})"


async def import_users(
    auth: Auth[Any],
    users: Iterable[ImportedUser | ImportRowFailure]
    | AsyncIterable[ImportedUser | ImportRowFailure],
    *,
    keep_ids: bool = True,
) -> ImportReport:
    """
    Bring users into `auth`. A user whose identifier or id is already there is
    skipped, so a second run does nothing twice. A bad row is reported in
    `failed` as an `ImportRowFailure` and the rest goes on: a row that the
    adapter could not read, a password hash that cannot be verified, an
    identifier of another user, a value that is not valid.

    A failure of the database (a lost connection, a timeout) is not a bad row.
    The import stops there and raises `ImportInterruptedError`, which holds
    the report so far and the id of the record that was being written; the
    rows after it are not tried. Look at that record, then run the import
    again: what was done is skipped.

    With `keep_ids=True`, equivalent representations of the same user ID
    are treated as a repeat according to the user model's ID field.
    """
    report = ImportReport()

    async def each() -> AsyncIterable[ImportedUser | ImportRowFailure]:
        if isinstance(users, AsyncIterable):
            async for record in users:
                yield record
        else:
            for record in users:
                yield record

    async for record in each():
        if isinstance(record, ImportRowFailure):
            report.failed.append(record)
            continue
        try:
            if await _import_one(auth, record, keep_ids):
                report.created += 1
            else:
                report.skipped += 1
        except _RefusedError as refused:
            report.failed.append(
                ImportRowFailure(
                    source_id=record.id,
                    code=refused.code,
                    message=refused.reason,
                )
            )
        except DuplicateKeyError as error:
            report.failed.append(
                ImportRowFailure(
                    source_id=record.id,
                    code="import_failed",
                    message=_describe(error),
                )
            )
        except PyMongoError as error:
            raise ImportInterruptedError(
                f"the import stopped at the record {record.id!r}: the "
                f"database failed ({type(error).__name__})",
                report=report,
                source_id=record.id,
                hint=(
                    "Inspect the record with this id: its user, identifier "
                    "and provider rows may be partly written. Fix the cause "
                    "and run the import again; what was done is skipped."
                ),
            ) from error
        except Exception as error:
            report.failed.append(
                ImportRowFailure(
                    source_id=record.id,
                    code="import_failed",
                    message=_describe(error),
                )
            )
    return report
