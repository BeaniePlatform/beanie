"""A Decimal anywhere in a model is stored as Decimal128 and read back as a
Decimal, on every read path; a validator of the user and a union with a
member that takes any value see the stored value as it is; an extra key of a
model that allows extras is read like a declared field."""

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Annotated, Any, Literal

import bson
import pytest
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from beanie import Document
from beanie.fields import DecimalAnnotation, Sensitive
from tests.support.database import init

pytestmark = pytest.mark.feature

STORED = bson.Decimal128("1.5")

# types seen by a validator of the user, filled by the validators below
seen: list[type] = []


class PricePart(BaseModel):
    amount: Decimal


class Priced(Document):
    name: str
    amount: Decimal
    maybe: Decimal | None = None
    history: list[Decimal] = []
    price: PricePart | None = None


class AmountView(BaseModel):
    amount: Decimal


class Wide(Document):
    """Every spelling of a Decimal field, read from one stored row."""

    plain: Decimal
    marked: Sensitive[Decimal]
    limited: Annotated[Decimal, Field(max_digits=5, decimal_places=2)]
    annotated: DecimalAnnotation
    by_key: dict[str, Decimal] = {}
    unique: set[Decimal] = set()
    unions: Decimal | int | None = None

    class Settings:
        use_cache = True
        use_state_management = True


class WideView(BaseModel):
    plain: Decimal
    by_key: dict[str, Decimal]


def look_and_convert(value: Any) -> Any:
    seen.append(type(value))
    return value.to_decimal() if isinstance(value, bson.Decimal128) else value


class OwnValidator(Document):
    """A validator of the user that takes the Decimal128 itself."""

    amount: Annotated[Decimal, BeforeValidator(look_and_convert)]


class Guarded(Document):
    """A model validator of the user sees the stored values: the annotated
    field as stored, the plain field converted."""

    annotated: DecimalAnnotation
    plain: Decimal

    @model_validator(mode="before")
    @classmethod
    def look(cls, data: Any) -> Any:
        seen.append(type(data["annotated"]))
        return data


class Unions(Document):
    with_int: Decimal | int
    with_str: str | Decimal | None = None
    in_list: list[Decimal] | None = None
    list_or_text: list[Decimal] | str = "none"
    nested: list[Decimal | int] = []
    either: PricePart | list[Decimal] | None = None
    anything: Decimal | Any = None


class Node(BaseModel):
    price: Decimal
    child: "Node | None" = None


class Cat(BaseModel):
    kind: Literal["cat"] = "cat"
    weight: Decimal


class Dog(BaseModel):
    kind: Literal["dog"] = "dog"
    weight: Decimal
    tags: list[Decimal] = []


class Shapes(Document):
    tree: Node
    pet: Annotated[Cat | Dog, Field(discriminator="kind")]
    pets: list[Cat | Dog] = []
    maybe_pet: Cat | Dog | None = None
    pair: tuple[Decimal, Decimal]
    mixed: tuple[Cat, Decimal, str]
    names: dict[str, list[Decimal]] = {}


class AliasedAlpha(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    kind: Literal["a"] = Field("a", alias="k")
    value: Decimal


class AliasedBeta(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    kind: Literal["b"] = Field("b", alias="k")
    value: int


class AliasedPet(Document):
    pet: Annotated[AliasedAlpha | AliasedBeta, Field(discriminator="kind")]


class LooseExtras(Document):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, Decimal]
    name: str = ""
    price: Decimal = Decimal(0)


class ExtrasPart(BaseModel):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, Decimal]
    label: str = ""


class PartHolder(Document):
    part: ExtrasPart = ExtrasPart()
    parts: list[ExtrasPart] = []


class NullableExtras(Document):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, Decimal | None]


class UntypedExtras(Document):
    model_config = ConfigDict(extra="allow")


class DeclaredAndExtras(Document):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, Decimal]
    anything: Any = None
    text: str = ""


def make_priced(name: str = "a", amount: str = "1.50") -> Priced:
    return Priced(
        name=name,
        amount=Decimal(amount),
        maybe=Decimal("2.25"),
        history=[Decimal("0.10"), Decimal("0.20")],
        price=PricePart(amount=Decimal("3.75")),
    )


