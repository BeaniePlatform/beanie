"""Atomic insert-only role creation: Auth.create_role."""

import asyncio
from contextvars import ContextVar
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from beanie._rights import Right
from beanie._time import as_utc
from beanie.actions import Insert, before_event
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Identifier,
    Identifiers,
    MFARealm,
    PasswordHasher,
    RightRegistry,
    RightsSettings,
    Role,
    Session,
    StoredRole,
    Token,
    TokenSettings,
    User,
)
from beanie.database import Database
from beanie.exceptions import AuthError, AuthSetupError, RoleConflictError
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
PASSWORD = "a long enough password"

HOLD_INSERT: ContextVar[tuple[asyncio.Event, asyncio.Event] | None] = (
    ContextVar("hold_insert", default=None)
)


class UnknownRight(StrEnum):
    PUBLISH = "publish"


class RoleUser(User):
    pass


class RoleIdentifier(Identifier):
    pass


class RoleToken(Token):
    pass


class RoleRecord(StoredRole):
    pass


class PausingRoleRecord(StoredRole):
    class Settings(StoredRole.Settings):
        pass

    @before_event(Insert)
    async def pause_when_held(self) -> None:
        held = HOLD_INSERT.get()
        if held is not None:
            reached, release = held
            reached.set()
            await release.wait()


class TaggedRole(Role):
    tag: str = ""


class TaggedRoleRecord(StoredRole):
    tag: str = ""

    def to_role(self, registry: RightRegistry) -> TaggedRole:
        base = super().to_role(registry)
        return TaggedRole(
            name=base.name,
            rights=base.rights,
            description=base.description,
            tag=self.tag,
        )

    @classmethod
    def fields_of(cls, role: Role) -> dict[str, Any]:
        return {
            **super().fields_of(role),
            "tag": role.tag if isinstance(role, TaggedRole) else "",
        }


class FixedClock:
    def __init__(self, moment: datetime = START) -> None:
        self.now = moment

    def __call__(self) -> datetime:
        return self.now


def make_auth(
    clock: FixedClock | None = None,
    *,
    role_model: type[StoredRole] = RoleRecord,
    database: Any = None,
) -> Auth[RoleUser]:
    kwargs: dict[str, Any] = {
        "user_model": RoleUser,
        "identifier_model": RoleIdentifier,
        "token_model": RoleToken,
        "hasher": PasswordHasher(scrypt_n=2**12),
        "identifiers": [Identifiers.email()],
        "clock": clock or FixedClock(),
        "rights": RightsSettings(
            role_model=role_model,
            roles=[Role(name="viewer", rights=frozenset({Right.READ}))],
        ),
        "tokens": TokenSettings(policies={"web": Session()}),
        "mfa": MFARealm.disabled(),
    }
    if database is not None:
        kwargs["database"] = database
    return Auth(**kwargs)


async def register_member(auth: Auth[RoleUser], *roles: str) -> RoleUser:
    return await auth.register(
        identifiers={"email": "member@example.com"},
        password=PASSWORD,
        roles=list(roles),
    )


async def test_create_role_inserts_document_and_takes_effect_at_once() -> None:
    clock = FixedClock()
    auth = make_auth(clock)
    async with init(*auth.models):
        member = await register_member(auth, "editor")
        assert not auth.can(member, Right.EDIT)

        await auth.create_role(
            Role(
                name="editor",
                rights=frozenset({Right.EXPORT, Right.EDIT, Right.READ}),
                description="Can edit records",
            )
        )

        assert auth.can(member, Right.EDIT)
        assert auth.can(member, Right.EXPORT)
        assert auth.can(member, Right.READ)
        assert not auth.can(member, Right.QUERY)
        stored = await RoleRecord.find_one({"name": "editor"})
        assert stored is not None
        assert stored.rights == sorted(
            [Right.EXPORT.value, Right.EDIT.value, Right.READ.value]
        )
        assert stored.description == "Can edit records"
        assert as_utc(stored.updated_at) == START


async def test_create_role_uses_role_model_fields_of_and_to_role() -> None:
    auth = make_auth(role_model=TaggedRoleRecord)
    async with init(*auth.models):
        member = await register_member(auth, "curator")
        assert not auth.can(member, Right.EXPORT)

        await auth.create_role(
            TaggedRole(
                name="curator",
                rights=frozenset({Right.EXPORT, Right.EDIT}),
                description="Curates collections",
                tag="tier-2",
            )
        )

        assert auth.can(member, Right.EXPORT)
        assert auth.can(member, Right.EDIT)
        assert not auth.can(member, Right.READ)
        stored = await TaggedRoleRecord.find_one({"name": "curator"})
        assert stored is not None
        assert stored.rights == sorted([Right.EDIT.value, Right.EXPORT.value])
        assert stored.description == "Curates collections"
        assert stored.tag == "tier-2"


