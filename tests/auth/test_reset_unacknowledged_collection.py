"""`Auth.reset_password` needs a collection that answers a write: with w=0 it
is refused before the password is hashed, and nothing is written."""

import pytest
from pymongo import AsyncMongoClient

from beanie.auth import (
    Auth,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    Secrets,
    User,
)
from beanie.exceptions import UsageError
from tests.support.database import init, init_on, server_dsn

pytestmark = pytest.mark.feature

PASSWORD = "the first password 1"
SECRET = "a secret of more than thirty-two bytes"


class Account(User):
    class Settings:
        name = "reset_accounts"


class CountingHasher(PasswordHasher):
    """A real hasher that counts its calls."""

    def __init__(self) -> None:
        super().__init__(scrypt_n=2**12)
        self.calls = 0

    def hash(self, password: str) -> str:
        self.calls += 1
        return super().hash(password)


def new_auth(
    user_model: type[User], hasher: PasswordHasher
) -> tuple[Auth, list]:
    links: list[str] = []
    auth = Auth(
        user_model=user_model,
        hasher=hasher,
        secrets=Secrets(current=SECRET),
        links=LinkSettings(
            on_reset_requested=lambda user, link: links.append(link)
        ),
        mfa=MFARealm.disabled(),
    )
    return auth, links


async def registered(auth: Auth, links: list) -> tuple[User, str]:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    await auth.request_reset("ann@example.com")
    return user, links[-1]


async def row_of(model: type[User], user: User) -> dict:
    return await model.get_pymongo_collection().find_one({"_id": user.id})


async def test_a_collection_that_does_not_answer_is_refused_before_the_hash():
    hasher = CountingHasher()
    auth, links = new_auth(Account, hasher)
    async with init(*auth.models) as database:
        user, link = await registered(auth, links)
        before = await row_of(Account, user)
        hashed = hasher.calls
        async with AsyncMongoClient(server_dsn(), w=0) as unacknowledged:
            await init_on(unacknowledged[database.name], *auth.models)

            with pytest.raises(UsageError, match="acknowledged write concern"):
                await auth.reset_password(link, "the new password 2")

            after = await row_of(Account, user)

        assert hasher.calls == hashed
        assert after == before
