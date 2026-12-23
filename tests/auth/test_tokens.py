"""Token issuance, lookup, expiry, logout, revocation, refresh, and password change."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    AccessRefresh,
    Auth,
    Bearer,
    Hooks,
    Identifier,
    Identifiers,
    Issued,
    LoginRefused,
    MFARealm,
    PasswordHasher,
    Session,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.exceptions import (
    AuthSetupError,
    InitError,
    TokenReusedError,
    WeakPasswordError,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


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
    hooks: Hooks | None = None,
    tokens: TokenSettings | None = None,
) -> Auth:
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        hooks=hooks,
        tokens=tokens
        or TokenSettings(
            policies={
                "web": Session(
                    idle=timedelta(hours=2), absolute=timedelta(days=1)
                ),
                "script": Bearer(ttl=None),
                "short": Bearer(ttl=timedelta(hours=1)),
                "mobile": AccessRefresh(
                    access_ttl=timedelta(minutes=15),
                    refresh_ttl=timedelta(days=30),
                ),
            }
        ),
        mfa=MFARealm.disabled(),
    )


@pytest.fixture
async def auth(clock: Clock):
    instance = make_auth(clock)
    async with init(*instance.models):
        yield instance


@pytest.fixture
async def ann(auth: Auth) -> Account:
    return await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )


@pytest.fixture
async def bob(auth: Auth) -> Account:
    return await auth.register(
        identifiers={"email": "bob@example.com"}, password=PASSWORD
    )


async def test_a_session_is_issued_with_its_times(
    auth: Auth, ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    assert issued.kind == "session"
    assert issued.token.startswith("bns_")
    assert issued.expires_at == clock.now + timedelta(hours=2)
    assert issued.refresh_token is None


async def test_only_the_hash_is_stored(auth: Auth, ann: Account) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    rows = await AccountToken.find_all().to_list()
    assert len(rows) == 1
    row = rows[0]
    assert issued.token not in row.model_dump_json()
    assert row.secret_hash != issued.token
    assert row.hint == issued.token[-4:]
    assert row.user_id == ann.id
    assert row.kind == "session"
    assert row.policy == "web"


async def test_login_sets_last_login_and_runs_the_hook(clock: Clock) -> None:
    seen: list[User] = []
    auth = make_auth(clock, hooks=Hooks(on_login=seen.append))
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        assert user.last_login is None
        await auth.login(user, policy="web")
        stored_user = await Account.get(user.id)
        assert stored_user is not None
        assert stored_user.last_login is not None
        assert stored_user.last_login.replace(tzinfo=UTC) == clock.now
        assert [u.id for u in seen] == [user.id]


async def test_login_records_where_it_came_from(
    auth: Auth, ann: Account
) -> None:
    await auth.login(
        ann, policy="web", user_agent="Firefox", address="10.0.0.1"
    )
    row = await AccountToken.find_one()
    assert row is not None
    assert (row.user_agent, row.address) == ("Firefox", "10.0.0.1")


async def test_an_inactive_user_gets_no_token(
    auth: Auth, ann: Account
) -> None:
    await ann.set({Account.is_active: False})
    assert await auth.login(ann, policy="web") == LoginRefused()
    assert await AccountToken.find_all().count() == 0


async def test_an_unknown_policy_is_a_mistake(
    auth: Auth, ann: Account
) -> None:
    with pytest.raises(AuthSetupError, match="nope"):
        await auth.login(ann, policy="nope")


async def test_a_bearer_token_without_an_end(auth: Auth, ann: Account) -> None:
    issued = await auth.login(ann, policy="script", name="backup job")
    assert isinstance(issued, Issued)
    assert issued.kind == "api"
    assert issued.token.startswith("bna_")
    assert issued.expires_at is None
    row = await AccountToken.find_one()
    assert row is not None
    assert row.name == "backup job"
    assert row.expires_at is None


async def test_a_bearer_token_with_an_end(
    auth: Auth, ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="short")
    assert isinstance(issued, Issued)
    assert issued.expires_at == clock.now + timedelta(hours=1)


async def test_access_and_refresh_are_issued_as_a_pair(
    auth: Auth, ann: Account, clock: Clock
) -> None:
    limit = TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ})
    issued = await auth.login(ann, policy="mobile", limit=limit)
    assert isinstance(issued, Issued)
    assert issued.kind == "access"
    assert issued.token.startswith("bnt_")
    assert issued.refresh_token is not None
    assert issued.refresh_token.startswith("bnr_")
    assert issued.expires_at == clock.now + timedelta(minutes=15)
    assert issued.refresh_expires_at == clock.now + timedelta(days=30)
    rows = {row.kind: row for row in await AccountToken.find_all().to_list()}
    assert rows["access"].family == rows["refresh"].family
    assert rows["access"].limit == limit.wire()
    assert rows["refresh"].limit == limit.wire()


async def test_lookup_finds_a_valid_token(auth: Auth, ann: Account) -> None:
    issued = await auth.login(ann, policy="script")
    assert isinstance(issued, Issued)
    found = await auth.lookup(issued.token)
    assert found is not None
    assert found.user_id == ann.id


@pytest.mark.parametrize("secret", ["", "garbage", "bns_" + "x" * 40])
async def test_lookup_of_an_unknown_secret(
    auth: Auth, ann: Account, secret: str
) -> None:
    assert await auth.lookup(secret) is None


async def test_lookup_can_ask_for_kinds(auth: Auth, ann: Account) -> None:
    issued = await auth.login(ann, policy="script")
    assert isinstance(issued, Issued)
    assert await auth.lookup(issued.token, kinds=("api",)) is not None
    assert await auth.lookup(issued.token, kinds=("session",)) is None


async def test_an_expired_token_is_not_found(
    auth: Auth, ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="short")
    assert isinstance(issued, Issued)
    clock.advance(minutes=59)
    assert await auth.lookup(issued.token) is not None
    clock.advance(minutes=2)
    assert await auth.lookup(issued.token) is None


async def test_a_token_without_an_end_stays(
    auth: Auth, ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="script")
    assert isinstance(issued, Issued)
    clock.advance(days=3650)
    assert await auth.lookup(issued.token) is not None


async def test_logout_ends_the_token(auth: Auth, ann: Account) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    assert await auth.logout(issued.token) is True
    assert await auth.lookup(issued.token) is None
    assert await auth.logout(issued.token) is False


async def test_logout_of_an_unknown_secret(auth: Auth) -> None:
    assert await auth.logout("bns_nothing") is False


async def test_revoke_all_ends_every_token_of_one_user(
    auth: Auth, ann: Account, bob: Account
) -> None:
    mine = [await auth.login(ann, policy="web") for _ in range(2)]
    theirs = await auth.login(bob, policy="web")
    assert isinstance(theirs, Issued)
    assert await auth.revoke_all(ann) == 2
    for issued in mine:
        assert isinstance(issued, Issued)
        assert await auth.lookup(issued.token) is None
    assert await auth.lookup(theirs.token) is not None


async def test_revoke_all_can_name_kinds(auth: Auth, ann: Account) -> None:
    web = await auth.login(ann, policy="web")
    script = await auth.login(ann, policy="script")
    assert isinstance(web, Issued)
    assert isinstance(script, Issued)
    assert await auth.revoke_all(ann, kinds=("session",)) == 1
    assert await auth.lookup(web.token) is None
    assert await auth.lookup(script.token) is not None


async def test_tokens_lists_the_active_ones_of_a_user(
    auth: Auth, ann: Account, bob: Account, clock: Clock
) -> None:
    await auth.login(ann, policy="script", name="one")
    await auth.login(ann, policy="short")
    ended = await auth.login(ann, policy="web")
    assert isinstance(ended, Issued)
    await auth.logout(ended.token)
    await auth.login(bob, policy="script")
    clock.advance(hours=2)
    names = sorted((row.name or "") for row in await auth.tokens(ann))
    assert names == ["one"]


async def test_refresh_gives_a_new_pair(
    auth: Auth, ann: Account, clock: Clock
) -> None:
    limit = TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ})
    first = await auth.login(ann, policy="mobile", limit=limit)
    assert isinstance(first, Issued)
    assert first.refresh_token is not None
    clock.advance(minutes=20)
    second = await auth.refresh(first.refresh_token)
    assert isinstance(second, Issued)
    assert second.token != first.token
    assert second.refresh_token != first.refresh_token
    assert second.expires_at == clock.now + timedelta(minutes=15)
    assert second.refresh_expires_at == clock.now + timedelta(days=30)
    row = await auth.lookup(second.token)
    first_refresh_row = await auth.lookup(first.refresh_token)
    assert row is not None
    assert first_refresh_row is not None
    assert row.limit == limit.wire()
    assert row.family == first_refresh_row.family


async def test_the_old_access_token_stops_with_a_refresh(
    auth: Auth, ann: Account
) -> None:
    first = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert first.refresh_token is not None
    await auth.refresh(first.refresh_token)
    assert await auth.lookup(first.token) is None


async def test_using_a_refresh_token_twice_ends_the_whole_family(
    auth: Auth, ann: Account
) -> None:
    first = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert first.refresh_token is not None
    second = await auth.refresh(first.refresh_token)
    assert isinstance(second, Issued)
    assert second.refresh_token is not None
    with pytest.raises(TokenReusedError, match="used refresh token"):
        await auth.refresh(first.refresh_token)
    assert await auth.lookup(second.token) is None
    assert await auth.lookup(second.refresh_token) is None


async def test_another_family_is_not_touched_by_a_reuse(
    auth: Auth, ann: Account
) -> None:
    first = await auth.login(ann, policy="mobile")
    other = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert isinstance(other, Issued)
    assert first.refresh_token is not None
    assert other.refresh_token is not None
    await auth.refresh(first.refresh_token)
    with pytest.raises(TokenReusedError, match="used refresh token"):
        await auth.refresh(first.refresh_token)
    assert await auth.lookup(other.token) is not None
    assert await auth.lookup(other.refresh_token) is not None


@pytest.mark.parametrize("secret", ["", "garbage", "bnr_" + "x" * 40])
async def test_refresh_with_an_unknown_token(auth: Auth, secret: str) -> None:
    assert await auth.refresh(secret) is None


async def test_refresh_with_an_access_token_is_refused(
    auth: Auth, ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert await auth.refresh(issued.token) is None


async def test_an_expired_refresh_token_is_refused(
    auth: Auth, ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    clock.advance(days=31)
    assert await auth.refresh(issued.refresh_token) is None


async def test_a_revoked_refresh_token_is_refused(
    auth: Auth, ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    await auth.logout(issued.refresh_token)
    assert await auth.refresh(issued.refresh_token) is None


async def test_refresh_of_an_inactive_user_is_refused(
    auth: Auth, ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    await ann.set({Account.is_active: False})
    assert await auth.refresh(issued.refresh_token) is None


async def test_two_refreshes_at_once_let_one_through(
    auth: Auth, ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    results = await asyncio.gather(
        auth.refresh(issued.refresh_token),
        auth.refresh(issued.refresh_token),
        return_exceptions=True,
    )
    assert sum(isinstance(r, TokenReusedError) for r in results) == 1


async def test_set_password_ends_sessions_and_refresh_but_not_api_tokens(
    auth: Auth, ann: Account
) -> None:
    web = await auth.login(ann, policy="web")
    mobile = await auth.login(ann, policy="mobile")
    script = await auth.login(ann, policy="script")
    assert isinstance(web, Issued)
    assert isinstance(mobile, Issued)
    assert isinstance(script, Issued)
    assert mobile.refresh_token is not None
    await auth.set_password(ann, "another long password")
    assert await auth.lookup(web.token) is None
    assert await auth.lookup(mobile.token) is None
    assert await auth.lookup(mobile.refresh_token) is None
    assert await auth.lookup(script.token) is not None
    assert await auth.authenticate("ann@example.com", PASSWORD) is None
    assert (
        await auth.authenticate("ann@example.com", "another long password")
        is not None
    )


async def test_set_password_checks_the_policy(
    auth: Auth, ann: Account
) -> None:
    with pytest.raises(WeakPasswordError, match="at least"):
        await auth.set_password(ann, "short")


async def test_the_prefix_of_a_kind_can_be_chosen(clock: Clock) -> None:
    auth = make_auth(
        clock,
        tokens=TokenSettings(
            prefixes={"api": "bmcp_"}, policies={"script": Bearer(ttl=None)}
        ),
    )
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        issued = await auth.login(user, policy="script", name="laptop")
        assert isinstance(issued, Issued)
        assert issued.token.startswith("bmcp_")
        row = await auth.lookup(issued.token)
        assert row is not None
        assert row.kind == "api"
        assert await auth.lookup("bna_" + issued.token[5:]) is None


def test_an_unknown_kind_in_prefixes_is_refused() -> None:
    with pytest.raises(InitError, match="kind"):
        Auth(
            user_model=Account,
            identifier_model=AccountIdentifier,
            token_model=AccountToken,
            tokens=TokenSettings(prefixes={"cookie": "x_"}),
            mfa=MFARealm.disabled(),
        )


async def test_one_api_token_can_end_earlier_than_the_policy(
    auth: Auth, clock: Clock
) -> None:
    user = await auth.register(
        identifiers={"email": "bob@example.com"}, password=PASSWORD
    )
    ends = clock.now + timedelta(days=3)
    issued = await auth.login(user, policy="script", expires_at=ends)
    assert isinstance(issued, Issued)
    assert issued.expires_at == ends
    assert await auth.lookup(issued.token) is not None
    clock.advance(days=4)
    assert await auth.lookup(issued.token) is None


async def test_an_expiry_never_goes_past_the_policy(
    auth: Auth, clock: Clock
) -> None:
    user = await auth.register(
        identifiers={"email": "cy@example.com"}, password=PASSWORD
    )
    far = clock.now + timedelta(days=30)
    issued = await auth.login(user, policy="short", expires_at=far)
    assert isinstance(issued, Issued)
    assert issued.expires_at == clock.now + timedelta(hours=1)


async def test_logout_with_a_refresh_token_ends_the_access_token_too(
    auth: Auth, ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    assert await auth.logout(issued.refresh_token) is True
    assert await auth.lookup(issued.token) is None
    assert await auth.lookup(issued.refresh_token) is None


async def test_logout_with_an_access_token_ends_the_refresh_token_too(
    auth: Auth, ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    assert await auth.logout(issued.token) is True
    assert await auth.refresh(issued.refresh_token) is None
    assert await auth.lookup(issued.refresh_token) is None


async def test_logout_leaves_another_login_alone(
    auth: Auth, ann: Account
) -> None:
    first = await auth.login(ann, policy="mobile")
    other = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert isinstance(other, Issued)
    assert other.refresh_token is not None
    await auth.logout(first.token)
    assert await auth.lookup(other.token) is not None
    assert await auth.lookup(other.refresh_token) is not None


async def test_logout_after_a_refresh_ends_the_new_pair_only_by_family(
    auth: Auth, ann: Account
) -> None:
    first = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert first.refresh_token is not None
    second = await auth.refresh(first.refresh_token)
    assert isinstance(second, Issued)
    assert second.refresh_token is not None
    assert await auth.logout(second.token) is True
    assert await auth.lookup(second.refresh_token) is None


async def test_a_used_refresh_token_is_not_listed_as_active(
    auth: Auth, ann: Account
) -> None:
    first = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert first.refresh_token is not None
    second = await auth.refresh(first.refresh_token)
    assert isinstance(second, Issued)
    assert second.refresh_token is not None
    listed = {row.hint for row in await auth.tokens(ann)}
    assert first.refresh_token[-4:] not in listed
    assert second.refresh_token[-4:] in listed
    assert second.token[-4:] in listed


async def test_the_repr_of_an_issued_pair_has_no_secret(
    auth: Auth, ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    for text in (repr(issued), str(issued), f"{issued}"):
        assert issued.token not in text
        assert issued.refresh_token not in text
    assert "expires_at" in repr(issued)