def make_wide() -> Wide:
    return Wide(
        plain=Decimal("1.1"),
        marked=Decimal("2.2"),
        limited=Decimal("3.33"),
        annotated=Decimal("4.4"),
        by_key={"x": Decimal("5.5")},
        unique={Decimal("6.6")},
    )


@pytest.fixture
async def priced() -> AsyncIterator[None]:
    async with init(Priced):
        yield


@pytest.fixture
async def wide() -> AsyncIterator[None]:
    async with init(Wide):
        yield


async def test_insert_and_get_read_back_decimals(priced: None):
    doc = await make_priced().insert()
    found = await Priced.get(doc.id)
    assert found.amount == Decimal("1.50")
    assert str(found.amount) == "1.50"
    assert isinstance(found.amount, Decimal)
    assert found.maybe == Decimal("2.25")
    assert found.history == [Decimal("0.10"), Decimal("0.20")]
    assert all(isinstance(h, Decimal) for h in found.history)
    assert found.price.amount == Decimal("3.75")
    assert isinstance(found.price.amount, Decimal)


async def test_the_stored_form_is_decimal128(priced: None):
    await make_priced().insert()
    raw = await Priced.beanie_model.pymongo_collection().find_one({})
    assert isinstance(raw["amount"], bson.Decimal128)
    assert isinstance(raw["maybe"], bson.Decimal128)
    assert all(isinstance(h, bson.Decimal128) for h in raw["history"])
    assert isinstance(raw["price"]["amount"], bson.Decimal128)


async def test_find_and_to_list_read_back_decimals(priced: None):
    await make_priced("a", "1.50").insert()
    await make_priced("b", "2.50").insert()
    found = await Priced.find().sort("name").to_list()
    assert [d.amount for d in found] == [Decimal("1.50"), Decimal("2.50")]
    one = await Priced.find_one(Priced.name == "b")
    assert one.amount == Decimal("2.50")


async def test_save_and_update_write_decimal128(priced: None):
    doc = await make_priced().insert()
    doc.amount = Decimal("9.99")
    await doc.save()
    assert (await Priced.get(doc.id)).amount == Decimal("9.99")
    await doc.set({Priced.amount: Decimal("4.20")})
    assert (await Priced.get(doc.id)).amount == Decimal("4.20")
    await Priced.find_one(Priced.name == "a").update(
        {"$set": {"amount": Decimal("5.55")}}
    )
    assert (await Priced.get(doc.id)).amount == Decimal("5.55")


async def test_comparisons_use_decimal128(priced: None):
    await make_priced("a", "1.50").insert()
    await make_priced("b", "2.50").insert()
    assert await Priced.find(Priced.amount == Decimal("1.50")).count() == 1
    assert await Priced.find(Priced.amount > Decimal("2.00")).count() == 1
    found = await Priced.find(Priced.amount >= Decimal("1.50")).to_list()
    assert len(found) == 2


async def test_aggregation_and_a_projection_read_decimals(priced: None):
    await make_priced("a", "1.50").insert()
    await make_priced("b", "2.50").insert()
    out = await Priced.aggregate(
        [{"$sort": {"name": 1}}, {"$project": {"amount": 1, "_id": 0}}]
    ).to_list()
    assert [Decimal(str(r["amount"])) for r in out] == [
        Decimal("1.50"),
        Decimal("2.50"),
    ]
    projected = await Priced.find().sort("name").project(AmountView).to_list()
    assert projected[0].amount == Decimal("1.50")


async def test_a_frame_with_a_model_reads_decimals(priced: None):
    await make_priced("a", "1.50").insert()
    found = await Priced.find().frame(AmountView).to_list()
    assert found[0].amount == Decimal("1.50")


async def test_every_spelling_reads_the_same(wide: None):
    doc = await make_wide().insert()
    for found in (
        await Wide.get(doc.id),
        await Wide.find_one(Wide.plain == Decimal("1.1")),
        (await Wide.find().to_list())[0],
    ):
        assert found.plain == Decimal("1.1")
        assert found.marked == Decimal("2.2")
        assert found.limited == Decimal("3.33")
        assert found.annotated == Decimal("4.4")
        assert found.by_key == {"x": Decimal("5.5")}
        assert found.unique == {Decimal("6.6")}
        assert isinstance(found.marked, Sensitive)
        for value in (found.plain, found.marked.reveal(), found.annotated):
            assert isinstance(value, Decimal)