async def test_create_role_overrides_code_role_once_and_refuses_second_create() -> (
    None
):
    auth = make_auth()
    async with init(*auth.models):
        member = await register_member(auth, "viewer")
        assert auth.can(member, Right.READ)
        assert not auth.can(member, Right.QUERY)

        await auth.create_role(
            Role(
                name="viewer",
                rights=frozenset({Right.QUERY}),
                description="DB override",
            )
        )
        assert auth.can(member, Right.QUERY)
        assert not auth.can(member, Right.READ)

        with pytest.raises(
            RoleConflictError, match=r"viewer.*already exists"
        ) as caught:
            await auth.create_role(
                Role(
                    name="viewer",
                    rights=frozenset({Right.EDIT}),
                    description="Second override",
                )
            )

        error = caught.value
        assert isinstance(error, AuthError)
        assert error.beanie_code == "role_conflict"
        assert "save_role" in (error.beanie_hint or "")
        assert isinstance(error.__cause__, DuplicateKeyError)

        assert await RoleRecord.find_all().count() == 1
        stored = await RoleRecord.find_one({"name": "viewer"})
        assert stored is not None
        assert stored.rights == [Right.QUERY.value]
        assert stored.description == "DB override"
        assert auth.can(member, Right.QUERY)
        assert not auth.can(member, Right.EDIT)


async def test_create_role_refuses_existing_role_without_overwriting() -> None:
    auth = make_auth()
    async with init(*auth.models):
        member = await register_member(auth, "editor")
        await auth.create_role(
            Role(
                name="editor",
                rights=frozenset({Right.READ}),
                description="Original",
            )
        )

        with pytest.raises(
            RoleConflictError, match=r"editor.*already exists"
        ) as caught:
            await auth.create_role(
                Role(
                    name="editor",
                    rights=frozenset({Right.EDIT}),
                    description="Replacement",
                )
            )

        error = caught.value
        assert isinstance(error, AuthError)
        assert error.beanie_code == "role_conflict"
        assert "save_role" in (error.beanie_hint or "")
        assert isinstance(error.__cause__, DuplicateKeyError)

        assert await RoleRecord.find_all().count() == 1
        stored = await RoleRecord.find_one({"name": "editor"})
        assert stored is not None
        assert stored.rights == [Right.READ.value]
        assert stored.description == "Original"
        assert auth.can(member, Right.READ)
        assert not auth.can(member, Right.EDIT)


async def test_concurrent_create_role_same_name_is_atomic() -> None:
    candidates = [
        (
            make_auth(),
            Role(
                name="editor",
                rights=frozenset({Right.READ}),
                description="First",
            ),
        ),
        (
            make_auth(),
            Role(
                name="editor",
                rights=frozenset({Right.EDIT}),
                description="Second",
            ),
        ),
        (
            make_auth(),
            Role(
                name="editor",
                rights=frozenset({Right.QUERY}),
                description="Third",
            ),
        ),
        (
            make_auth(),
            Role(
                name="editor",
                rights=frozenset({Right.EXPORT}),
                description="Fourth",
            ),
        ),
    ]
    async with init(*candidates[0][0].models):
        results = await asyncio.gather(
            *(auth.create_role(role) for auth, role in candidates),
            return_exceptions=True,
        )

        winners = [
            role
            for (_, role), result in zip(candidates, results, strict=True)
            if result is None
        ]
        failures = [
            result for result in results if isinstance(result, BaseException)
        ]

        assert len(winners) == 1
        assert len(failures) == len(candidates) - 1
        for failure in failures:
            assert isinstance(failure, RoleConflictError)
            assert isinstance(failure, AuthError)
            assert failure.beanie_code == "role_conflict"
            assert "editor" in str(failure)
            assert "already exists" in str(failure)
            assert "save_role" in (failure.beanie_hint or "")
            assert isinstance(failure.__cause__, DuplicateKeyError)

        assert await RoleRecord.find_all().count() == 1
        stored = await RoleRecord.find_one({"name": "editor"})
        assert stored is not None
        winner = winners[0]
        assert stored.rights == sorted(r.value for r in winner.rights)
        assert stored.description == winner.description


async def test_concurrent_create_role_distinct_names_both_succeed() -> None:
    first = make_auth()
    second = make_auth()
    async with init(*first.models):
        await asyncio.gather(
            first.create_role(
                Role(name="editor", rights=frozenset({Right.EDIT}))
            ),
            second.create_role(
                Role(name="auditor", rights=frozenset({Right.HISTORY}))
            ),
        )

        stored = {r.name: r for r in await RoleRecord.find_all().to_list()}
        assert set(stored) == {"editor", "auditor"}
        assert stored["editor"].rights == [Right.EDIT.value]
        assert stored["auditor"].rights == [Right.HISTORY.value]


