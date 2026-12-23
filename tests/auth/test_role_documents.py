"""Database-backed roles: save, delete, cache TTL refresh, and concurrent edit guards."""

import asyncio
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta

import pytest

from beanie._rights import Right
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Save,
    SaveChanges,
    Update,
    before_event,
)
from beanie.auth import (
    Auth,
    Identifier,
    Identifiers,
    Issued,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RightsSettings,
    Role,
    Session,
    StoredRole,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import (
    AuthSetupError,
    RoleConflictError,
    RoleDefinitionError,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
PASSWORD = "a long enough password"

HOLD: ContextVar[tuple[asyncio.Event, asyncio.Event] | None] = ContextVar(
    "hold", default=None
)


async def _pause_if_held() -> None:
    held = HOLD.get()
    if held is not None:
        reached, release = held
        reached.set()
        await release.wait()


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class AccountRole(StoredRole):
    class Settings:
        indexes = StoredRole.Settings.indexes

    @before_event(Insert, Replace, Save, SaveChanges, Update, Delete)
    async def pause_when_held(self) -> None:
        await _pause_if_held()


class CachedAccountRole(StoredRole):
    class Settings(StoredRole.Settings):
        use_cache = True
        cache_expiration_time = timedelta(minutes=5)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


def make_auth(
    clock: Clock,
    *,
    role_model: type[StoredRole] = AccountRole,
    roles_ttl: timedelta | None = None,
) -> Auth[Account]:
    rights_kwargs: dict[str, object] = {
        "role_model": role_model,
        "roles": [Role(name="viewer", rights={Right.READ})],
    }
    if roles_ttl is not None:
        rights_kwargs["roles_ttl"] = roles_ttl
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        rights=RightsSettings(**rights_kwargs),
        tokens=TokenSettings(policies={"web": Session()}),
        mfa=MFARealm.disabled(),
    )


async def register_user(auth: Auth[Account], *roles: str) -> Account:
    return await auth.register(
        identifiers={"email": "ann@example.com"},
        password=PASSWORD,
        roles=list(roles),
    )


def test_models_lists_the_role_document(clock: Clock) -> None:
    assert make_auth(clock).models[-1] is AccountRole


async def test_a_saved_role_works_at_once(clock: Clock) -> None:
    auth = make_auth(clock)
    async with init(*auth.models):
        ann = await register_user(auth, "editor")
        assert not auth.can(ann, Right.EDIT)
        await auth.save_role(Role(name="editor", rights={Right.EDIT}))
        assert auth.can(ann, Right.EDIT)


async def test_a_database_role_beats_a_role_in_code(clock: Clock) -> None:
    auth = make_auth(clock)
    async with init(*auth.models):
        ann = await register_user(auth, "viewer")
        assert auth.can(ann, Right.READ)
        await auth.save_role(Role(name="viewer", rights={Right.QUERY}))
        assert not auth.can(ann, Right.READ)
        assert auth.can(ann, Right.QUERY)


async def test_saving_a_role_twice_keeps_one_document(clock: Clock) -> None:
    auth = make_auth(clock)
    async with init(*auth.models):
        await auth.save_role(Role(name="editor", rights={Right.READ}))
        await auth.save_role(Role(name="editor", rights={Right.EDIT}))
        assert await AccountRole.find_all().count() == 1


async def test_a_deleted_role_goes_back_to_the_code(clock: Clock) -> None:
    auth = make_auth(clock)
    async with init(*auth.models):
        ann = await register_user(auth, "viewer")
        await auth.save_role(Role(name="viewer", rights={Right.QUERY}))
        await auth.delete_role("viewer")
        assert auth.can(ann, Right.READ)
        assert not auth.can(ann, Right.QUERY)


async def test_deleting_a_role_finds_its_committed_replacement(
    clock: Clock,
) -> None:
    auth = make_auth(clock, role_model=CachedAccountRole)
    async with init(*auth.models):
        await auth.save_role(Role(name="reader", rights={Right.READ}))
        assert await CachedAccountRole.find_one({"name": "reader"}) is not None

        collection = CachedAccountRole.get_pymongo_collection()
        await collection.delete_one({"name": "reader"})
        await collection.insert_one(
            {"name": "reader", "rights": [], "updated_at": clock.now}
        )

        await auth.delete_role("reader")

        assert await collection.find_one({"name": "reader"}) is None


async def test_a_change_made_elsewhere_is_seen_after_the_ttl(
    clock: Clock,
) -> None:
    auth = make_auth(clock, roles_ttl=timedelta(seconds=30))
    async with init(*auth.models):
        ann = await register_user(auth, "editor")
        session = await auth.login(ann, policy="web")
        assert isinstance(session, Issued)
        request = RequestInfo(cookies={auth.cookie_name: session.token})
        assert (await auth.identify(request)).principal is not None
        assert not auth.can(ann, Right.EDIT)

        await AccountRole(
            name="editor", rights=[Right.EDIT.value], updated_at=clock.now
        ).insert()
        clock.advance(seconds=10)
        await auth.identify(request)
        assert not auth.can(ann, Right.EDIT)
        clock.advance(seconds=30)
        await auth.identify(request)
        assert auth.can(ann, Right.EDIT)


async def test_an_edit_from_a_host_with_a_slower_clock_is_seen_after_the_ttl(
    clock: Clock,
) -> None:
    auth = make_auth(clock, roles_ttl=timedelta(seconds=30))
    async with init(*auth.models):
        ann = await register_user(auth, "editor")
        session = await auth.login(ann, policy="web")
        assert isinstance(session, Issued)
        request = RequestInfo(cookies={auth.cookie_name: session.token})
        await auth.save_role(Role(name="editor", rights={Right.READ}))
        clock.advance(seconds=10)
        await auth.save_role(Role(name="auditor", rights={Right.HISTORY}))
        assert not auth.can(ann, Right.EDIT)
        clock.advance(seconds=100)
        stored = await AccountRole.find_one({"name": "editor"})
        assert stored is not None
        stored.rights = [Right.EDIT.value]
        stored.updated_at = clock.now - timedelta(hours=1)
        await stored.save()
        clock.advance(seconds=31)
        await auth.identify(request)
        assert auth.can(ann, Right.EDIT)


async def test_an_edit_that_keeps_the_stamp_is_seen_after_the_ttl(
    clock: Clock,
) -> None:
    auth = make_auth(clock, roles_ttl=timedelta(seconds=30))
    async with init(*auth.models):
        ann = await register_user(auth, "editor")
        session = await auth.login(ann, policy="web")
        assert isinstance(session, Issued)
        request = RequestInfo(cookies={auth.cookie_name: session.token})
        await auth.save_role(Role(name="editor", rights={Right.READ}))
        stored = await AccountRole.find_one({"name": "editor"})
        assert stored is not None
        stored.rights = [Right.EDIT.value]
        await stored.save()
        clock.advance(seconds=31)
        await auth.identify(request)
        assert auth.can(ann, Right.EDIT)


async def test_a_role_removed_elsewhere_is_seen_after_the_ttl(
    clock: Clock,
) -> None:
    auth = make_auth(clock, roles_ttl=timedelta(seconds=30))
    async with init(*auth.models):
        ann = await register_user(auth, "editor")
        session = await auth.login(ann, policy="web")
        assert isinstance(session, Issued)
        request = RequestInfo(cookies={auth.cookie_name: session.token})
        await auth.save_role(Role(name="editor", rights={Right.EDIT}))
        assert auth.can(ann, Right.EDIT)
        await AccountRole.find_all().delete()
        clock.advance(seconds=31)
        await auth.identify(request)
        assert not auth.can(ann, Right.EDIT)


async def test_load_roles_reads_the_database(clock: Clock) -> None:
    auth = make_auth(clock)
    async with init(*auth.models):
        ann = await register_user(auth, "editor")
        await AccountRole(name="editor", rights=[Right.EDIT.value]).insert()
        await auth.load_roles()
        assert auth.can(ann, Right.EDIT)


async def test_save_role_needs_a_role_model(clock: Clock) -> None:
    auth = Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        clock=clock,
        mfa=MFARealm.disabled(),
    )
    async with init(*auth.models):
        with pytest.raises(AuthSetupError, match="role_model"):
            await auth.save_role(Role(name="x"))
        await auth.load_roles()