async def test_cached_reads_do_not_change_the_cache(wide: None):
    doc = await make_wide().insert()
    first = await Wide.find_one(Wide.id == doc.id)
    second = await Wide.find_one(Wide.id == doc.id)
    assert first.plain == second.plain == Decimal("1.1")


async def test_state_management_sees_no_change_after_a_read(wide: None):
    doc = await make_wide().insert()
    found = await Wide.get(doc.id)
    assert found.beanie_state.changes() == {}
    found.plain = Decimal("7.7")
    assert found.beanie_state.changes() == {"plain": Decimal("7.7")}
    await found.save_changes()
    assert (await Wide.get(doc.id)).plain == Decimal("7.7")


async def test_a_projection_model_reads_decimals(wide: None):
    await make_wide().insert()
    rows = await Wide.find().project(WideView).to_list()
    assert rows[0].plain == Decimal("1.1")
    assert rows[0].by_key == {"x": Decimal("5.5")}


async def test_inspecting_the_collection_reports_no_decimal_error(wide: None):
    await make_wide().insert()
    result = await Wide.beanie_model.inspect_collection()
    assert result.errors == []


async def test_a_validator_of_the_user_still_sees_the_stored_value():
    async with init(OwnValidator):
        doc = await OwnValidator(amount=Decimal("1")).insert()
        raw = await OwnValidator.beanie_model.pymongo_collection().find_one({})
        assert isinstance(raw["amount"], bson.Decimal128)
        seen.clear()
        assert (await OwnValidator.get(doc.id)).amount == Decimal("1")
        assert seen == [bson.Decimal128]


async def test_a_model_validator_still_sees_the_annotated_value_as_stored():
    async with init(Guarded):
        doc = await Guarded(
            annotated=Decimal("1"), plain=Decimal("2")
        ).insert()
        seen.clear()
        found = await Guarded.get(doc.id)
        assert seen == [bson.Decimal128]
        assert (found.annotated, found.plain) == (Decimal("1"), Decimal("2"))


async def test_unions_with_a_decimal_read_back_decimals():
    async with init(Unions):
        doc = await Unions(
            with_int=Decimal("1.5"),
            with_str=Decimal("2.5"),
            in_list=[Decimal("3.5")],
            list_or_text=[Decimal("4.5")],
            nested=[Decimal("5.5"), 6],
            either=[Decimal("7.5")],
            anything=Decimal("8.5"),
        ).insert()
        found = await Unions.get(doc.id)
        assert found.with_int == Decimal("1.5")
        assert isinstance(found.with_int, Decimal)
        assert isinstance(found.with_str, Decimal)
        assert found.in_list == [Decimal("3.5")]
        assert found.list_or_text == [Decimal("4.5")]
        assert found.nested == [Decimal("5.5"), 6]
        assert found.either == [Decimal("7.5")]


async def test_other_members_of_a_union_still_read_as_stored():
    async with init(Unions):
        doc = await Unions(
            with_int=7, with_str="text", list_or_text="plain", nested=[1, 2]
        ).insert()
        found = await Unions.get(doc.id)
        assert (found.with_int, found.with_str) == (7, "text")
        assert type(found.with_int) is int
        assert found.list_or_text == "plain"


async def test_recursion_unions_and_tuples_read_back_decimals():
    async with init(Shapes):
        doc = await Shapes(
            tree=Node(price=Decimal("1"), child=Node(price=Decimal("2"))),
            pet=Dog(weight=Decimal("3"), tags=[Decimal("3.5")]),
            pets=[Cat(weight=Decimal("4")), Dog(weight=Decimal("5"))],
            maybe_pet=Cat(weight=Decimal("6")),
            pair=(Decimal("7"), Decimal("8")),
            mixed=(Cat(weight=Decimal("9")), Decimal("10"), "x"),
            names={"a": [Decimal("11")]},
        ).insert()
        found = await Shapes.get(doc.id)
        assert found.tree.child.price == Decimal("2")
        assert found.pet.weight == Decimal("3")
        assert found.pet.tags == [Decimal("3.5")]
        assert [p.weight for p in found.pets] == [Decimal("4"), Decimal("5")]
        assert found.maybe_pet.weight == Decimal("6")
        assert found.pair == (Decimal("7"), Decimal("8"))
        assert found.mixed[0].weight == Decimal("9")
        assert found.mixed[1] == Decimal("10")
        assert found.names == {"a": [Decimal("11")]}


