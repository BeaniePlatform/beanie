"""Multi-collection write recovery: failed registration write or login hook leaves no residue."""

import pytest

from beanie.actions import Insert, before_event
from beanie.auth import (
    Auth,
    Bearer,
    Hooks,
    Identifier,
    Identifiers,
    MFARealm,
    PasswordHasher,
    Session,
    Token,
    TokenSettings,
    User,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
HOOK = {"calls": 0, "fail_on": 0}


class Down(Exception):
    """A failure that is no duplicate key: the network, the server."""


class Account(User):
    pass


class GuardedIdentifier(Identifier):
    @before_event(Insert)
    def fail_when_told(self) -> None:
        HOOK["calls"] += 1
        if HOOK["calls"] == HOOK["fail_on"]:
            raise Down("the network went")


class AccountToken(Token):
    pass


@pytest.fixture(autouse=True)
def clean_hook():
    HOOK.update(calls=0, fail_on=0)
    yield
    HOOK.update(calls=0, fail_on=0)


def make_auth(*, hooks: Hooks | None = None) -> Auth[Account]:
    return Auth(
        user_model=Account,
        identifier_model=GuardedIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email(), Identifiers.username()],
        hooks=hooks,
        tokens=TokenSettings(policies={"web": Session(), "script": Bearer()}),
        mfa=MFARealm.disabled(),
    )


async def test_a_failed_identifier_write_leaves_no_user_and_no_name() -> None:
    auth = make_auth()
    async with init(*auth.models):
        HOOK["fail_on"] = 2

        with pytest.raises(Down):
            await auth.register(
                identifiers={"email": "ann@example.com", "username": "ann"},
                password=PASSWORD,
            )

        assert await Account.find_all().count() == 0
        assert await GuardedIdentifier.find_all().count() == 0

        HOOK["fail_on"] = 0
        again = await auth.register(
            identifiers={"email": "ann@example.com", "username": "ann"},
            password=PASSWORD,
        )
        assert again.id is not None


async def test_a_failed_on_registered_hook_keeps_the_user() -> None:
    def hook(user: User) -> None:
        raise Down("the mail server is down")

    auth = make_auth(hooks=Hooks(on_registered=hook))
    async with init(*auth.models):
        with pytest.raises(Down):
            await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )

        assert await Account.find_all().count() == 1
        assert await GuardedIdentifier.find_all().count() == 1


async def test_a_login_hook_that_fails_leaves_no_live_token() -> None:
    def hook(user: User) -> None:
        raise Down("the hook broke")

    auth = make_auth(hooks=Hooks(on_login=hook))
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )

        with pytest.raises(Down):
            await auth.login(user, policy="web")

        assert await auth.tokens(user) == []
