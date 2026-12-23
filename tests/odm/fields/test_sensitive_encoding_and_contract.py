"""docs/odm/sensitive.md: plain storage encoding of `Sensitive[T]`, stored
BSON/Python types round-trip wrapped, field plans see through the wrapper, and
the mask / Frame contracts."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from beanie import Document
from beanie._odm.fields.sensitive_value import MASK, Sensitive
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import NestingTooDeepError
from beanie.fields import PydanticObjectId
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.contract


class CardPart(BaseModel):
    number: str


class CustomerAccount(Document):
    name: str = ""
    email: Sensitive[str]
    age: Sensitive[int] | None = None
    cards: Sensitive[list[CardPart]] | None = None
    card: Sensitive[CardPart] | None = None
    notes: list[Sensitive[str]] = []

    class Settings:
        use_state_management = True


class VaultInnerPart(BaseModel):
    note: str
    amount: Decimal


class TypedVault(Document):
    oid: Sensitive[PydanticObjectId]
    uid: Sensitive[UUID]
    when: Sensitive[datetime]
    money: Sensitive[Decimal]
    maybe: Sensitive[Decimal | None]
    nested: Sensitive[VaultInnerPart]
    many: Sensitive[list[Decimal]]


def make_account(**data: Any) -> CustomerAccount:
    return CustomerAccount.model_validate(data)


# encoder without database ----------------------------------------------------


def test_a_wrapper_is_encoded_as_its_value():
    assert (
        Encoder().encode(Sensitive[str]("ann@example.com"))
        == "ann@example.com"
    )


def test_a_wrapped_model_and_list_are_encoded_below_the_wrapper():
    assert Encoder().encode(Sensitive[CardPart](CardPart(number="4111"))) == {
        "number": "4111"
    }
    wrapped = Sensitive[list[CardPart]]([CardPart(number="4111")])
    assert Encoder().encode(wrapped) == [{"number": "4111"}]


async def test_a_document_dump_holds_plain_values():
    async with init(CustomerAccount):
        account = make_account(
            email="ann@example.com",
            age=40,
            cards=[{"number": "4111"}],
            card={"number": "4222"},
            notes=["alpha", "beta"],
        )
        row = Encoder.dump(account)
        assert row["email"] == "ann@example.com"
        assert row["age"] == 40
        assert row["cards"] == [{"number": "4111"}]
        assert row["card"] == {"number": "4222"}
        assert row["notes"] == ["alpha", "beta"]


async def test_a_none_in_an_optional_wrapper_is_none():
    async with init(CustomerAccount):
        row = Encoder.dump(make_account(email="ann@example.com"))
        assert row["age"] is None
        omitted = Encoder.dump(
            make_account(email="ann@example.com"), keep_nulls=False
        )
        assert "age" not in omitted


def test_a_wrapper_in_a_wrapper_in_a_wrapper_is_unwrapped_to_the_end():
    value: Any = "secret"
    for _ in range(3):
        value = Sensitive._make(value)
    assert Encoder().encode(value) == "secret"


def test_wrappers_nested_too_deep_end_with_the_depth_error():
    value: Any = "secret"
    for _ in range(950):
        value = Sensitive._make(value)
    with pytest.raises(NestingTooDeepError) as caught:
        Encoder().encode(value)
    assert "nested too deep to encode" in str(caught.value)
    assert "Break the cycle" in caught.value.beanie_hint


# real database encoding, queries, and state ----------------------------------


async def test_insert_writes_the_plain_value():
    async with init(CustomerAccount):
        account = make_account(
            email="ann@example.com", cards=[{"number": "4111"}]
        )
        await account.insert()
        stored = await CustomerAccount.get_pymongo_collection().find_one()
        assert stored is not None
        assert stored["email"] == "ann@example.com"
        assert stored["cards"] == [{"number": "4111"}]


async def test_a_read_gives_the_wrapper():
    async with init(CustomerAccount):
        await make_account(
            email="ann@example.com", cards=[{"number": "4111"}]
        ).insert()
        found = await CustomerAccount.find_one()
        assert found is not None
        assert isinstance(found.email, Sensitive)
        assert repr(found.email) == f"Sensitive('{MASK}')"
        assert found.email.reveal() == "ann@example.com"
        assert found.cards is not None
        assert found.cards.reveal()[0].number == "4111"


async def test_a_query_takes_a_plain_value_and_a_wrapper():
    async with init(CustomerAccount):
        await make_account(email="ann@example.com").insert()
        await make_account(email="bob@example.com").insert()
        by_plain = await CustomerAccount.find(
            CustomerAccount.email == "ann@example.com"
        ).to_list()
        assert len(by_plain) == 1
        by_wrapper = await CustomerAccount.find(
            CustomerAccount.email == Sensitive[str]("bob@example.com")
        ).to_list()
        assert [item.email.reveal() for item in by_wrapper] == [
            "bob@example.com"
        ]
        by_dict = await CustomerAccount.find_one(
            {"email": Sensitive[str]("ann@example.com")}
        )
        assert by_dict is not None
        assert by_dict.email.reveal() == "ann@example.com"


async def test_a_path_below_a_wrapped_model_is_queried():
    async with init(CustomerAccount):
        await make_account(
            email="ann@example.com", card={"number": "4111"}
        ).insert()
        card: Any = CustomerAccount.card
        found = await CustomerAccount.find(card.number == "4111").to_list()
        assert len(found) == 1


async def test_set_and_update_take_a_wrapper():
    async with init(CustomerAccount):
        account = await make_account(email="ann@example.com", age=1).insert()
        await account.set(
            {CustomerAccount.email: Sensitive[str]("bob@example.com")}
        )
        await CustomerAccount.find_one(
            CustomerAccount.id == account.id
        ).update({"$set": {"age": Sensitive[int](7)}})
        stored = await CustomerAccount.get_pymongo_collection().find_one()
        assert stored is not None
        assert stored["email"] == "bob@example.com"
        assert stored["age"] == 7


async def test_save_replace_and_insert_many():
    async with init(CustomerAccount):
        account = make_account(email="ann@example.com")
        await account.save()
        account.email = Sensitive[str]("bob@example.com")
        await account.replace()
        stored = await CustomerAccount.get_pymongo_collection().find_one()
        assert stored is not None
        assert stored["email"] == "bob@example.com"
        await CustomerAccount.insert_many(
            [
                make_account(email="cara@example.com"),
                make_account(email="dan@example.com"),
            ]
        )
        assert (
            await CustomerAccount.get_pymongo_collection().count_documents({})
            == 3
        )


async def test_a_change_of_the_field_is_seen_by_the_state():
    async with init(CustomerAccount):
        account = await make_account(
            email="ann@example.com", cards=[{"number": "4111"}]
        ).insert()
        assert not account.beanie_state.is_changed
        account.email = Sensitive[str]("bob@example.com")
        assert account.beanie_state.is_changed
        assert account.beanie_state.changes() == {"email": "bob@example.com"}


async def test_save_changes_writes_only_the_changed_wrapped_field():
    async with init(CustomerAccount):
        account = await make_account(email="ann@example.com", age=1).insert()
        account.age = Sensitive[int](2)
        await account.save_changes()
        stored = await CustomerAccount.get_pymongo_collection().find_one()
        assert stored is not None
        assert stored["age"] == 2
        assert stored["email"] == "ann@example.com"
        assert not account.beanie_state.is_changed


async def test_an_equal_new_wrapper_is_not_a_change():
    async with init(CustomerAccount):
        account = await make_account(email="ann@example.com").insert()
        account.email = Sensitive[str]("ann@example.com")
        assert not account.beanie_state.is_changed


async def test_a_change_inside_a_wrapped_model_is_seen():
    async with init(CustomerAccount):
        account = await make_account(
            email="ann@example.com", card={"number": "4111"}
        ).insert()
        assert account.card is not None
        account.card = Sensitive[CardPart](CardPart(number="4222"))
        assert account.beanie_state.is_changed
        await account.save_changes()
        stored = await CustomerAccount.get_pymongo_collection().find_one()
        assert stored is not None
        assert stored["card"] == {"number": "4222"}


@pytest.mark.parametrize("value", ["", "x" * 50])
async def test_the_round_trip_keeps_the_value(value: str):
    async with init(CustomerAccount):
        await make_account(email=value).insert()
        found = await CustomerAccount.find_one()
        assert found is not None
        assert found.email.reveal() == value


# stored types round-trip wrapped ---------------------------------------------


async def test_every_stored_type_reads_back_wrapped():
    async with init(TypedVault):
        oid, uid = PydanticObjectId(), uuid4()
        when = datetime(2026, 1, 2, 3, 4, 5)
        saved = await TypedVault.model_validate(
            {
                "oid": oid,
                "uid": uid,
                "when": when,
                "money": Decimal("1.25"),
                "maybe": None,
                "nested": {"note": "memo", "amount": Decimal("2.50")},
                "many": [Decimal("3.5"), Decimal("4.5")],
            }
        ).insert()

        for found in (
            await TypedVault.get(saved.id),
            await TypedVault.find_one(TypedVault.id == saved.id),
            (await TypedVault.find(TypedVault.id == saved.id).to_list())[0],
        ):
            assert found is not None
            assert found.oid.reveal() == oid
            assert found.uid.reveal() == uid
            assert found.when.reveal() == when
            assert found.money.reveal() == Decimal("1.25")
            assert isinstance(found.money.reveal(), Decimal)
            assert found.maybe.reveal() is None
            assert found.nested.reveal().amount == Decimal("2.50")
            assert isinstance(found.nested.reveal().amount, Decimal)
            assert found.many.reveal() == [Decimal("3.5"), Decimal("4.5")]
            assert all(
                isinstance(item, Decimal) for item in found.many.reveal()
            )


# field plan sees through the wrapper -----------------------------------------


async def test_a_path_below_a_wrapped_model_is_a_field_path():
    async with init(CustomerAccount):
        card: Any = CustomerAccount.card
        assert str(card.number) == "card.number"


async def test_a_path_below_a_wrapped_list_of_models_is_a_field_path():
    async with init(CustomerAccount):
        cards: Any = CustomerAccount.cards
        assert str(cards.number) == "cards.number"


# mask and Frame contracts ----------------------------------------------------


def test_the_text_of_the_mask_is_refused_as_an_input():
    with pytest.raises(ValidationError) as raised:
        make_account(email=MASK)
    assert "mask" in str(raised.value)


def test_a_masked_json_dump_cannot_be_validated_back():
    account = make_account(email="ann@example.com")
    with pytest.raises(ValidationError) as raised:
        CustomerAccount.model_validate_json(account.model_dump_json())
    assert "mask" in str(raised.value)


async def test_frame_does_not_hide_a_sensitive_field():
    async with init(CustomerAccount):
        await make_account(name="Ann", email="ann@example.com").insert()
        rows = await Frame(CustomerAccount).to_list()
        assert rows[0]["email"] == "ann@example.com"
