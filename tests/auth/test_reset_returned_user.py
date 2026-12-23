"""`Auth.reset_password` returns the user as written: the new hash and a clean
saved state, and with `use_revision` the revision of the stored row."""

import pytest

from beanie.auth import (
    Auth,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    Secrets,
    User,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "the first password 1"
SECRET = "a secret of more than thirty-two bytes"


class Account(User):
    class Settings:
        name = "reset_returned_accounts"
        use_state_management = True


class RevisedAccount(User):
    class Settings:
        name = "reset_returned_revised_accounts"
        use_revision = True


def new_auth(user_model: type[User]) -> tuple[Auth, list]:
    links: list[str] = []
    auth = Auth(
        user_model=user_model,
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        links=LinkSettings(
            on_reset_requested=lambda user, link: links.append(link)
        ),
        mfa=MFARealm.disabled(),
    )
    return auth, links


async def test_the_returned_user_has_the_new_hash_and_a_clean_state():
    auth, links = new_auth(Account)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        old_hash = (await Account.get(user.id)).password_hash
        await auth.request_reset("ann@example.com")

        returned = await auth.reset_password(links[-1], "the new password 2")

        stored = await Account.get(user.id)
        assert returned is not None
        assert returned.password_hash == stored.password_hash
        assert returned.password_hash != old_hash
        assert returned.beanie_state.is_changed is False


async def test_the_returned_user_has_the_revision_of_the_stored_row():
    auth, links = new_auth(RevisedAccount)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        loaded = await RevisedAccount.get(user.id)
        before = loaded.beanie_state.revision_id
        await auth.request_reset("ann@example.com")

        returned = await auth.reset_password(links[-1], "the new password 2")

        stored = await RevisedAccount.get(user.id)
        assert returned is not None
        assert before is not None
        assert stored.beanie_state.revision_id != before
        assert (
            returned.beanie_state.revision_id
            == stored.beanie_state.revision_id
        )
        assert returned.password_hash == stored.password_hash