async def test_an_aliased_discriminator_reads_the_decimal_member_back():
    async with init(AliasedPet):
        doc = await AliasedPet(pet=AliasedAlpha(value=Decimal("1.5"))).insert()
        found = await AliasedPet.find_one(AliasedPet.id == doc.id)
        assert isinstance(found.pet, AliasedAlpha)
        assert found.pet.value == Decimal("1.5")


async def test_the_other_member_of_an_aliased_discriminator_reads_back_too():
    async with init(AliasedPet):
        doc = await AliasedPet(pet=AliasedBeta(value=3)).insert()
        found = await AliasedPet.find_one(AliasedPet.id == doc.id)
        assert found.pet == AliasedBeta(value=3)


async def test_a_decimal128_under_an_extra_key_is_a_decimal():
    async with init(LooseExtras):
        collection = LooseExtras.beanie_model.pymongo_collection()
        await collection.insert_one(
            {"name": "a", "price": STORED, "extra_price": STORED}
        )
        found = await LooseExtras.find_one()
        assert found.extra_price == Decimal("1.5")
        assert type(found.extra_price) is Decimal
        assert found.price == Decimal("1.5")


async def test_every_read_path_gives_a_decimal_for_an_extra_key():
    async with init(LooseExtras):
        collection = LooseExtras.beanie_model.pymongo_collection()
        inserted = await collection.insert_one({"extra_price": STORED})
        by_id = await LooseExtras.get(inserted.inserted_id)
        listed = (await LooseExtras.find().to_list())[0]
        assert type(by_id.extra_price) is Decimal
        assert type(listed.extra_price) is Decimal


async def test_a_nested_model_with_extras_reads_decimals():
    async with init(PartHolder):
        await PartHolder.beanie_model.pymongo_collection().insert_one(
            {
                "part": {"label": "a", "k": STORED},
                "parts": [
                    {"label": "b", "k": STORED},
                    {"label": "c", "k": STORED},
                ],
            }
        )
        found = await PartHolder.find_one()
        assert found.part.k == Decimal("1.5")
        assert [p.k for p in found.parts] == [Decimal("1.5")] * 2


async def test_an_optional_decimal_extra_reads_a_decimal_or_none():
    async with init(NullableExtras):
        await NullableExtras.beanie_model.pymongo_collection().insert_one(
            {"a": STORED, "b": None}
        )
        found = await NullableExtras.find_one()
        assert found.a == Decimal("1.5")
        assert found.b is None


async def test_an_untyped_extra_keeps_what_was_stored():
    async with init(UntypedExtras):
        await UntypedExtras.beanie_model.pymongo_collection().insert_one(
            {"a": STORED}
        )
        found = await UntypedExtras.find_one()
        assert found.a == STORED


async def test_a_decimal_extra_is_written_back_as_decimal128():
    async with init(LooseExtras):
        collection = LooseExtras.beanie_model.pymongo_collection()
        inserted = await collection.insert_one({"extra_price": STORED})
        found = await LooseExtras.get(inserted.inserted_id)
        found.extra_price = Decimal("2.5")
        await found.save()
        raw = await collection.find_one({"_id": inserted.inserted_id})
        assert raw["extra_price"] == bson.Decimal128("2.5")


async def test_a_declared_field_is_not_an_extra():
    """A Decimal128 under a declared field that is not a Decimal stays as it
    was stored; only the keys nobody declared are the extras."""
    async with init(DeclaredAndExtras):
        await DeclaredAndExtras.beanie_model.pymongo_collection().insert_one(
            {"anything": STORED, "other_price": STORED}
        )
        found = await DeclaredAndExtras.find_one()
        assert found.anything == STORED
        assert type(found.anything) is bson.Decimal128
        assert found.other_price == Decimal("1.5")
