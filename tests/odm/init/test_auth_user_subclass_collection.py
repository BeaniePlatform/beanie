"""A User subclass without an explicit Settings.name gets its own default
collection name so init(*auth.models) works without colliding with auth_users
(row 1094 A)."""

import pytest

from beanie.auth import Auth, MFARealm, PasswordHasher, User
from tests.support.database import init

pytestmark = pytest.mark.feature


class Account(User):
    tier: str = "free"


class RevisedAccount(User):
    tier: str = "pro"

    class Settings:
        use_revision = True


class NamedAccount(User):
    tier: str = "enterprise"

    class Settings:
        name = "custom_named_accounts"


class ProAccount(Account):
    seats: int = 5


async def test_user_subclass_without_settings_name_works_with_init_auth_models():
    auth = Auth(
        user_model=Account, hasher=PasswordHasher(), mfa=MFARealm.disabled()
    )
    async with init(*auth.models, RevisedAccount, NamedAccount):
        assert User.beanie_model.collection_name == "auth_users"
        assert Account.beanie_model.collection_name != "auth_users"
        assert Account.beanie_model.collection_name == "Account"
        assert RevisedAccount.beanie_model.collection_name == "RevisedAccount"
        assert RevisedAccount.beanie_model.settings.use_revision is True
        assert (
            NamedAccount.beanie_model.collection_name
            == "custom_named_accounts"
        )

        created = await auth.register(
            identifiers={"email": "alice@example.com"},
            password="a strong password 1",
        )
        assert isinstance(created, Account)
        assert created.tier == "free"
        assert await Account.get_pymongo_collection().count_documents({}) == 1
        assert await User.get_pymongo_collection().count_documents({}) == 0


async def test_grandchild_of_user_gets_its_own_default_collection_name():
    auth = Auth(
        user_model=ProAccount, hasher=PasswordHasher(), mfa=MFARealm.disabled()
    )
    async with init(*auth.models):
        assert User.beanie_model.collection_name == "auth_users"
        assert Account.beanie_model.collection_name == "Account"
        assert ProAccount.beanie_model.collection_name == "ProAccount"
