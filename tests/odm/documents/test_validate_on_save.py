"""`validate_on_save = True`: the document is validated again right before
`insert()`, `save()`, `replace()` and `save_changes()`; a bad value raises
Pydantic's `ValidationError` and writes nothing; validation does not change
what is stored (rows RV1, RV6, RV7). Kept proofs of the prune list are named
in the tests."""

import pytest
from bson import ObjectId
from pydantic import BaseModel, Field, ValidationError

from beanie import Document
from beanie.actions import ValidateOnSave, after_event
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Account(Document):
    age: int
    credits: int
    related: BeanieObjectId = Field(default_factory=BeanieObjectId)

    @after_event(ValidateOnSave)
    def add_one_credit(self):
        self.credits += 1

    class Settings:
        validate_on_save = True
        use_state_management = True


class Ledger(Document):
    entries: int = 0

    class Settings:
        use_revision = True
        validate_on_save = True


class Vault(Document):
    entries: int = 0
    secret: str = Field(default="", exclude=True)

    class Settings:
        validate_on_save = True


class VaultPart(BaseModel):
    shown: int = 0
    hidden: str = Field(default="default", exclude=True)


class Safe(Document):
    entries: int = 0
    secret: str = Field(default="default", exclude=True)
    inner: VaultPart = VaultPart()


class Address(BaseModel):
    street: str
    floor: int = 0


class Parcel(Document):
    address: Address

    class Settings:
        validate_on_save = True


@pytest.fixture
async def database():
    async with init(Account, Ledger, Vault, Safe, Parcel) as database:
        yield database


async def test_replace_validates_the_document(database):
    account = Account(age=1, credits=2)
    await account.insert()
    account.age = "wrong_value"

    with pytest.raises(ValidationError):
        await account.replace()


async def test_save_changes_validates_the_document(database):
    account = Account(age=1, credits=2)
    await account.insert()
    account.age = "wrong_value"

    with pytest.raises(ValidationError):
        await account.save_changes()


async def test_save_validates_the_document(database):
    account = await Account(age=1, credits=2).insert()
    account.age = "wrong_value"

    with pytest.raises(ValidationError):
        await account.save()

    stored = await Account.get_pymongo_collection().find_one(
        {"_id": account.id}
    )
    assert stored["age"] == 1


async def test_save_validates_a_nested_model_changed_after_construction(
    database,
):
    parcel = await Parcel(address=Address(street="Main")).insert()
    parcel.address.floor = "wrong_value"

    with pytest.raises(ValidationError):
        await parcel.save()

    stored = await Parcel.get_pymongo_collection().find_one({"_id": parcel.id})
    assert stored["address"]["floor"] == 0


async def test_insert_validates_a_nested_model_changed_after_construction(
    database,
):
    parcel = Parcel(address=Address(street="Main"))
    parcel.address.floor = "wrong_value"

    with pytest.raises(ValidationError):
        await parcel.insert()

    assert await Parcel.get_pymongo_collection().count_documents({}) == 0


async def test_validate_on_save_keep_the_id_type(database):
    class UpdateModel(BaseModel):
        age: int | None = None
        related: BeanieObjectId | None = None

    account = Account(age=1, credits=2)
    await account.insert()
    update = UpdateModel(related=BeanieObjectId())
    account = account.model_copy(update=update.model_dump(exclude_unset=True))
    account.credits = 1000

    await account.save()

    stored = await Account.get_pymongo_collection().find_one(
        {"_id": account.id}
    )
    assert isinstance(stored["related"], ObjectId)
    reloaded = await Account.get(account.id)
    assert isinstance(reloaded.related, BeanieObjectId)


async def test_validate_on_save_action(database):
    account = Account(age=1, credits=2)

    await account.insert()

    assert account.credits == 3


async def test_skip_actions_leaves_the_named_validator_out(database):
    account = Account(age=1, credits=2)

    await account.insert(skip_actions=["add_one_credit"])

    # With the validator the value would be 3.
    assert (account.age, account.credits) == (1, 2)


async def test_save_of_a_revision_model_with_validate_on_save(database):
    first = await Ledger(entries=1).insert()
    loaded = await Ledger.get(first.id)
    loaded.entries = 2

    await loaded.save()

    assert (await Ledger.get(first.id)).entries == 2


async def test_replace_of_a_revision_model_with_validate_on_save(database):
    first = await Ledger(entries=1).insert()
    loaded = await Ledger.get(first.id)
    loaded.entries = 3

    await loaded.replace()

    assert (await Ledger.get(first.id)).entries == 3


async def test_a_field_with_exclude_survives_validate_on_save(database):
    vault = Vault(entries=1, secret="keep")

    await vault.validate_self()
    assert vault.secret == "keep"
    await vault.insert()

    assert vault.secret == "keep"


async def test_an_excluded_field_is_not_stored(database):
    safe = await Safe(
        entries=1, secret="mine", inner=VaultPart(shown=1, hidden="mine")
    ).insert()

    stored = await Safe.get_pymongo_collection().find_one({"_id": safe.id})

    assert "secret" not in stored
    assert "hidden" not in stored["inner"]
