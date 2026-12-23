"""A projection model that reads a field from `AliasChoices(...)` or from an
`AliasPath(...)` is given the rows' keys under every name it reads, so a row
stored under the second choice is read as pydantic reads it (a Decimal stored
as Decimal128 included)."""

from decimal import Decimal

import pytest
from bson import Decimal128
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field
from pymongo import monitoring

from beanie import Document
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


class Account(Document):
    owner: str = "x"


class ByChoice(BaseModel):
    price: Decimal = Field(validation_alias=AliasChoices("a", "b"))


class ByCount(BaseModel):
    count: int = Field(validation_alias=AliasChoices("first", "second"))


class ByPath(BaseModel):
    count: int = Field(validation_alias=AliasPath("box", "count"))


class ByText(BaseModel):
    price: Decimal = Field(validation_alias="a")


@pytest.fixture
async def collection():
    async with init(Account):
        yield Account.get_pymongo_collection()


async def read(collection, projection, row):
    await collection.delete_many({})
    await collection.insert_one(row)
    return await Account.find_one({}).project(projection)


@pytest.mark.parametrize("key", ["a", "b"])
async def test_a_decimal_stored_under_any_choice_is_read(collection, key):
    result = await read(collection, ByChoice, {key: Decimal128("1.5")})

    assert result.price == Decimal("1.5")


@pytest.mark.parametrize("key", ["first", "second"])
async def test_an_int_stored_under_any_choice_is_read(collection, key):
    result = await read(collection, ByCount, {key: 7})

    assert result.count == 7


async def test_an_int_under_a_path_is_read(collection):
    result = await read(collection, ByPath, {"box": {"count": 4}})

    assert result.count == 4


async def test_a_decimal_under_a_text_alias_is_read(collection):
    result = await read(collection, ByText, {"a": Decimal128("3.5")})

    assert result.price == Decimal("3.5")


class ByPathDecimal(BaseModel):
    price: Decimal = Field(validation_alias=AliasPath("box", "price"))


class ByChoiceOrPath(BaseModel):
    price: Decimal = Field(
        validation_alias=AliasChoices("a", AliasPath("box", "price"))
    )


async def test_a_decimal_under_a_path_is_converted(collection):
    result = await read(
        collection, ByPathDecimal, {"box": {"price": Decimal128("2.5")}}
    )

    assert result.price == Decimal("2.5")


async def test_a_decimal_under_a_path_of_a_choice_is_converted(collection):
    path = await read(
        collection, ByChoiceOrPath, {"box": {"price": Decimal128("2.5")}}
    )
    name = await read(collection, ByChoiceOrPath, {"a": Decimal128("3.5")})

    assert path.price == Decimal("2.5")
    assert name.price == Decimal("3.5")


class ByNameOrChoice(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    count: int = Field(validation_alias=AliasChoices("first", "second"))


class ByNameOrPath(BaseModel):
    model_config = ConfigDict(validate_by_name=True)

    count: int = Field(validation_alias=AliasPath("box", "count"))


@pytest.mark.parametrize("key", ["count", "first", "second"])
async def test_a_model_that_reads_by_name_gets_the_name_and_the_choices(
    collection, key
):
    result = await read(collection, ByNameOrChoice, {key: 7})

    assert result.count == 7


@pytest.mark.parametrize("row", [{"count": 4}, {"box": {"count": 4}}])
async def test_validate_by_name_gets_the_name_and_the_path(collection, row):
    result = await read(collection, ByNameOrPath, row)

    assert result.count == 4


class FindLog(monitoring.CommandListener):
    """A real command listener of the driver: the projection of the reads."""

    def __init__(self) -> None:
        self.projections: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "find":
            self.projections.append(dict(event.command.get("projection", {})))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


class PathOnly(BaseModel):
    count: int = Field(default=0, validation_alias=AliasPath("p", "q"))


class ChoicesOnly(BaseModel):
    count: int = Field(default=0, validation_alias=AliasChoices("a", "b"))


class TextOnly(BaseModel):
    count: int = Field(default=0, validation_alias="a")


class ChoiceAndPath(BaseModel):
    count: int = Field(
        default=0, validation_alias=AliasChoices("a", AliasPath("x", "y"), "b")
    )


@pytest.mark.parametrize(
    "model, keys",
    [
        (PathOnly, {"p"}),
        (ChoiceAndPath, {"a", "x", "b"}),
        (ChoicesOnly, {"a", "b"}),
        (TextOnly, {"a"}),
    ],
    ids=["path", "choices and path", "choices", "text"],
)
async def test_the_projection_asks_for_the_first_step_of_a_path_only(
    model, keys
):
    log = FindLog()
    async with scratch_database(listeners=[log]) as database:
        await init_on(database, Account)
        await Account(owner="x").insert()
        log.projections.clear()

        await Account.find_one({}).project(model)

        assert set(log.projections[-1]) - {"_id"} == keys


class Money(BaseModel):
    amount: Decimal


class OneStep(BaseModel):
    price: Decimal = Field(validation_alias=AliasPath("p"))


class ListStep(BaseModel):
    price: Decimal = Field(validation_alias=AliasPath("arr", 0))


class ChoiceListStep(BaseModel):
    price: Decimal = Field(
        validation_alias=AliasChoices("a", AliasPath("arr", 1))
    )


class ManyUnderOne(BaseModel):
    prices: list[Decimal] = Field(validation_alias=AliasPath("p"))


class ModelUnderOne(BaseModel):
    money: Money = Field(validation_alias=AliasPath("p"))


@pytest.mark.parametrize(
    "model, row, check",
    [
        (
            OneStep,
            {"p": Decimal128("1.5")},
            lambda r: r.price == Decimal("1.5"),
        ),
        (
            ListStep,
            {"arr": [Decimal128("2.5"), Decimal128("9")]},
            lambda r: r.price == Decimal("2.5"),
        ),
        (
            ChoiceListStep,
            {"arr": [Decimal128("2.5"), Decimal128("3.5")]},
            lambda r: r.price == Decimal("3.5"),
        ),
        (
            ManyUnderOne,
            {"p": [Decimal128("1"), Decimal128("2")]},
            lambda r: r.prices == [Decimal("1"), Decimal("2")],
        ),
        (
            ModelUnderOne,
            {"p": {"amount": Decimal128("4.5")}},
            lambda r: r.money.amount == Decimal("4.5"),
        ),
    ],
    ids=["one step", "list index", "choice with list index", "list", "model"],
)
async def test_a_decimal_under_a_short_or_indexed_path_is_converted(
    collection, model, row, check
):
    result = await read(collection, model, row)

    assert check(result)