async def test_create_role_uses_pinned_database_inside_Database() -> None:
    async with (
        scratch_database("auth_role_default") as default_db,
        scratch_database("auth_role_explicit") as explicit_db,
    ):
        auth = make_auth(database=explicit_db)
        await init_on(default_db, *auth.models, databases=[explicit_db])

        async with Database(default_db):
            await auth.create_role(
                Role(
                    name="editor",
                    rights=frozenset({Right.EDIT}),
                    description="Pinned",
                )
            )
            with pytest.raises(
                RoleConflictError, match=r"editor.*already exists"
            ) as caught:
                await auth.create_role(
                    Role(
                        name="editor",
                        rights=frozenset({Right.READ}),
                        description="Duplicate",
                    )
                )
            assert isinstance(caught.value.__cause__, DuplicateKeyError)

        assert (
            await RoleRecord.get_pymongo_collection(
                default_db
            ).count_documents({})
            == 0
        )
        stored = await RoleRecord.get_pymongo_collection(explicit_db).find_one(
            {"name": "editor"}
        )
        assert stored is not None
        assert stored["rights"] == [Right.EDIT.value]
        assert stored["description"] == "Pinned"


async def test_create_role_requires_role_model() -> None:
    auth = Auth(
        user_model=RoleUser,
        identifier_model=RoleIdentifier,
        token_model=RoleToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        clock=FixedClock(),
        mfa=MFARealm.disabled(),
    )
    async with init(*auth.models):
        with pytest.raises(
            AuthSetupError, match=r"create_role.*role_model"
        ) as caught:
            await auth.create_role(Role(name="editor"))
        assert caught.value.beanie_code == "auth_setup"
        assert "RightsSettings" in (caught.value.beanie_hint or "")
        assert "role_model" in (caught.value.beanie_hint or "")


async def test_create_role_refuses_built_in_administrator_name() -> None:
    auth = make_auth()
    async with init(*auth.models):
        with pytest.raises(
            AuthSetupError, match=rf"{ADMINISTRATOR.name}.*built-in"
        ) as caught:
            await auth.create_role(
                Role(name=ADMINISTRATOR.name, rights=frozenset({Right.READ}))
            )
        assert caught.value.beanie_code == "auth_setup"
        assert "another name" in (caught.value.beanie_hint or "")
        assert await RoleRecord.find_all().count() == 0


async def test_create_role_refuses_unregistered_right() -> None:
    auth = make_auth()
    async with init(*auth.models):
        with pytest.raises(
            AuthSetupError, match=r"publish.*UnknownRight"
        ) as caught:
            await auth.create_role(
                Role(
                    name="publisher", rights=frozenset({UnknownRight.PUBLISH})
                )
            )
        assert caught.value.beanie_code == "auth_setup"
        assert "right_types" in (caught.value.beanie_hint or "")
        assert "UnknownRight" in (caught.value.beanie_hint or "")
        assert await RoleRecord.find_all().count() == 0


async def test_concurrent_save_role_and_create_role_raises_role_conflict_not_raw_duplicate() -> (
    None
):
    saving = make_auth(role_model=PausingRoleRecord)
    creating = make_auth(role_model=PausingRoleRecord)
    async with init(*saving.models):
        reached, release = asyncio.Event(), asyncio.Event()

        async def run_save() -> None:
            HOLD_INSERT.set((reached, release))
            await saving.save_role(
                Role(
                    name="editor",
                    rights=frozenset({Right.EDIT}),
                    description="From save_role",
                )
            )

        save_task = asyncio.create_task(run_save())
        await reached.wait()

        # While save_role observed stored is None and is paused before insert,
        # create_role inserts the same role name atomically.
        await creating.create_role(
            Role(
                name="editor",
                rights=frozenset({Right.READ}),
                description="From create_role",
            )
        )

        release.set()
        with pytest.raises(
            RoleConflictError, match="another edit of the roles is running"
        ) as caught:
            await save_task

        error = caught.value
        assert error.beanie_code == "role_conflict"
        assert "Wait a moment" in (error.beanie_hint or "")
        assert isinstance(error.__cause__, DuplicateKeyError)

        stored = await PausingRoleRecord.find_one({"name": "editor"})
        assert stored is not None
        assert stored.rights == [Right.READ.value]
        assert stored.description == "From create_role"

        # Guard was released cleanly, so a subsequent save_role succeeds.
        await saving.save_role(
            Role(
                name="editor",
                rights=frozenset({Right.READ, Right.EDIT}),
                description="Updated after retry",
            )
        )
        updated = await PausingRoleRecord.find_one({"name": "editor"})
        assert updated is not None
        assert updated.rights == sorted([Right.READ.value, Right.EDIT.value])
        assert updated.description == "Updated after retry"


async def test_create_role_save_role_delete_role_documented_lifecycle() -> (
    None
):
    auth = make_auth()
    async with init(*auth.models):
        member = await register_member(auth, "support")
        await auth.create_role(
            Role(name="support", rights=frozenset({Right.READ}))
        )
        assert auth.can(member, Right.READ)
        assert not auth.can(member, Right.EDIT)

        await auth.save_role(
            Role(name="support", rights=frozenset({Right.READ, Right.EDIT}))
        )
        assert auth.can(member, Right.READ)
        assert auth.can(member, Right.EDIT)

        await auth.delete_role("support")
        assert not auth.can(member, Right.READ)
        assert not auth.can(member, Right.EDIT)