def test_a_role_model_and_an_own_authorizer_do_not_mix() -> None:
    class CustomAuthorizer:
        def can(
            self, subject: object, right: object, obj: object = None
        ) -> bool:
            return True

        def is_administrator(self, subject: object) -> bool:
            return False

    with pytest.raises(AuthSetupError, match="authorizer"):
        Auth(
            user_model=Account,
            authorizer=CustomAuthorizer(),
            rights=RightsSettings(role_model=AccountRole),
            mfa=MFARealm.disabled(),
        )


async def test_overlapping_role_edits_one_wins_and_the_other_gets_a_conflict(
    clock: Clock,
) -> None:
    first = make_auth(clock)
    second = make_auth(clock)
    async with init(*first.models):
        await first.save_role(Role(name="a", rights={Right.READ}))
        await first.save_role(Role(name="b", rights={Right.QUERY}))
        reached, release = asyncio.Event(), asyncio.Event()

        async def slow_edit() -> None:
            HOLD.set((reached, release))
            await first.save_role(
                Role(name="a", rights={Right.READ, Right.EDIT})
            )

        task = asyncio.create_task(slow_edit())
        await reached.wait()
        with pytest.raises(
            RoleConflictError, match="another edit of the roles is running"
        ) as caught:
            await second.save_role(
                Role(name="b", rights={Right.QUERY, Right.EXPORT})
            )
        assert isinstance(caught.value, RoleDefinitionError)
        assert caught.value.beanie_code == "role_conflict"
        assert "Wait a moment" in (caught.value.beanie_hint or "")
        release.set()
        await task

        fresh = make_auth(clock)
        await fresh.load_roles()
        stored = {r.name: r for r in await AccountRole.find_all().to_list()}
        assert stored["a"].rights == [Right.READ.value, Right.EDIT.value]
        assert stored["b"].rights == [Right.QUERY.value]


