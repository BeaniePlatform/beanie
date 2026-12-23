"""`changes()` and `previous_changes()` give the values of the fields, the
Python objects the page shows (`Decimal("2")`, the enum member, the UUID), not
the forms MongoDB stores them in. The names stay the stored names."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

import pytest
from bson import Decimal128
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class PricePart(BaseModel):
    amount: Decimal = Decimal("1")
    color: Color = Color.RED


class Product(Document):
    amount: Decimal = Decimal("1")
    opened: datetime = datetime(2020, 1, 1)
    color: Color = Color.RED
    code: UUID = UUID(int=1)
    owner: PydanticObjectId | None = None
    tags: set[str] = Field(default_factory=set)
    label: str = Field("plain", alias="storedLabel")
    price: PricePart = Field(default_factory=PricePart)
    prices: list[Decimal] = Field(default_factory=list)
    codes: dict[str, UUID] = Field(default_factory=dict)

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class Weight(BaseModel):
    kilos: Decimal = Decimal("1")


class Crate(Document):
    weights: dict[str, Weight] = Field(default_factory=dict)
    rows: list[Weight] = Field(default_factory=list)
    counts: dict[int, Decimal] = Field(default_factory=dict)
    tags: set[str] = Field(default_factory=set)
    marks: list[str] = Field(default_factory=list)

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Product, Crate) as database:
        yield database


def edit_everything(product: Product, owner: PydanticObjectId) -> None:
    product.amount = Decimal("2")
    product.opened = datetime(2021, 1, 1)
    product.color = Color.BLUE
    product.code = UUID(int=2)
    product.owner = owner
    product.tags = {"a"}


async def test_changes_are_the_values_of_the_fields(database):
    product = await Product().insert()
    owner = PydanticObjectId()
    edit_everything(product, owner)

    changes = product.beanie_state.changes()

    assert changes == {
        "amount": Decimal("2"),
        "opened": datetime(2021, 1, 1),
        "color": Color.BLUE,
        "code": UUID(int=2),
        "owner": owner,
        "tags": {"a"},
    }
    assert type(changes["amount"]) is Decimal
    assert changes["color"] is Color.BLUE
    assert type(changes["code"]) is UUID
    assert type(changes["owner"]) is PydanticObjectId
    assert type(changes["tags"]) is set


async def test_previous_changes_are_the_values_of_the_fields(database):
    product = await Product().insert()
    owner = PydanticObjectId()
    edit_everything(product, owner)
    await product.save_changes()

    previous = product.beanie_state.previous_changes()

    assert previous == {
        "amount": Decimal("2"),
        "opened": datetime(2021, 1, 1),
        "color": Color.BLUE,
        "code": UUID(int=2),
        "owner": owner,
        "tags": {"a"},
    }
    assert type(previous["amount"]) is Decimal
    assert previous["color"] is Color.BLUE
    assert type(previous["code"]) is UUID
    assert type(previous["tags"]) is set


async def test_a_decimal_that_only_changed_its_scale_keeps_its_scale(database):
    product = await Product(amount=Decimal("1.0")).insert()
    product.amount = Decimal("1.00")

    changes = product.beanie_state.changes()

    assert list(changes) == ["amount"]
    assert type(changes["amount"]) is Decimal
    assert str(changes["amount"]) == "1.00"


async def test_a_nested_value_is_a_value_under_its_dotted_name(database):
    product = await Product().insert()
    product.price.amount = Decimal("3")
    product.price.color = Color.BLUE

    changes = product.beanie_state.changes()

    assert changes == {"price.amount": Decimal("3"), "price.color": Color.BLUE}
    assert type(changes["price.amount"]) is Decimal
    assert changes["price.color"] is Color.BLUE


async def test_the_names_stay_the_stored_names(database):
    product = await Product().insert()
    product.label = "other"

    assert product.beanie_state.changes() == {"storedLabel": "other"}
    assert product.beanie_state.changed_paths(["storedLabel"]) == {
        "storedLabel"
    }


async def test_a_list_of_decimals_is_given_whole_with_decimal_items(database):
    product = await Product().insert()
    product.prices = [Decimal("1"), Decimal("2")]

    changes = product.beanie_state.changes()

    assert changes == {"prices": [Decimal("1"), Decimal("2")]}
    assert all(type(item) is Decimal for item in changes["prices"])


async def test_a_dict_of_uuids_gives_uuid_values(database):
    product = await Product(codes={"a": UUID(int=1)}).insert()
    product.codes["a"] = UUID(int=2)
    product.codes["b"] = UUID(int=3)

    changes = product.beanie_state.changes()

    assert changes == {"codes.a": UUID(int=2), "codes.b": UUID(int=3)}
    assert all(type(value) is UUID for value in changes.values())


async def test_a_change_inside_a_model_in_a_dict_is_a_field_value(database):
    crate = await Crate(weights={"a": Weight()}).insert()
    crate.weights["a"].kilos = Decimal("2")

    changes = crate.beanie_state.changes()

    assert changes == {"weights.a.kilos": Decimal("2")}
    assert type(changes["weights.a.kilos"]) is Decimal


async def test_a_model_added_to_a_dict_or_list_comes_in_the_stored_form(
    database,
):
    crate = await Crate(rows=[Weight()]).insert()
    crate.weights["b"] = Weight(kilos=Decimal("3"))
    crate.rows[0] = Weight(kilos=Decimal("4"))

    changes = crate.beanie_state.changes()

    assert list(changes) == ["weights.b", "rows"]
    assert changes["weights.b"] == {"kilos": Decimal128("3")}
    assert changes["rows"] == [{"kilos": Decimal128("4")}]
    assert type(changes["weights.b"]["kilos"]) is Decimal128


async def test_a_dict_key_that_is_not_text_is_named_by_its_stored_name(
    database,
):
    crate = await Crate(counts={1: Decimal("1")}).insert()
    crate.counts[2] = Decimal("5")

    changes = crate.beanie_state.changes()

    assert changes == {"counts.2": Decimal128("5")}


async def test_changing_what_changes_returns_leaves_the_document_alone(
    database,
):
    crate = await Crate(tags={"x"}, marks=["m"]).insert()
    crate.tags.add("y")
    crate.marks.append("q")

    changes = crate.beanie_state.changes()
    changes["tags"].add("z")
    changes["marks"].append("z")

    assert crate.tags == {"x", "y"}
    assert crate.marks == ["m", "q"]
    assert crate.beanie_state.changes() == {
        "tags": {"x", "y"},
        "marks": ["m", "q"],
    }
