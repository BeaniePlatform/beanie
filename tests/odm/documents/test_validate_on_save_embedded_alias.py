"""`validate_on_save=True` works when a `Document` contains an embedded
`BaseModel` with an `_id` alias (and default `populate_by_name=False`), while
still raising Pydantic's `ValidationError` unchanged on invalid embedded data."""

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from beanie import Document
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class ItemPart(BaseModel):
    id: str = Field(alias="_id")
    quantity: int = 1


class TagPart(BaseModel):
    id: BeanieObjectId = Field(default_factory=BeanieObjectId, alias="_id")
    label: str


class Order(Document):
    code: str
    primary: ItemPart
    extras: list[ItemPart] = Field(default_factory=list)
    tag: TagPart | None = None

    class Settings:
        validate_on_save = True
        use_state_management = True


class LabelPart(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str


class BundlePart(BaseModel):
    id: str = Field(alias="_id")
    labels: set[LabelPart]


class Catalog(Document):
    bundle: BundlePart = Field(alias="item_bundle")

    class Settings:
        validate_on_save = True


@pytest.fixture
async def database():
    async with init(Order, Catalog) as database:
        yield database


async def test_insert_with_embedded_id_alias_and_validate_on_save(database):
    order = Order(
        code="ORD-1",
        primary=ItemPart(_id="item-1", quantity=2),
        extras=[ItemPart(_id="item-2", quantity=5)],
        tag=TagPart(label="rush"),
    )

    await order.insert()

    assert order.id is not None
    assert order.primary.id == "item-1"
    assert order.extras[0].id == "item-2"
    assert order.tag is not None
    assert order.tag.label == "rush"

    reloaded = await Order.get(order.id)
    assert reloaded is not None
    assert reloaded.primary.id == "item-1"
    assert reloaded.primary.quantity == 2
    assert reloaded.extras[0].id == "item-2"
    assert reloaded.extras[0].quantity == 5
    assert reloaded.tag is not None
    assert reloaded.tag.id == order.tag.id
    assert reloaded.tag.label == "rush"

    raw = await Order.get_pymongo_collection().find_one({"_id": order.id})
    assert raw is not None
    assert raw["_id"] == order.id
    assert raw["primary"]["_id"] == "item-1"
    assert raw["extras"][0]["_id"] == "item-2"


async def test_save_replace_and_save_changes_with_embedded_id_alias(database):
    order = await Order(
        code="ORD-1",
        primary=ItemPart(_id="item-1", quantity=2),
    ).insert()

    order.primary.quantity = 10
    await order.save()
    after_save = await Order.get(order.id)
    assert after_save is not None
    assert after_save.primary.id == "item-1"
    assert after_save.primary.quantity == 10

    order.primary.quantity = 20
    await order.replace()
    after_replace = await Order.get(order.id)
    assert after_replace is not None
    assert after_replace.primary.id == "item-1"
    assert after_replace.primary.quantity == 20

    order.code = "ORD-2"
    await order.save_changes()
    after_changes = await Order.get(order.id)
    assert after_changes is not None
    assert after_changes.code == "ORD-2"
    assert after_changes.primary.id == "item-1"

    order.primary.quantity = 30
    await order.save_changes()
    after_embedded_changes = await Order.get(order.id)
    assert after_embedded_changes is not None
    assert after_embedded_changes.primary.id == "item-1"
    assert after_embedded_changes.primary.quantity == 30


async def test_validate_on_save_raises_validation_error_for_bad_embedded_value(
    database,
):
    order = await Order(
        code="ORD-1",
        primary=ItemPart(_id="item-1", quantity=2),
    ).insert()
    order.primary.quantity = "not-an-int"

    with pytest.raises(ValidationError) as exc_info:
        await order.save()

    assert type(exc_info.value) is ValidationError
    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["loc"] == ("primary", "quantity")
    assert errors[0]["type"] == "int_parsing"
    reloaded = await Order.get(order.id)
    assert reloaded is not None
    assert reloaded.primary.quantity == 2


async def test_validate_on_save_raises_validation_error_for_bad_embedded_id(
    database,
):
    order = Order(
        code="ORD-3",
        primary=ItemPart(_id="item-3", quantity=1),
    )
    order.primary.id = 12345

    with pytest.raises(ValidationError) as exc_info:
        await order.insert()

    assert type(exc_info.value) is ValidationError
    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "string_type"
    assert errors[0]["loc"] == ("primary", "_id")
    assert await Order.find_all().count() == 0


async def test_validate_on_save_preserves_nested_set_of_models_under_aliased_field(
    database,
):
    sale = LabelPart(name="sale")
    featured = LabelPart(name="featured")
    catalog = Catalog(
        item_bundle=BundlePart(_id="bundle-1", labels={sale, featured})
    )

    await catalog.insert()

    assert catalog.id is not None
    assert catalog.bundle.id == "bundle-1"
    assert catalog.bundle.labels == {sale, featured}

    reloaded = await Catalog.get(catalog.id)
    assert reloaded is not None
    assert reloaded.bundle.id == "bundle-1"
    assert reloaded.bundle.labels == {sale, featured}