async def test_a_conflicting_save_during_a_delete_raises_conflict(
    clock: Clock,
) -> None:
    first = make_auth(clock)
    second = make_auth(clock)
    async with init(*first.models):
        await first.save_role(Role(name="a", rights={Right.READ}))
        await first.save_role(Role(name="b", rights={Right.QUERY}))
        reached, release = asyncio.Event(), asyncio.Event()

        async def slow_delete() -> None:
            HOLD.set((reached, release))
            await first.delete_role("b")

        task = asyncio.create_task(slow_delete())
        await reached.wait()
        with pytest.raises(
            RoleConflictError, match="another edit of the roles is running"
        ):
            await second.save_role(Role(name="c", rights={Right.EXPORT}))
        release.set()
        await task
        fresh = make_auth(clock)
        await fresh.load_roles()
        names = {r.name for r in await AccountRole.find_all().to_list()}
        assert names == {"a"}


async def test_an_expired_edit_guard_can_be_taken_over_and_late_release_keeps_new_guard(
    clock: Clock,
) -> None:
    slow = make_auth(clock)
    next_editor = make_auth(clock)
    third = make_auth(clock)
    async with init(*slow.models):
        await slow.save_role(Role(name="a", rights={Right.READ}))
        slow_reached, slow_release = asyncio.Event(), asyncio.Event()
        next_reached, next_release = asyncio.Event(), asyncio.Event()

        async def run_slow() -> None:
            HOLD.set((slow_reached, slow_release))
            await slow.save_role(
                Role(name="a", rights={Right.READ, Right.QUERY})
            )

        async def run_next() -> None:
            HOLD.set((next_reached, next_release))
            await next_editor.save_role(
                Role(name="a", rights={Right.READ, Right.EXPORT})
            )

        slow_task = asyncio.create_task(run_slow())
        await slow_reached.wait()
        with pytest.raises(
            RoleConflictError, match="another edit of the roles is running"
        ):
            await third.save_role(
                Role(name="a", rights={Right.READ, Right.EDIT})
            )

        clock.advance(minutes=5)
        next_task = asyncio.create_task(run_next())
        await next_reached.wait()

        # Slow editor finishes late; its guard release must not free next_editor's guard.
        slow_release.set()
        await slow_task
        with pytest.raises(
            RoleConflictError, match="another edit of the roles is running"
        ):
            await third.save_role(
                Role(name="a", rights={Right.READ, Right.EDIT})
            )

        next_release.set()
        await next_task
        await third.save_role(Role(name="a", rights={Right.READ, Right.EDIT}))
        stored = await AccountRole.find_one(AccountRole.name == "a")
        assert stored is not None
        assert stored.rights == [Right.READ.value, Right.EDIT.value]
