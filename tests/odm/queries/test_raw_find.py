"""`FindMany.raw(projection=None)` and `FindOne.raw(projection=None)` run full
ODM filter encoding, soft-delete scoping, class-id / `with_children` scoping,
active `Database` binding, and query options, while returning raw PyMongo dicts
without Pydantic parsing or Beanie decoding."""

import pickle
from decimal import Decimal

import pytest
from bson import Decimal128, ObjectId
from pydantic import BaseModel, Field

from beanie import Document
from beanie.database import add_database
from beanie.fields import BeanieObjectId, Link
from tests.support.database import init, scratch_database

pytestmark = pytest.mark.feature


class CatalogProjection(BaseModel):
    name: str


class CatalogItem(Document):
    name: str
    price: float
    unit_price: Decimal = Field(default=Decimal("1.00"), alias="up")
    secret: str = "hidden"


class DisplayShelf(Document):
    label: str
    featured: Link[CatalogItem]


class SoftArticle(Document):
    title: str
    views: int = 0

    class Settings:
        use_soft_delete = True


class Vehicle(Document):
    brand: str

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int


class Bike(Vehicle):
    gears: int


class CachedItem(Document):
    name: str
    price: float

    class Settings:
        use_cache = True


@pytest.fixture
async def database():
    async with init(
        CatalogItem, DisplayShelf, SoftArticle, Vehicle, Car, Bike, CachedItem
    ) as database:
        yield database


async def test_find_many_raw_returns_unmodified_stored_dicts_without_decoding(
    database,
):
    raw_id = ObjectId()
    broken_id = ObjectId()
    collection = CatalogItem.get_pymongo_collection()
    await collection.insert_many(
        [
            {
                "_id": raw_id,
                "name": "Espresso",
                "price": 4.5,
                "up": Decimal128("4.50"),
                "secret": "roast-a",
                "extra_stored_field": {"origin": "Ethiopia"},
            },
            {
                "_id": broken_id,
                "name": "Corrupt",
                "price": "not-a-float",
                "legacy": True,
            },
            {
                "name": "Tea",
                "price": 2.0,
                "up": Decimal128("2.00"),
                "secret": "leaf-b",
            },
        ]
    )

    rows = await CatalogItem.find(CatalogItem.price > 3.0).raw().to_list()

    assert len(rows) == 1
    row = rows[0]
    assert type(row) is dict
    assert row["_id"] == raw_id
    assert type(row["_id"]) is ObjectId
    assert not isinstance(row["_id"], BeanieObjectId)
    assert row["name"] == "Espresso"
    assert row["up"] == Decimal128("4.50")
    assert type(row["up"]) is Decimal128
    assert row["extra_stored_field"] == {"origin": "Ethiopia"}

    # FindMany.raw() reads schema-broken stored rows without validation error
    all_raw = await CatalogItem.find().sort("name").raw().to_list()
    by_id = {doc["_id"]: doc for doc in all_raw}
    assert broken_id in by_id
    assert by_id[broken_id]["price"] == "not-a-float"
    assert by_id[broken_id]["legacy"] is True


async def test_find_many_raw_with_projection_dict_returns_projected_dicts(
    database,
):
    await CatalogItem.insert_many(
        [
            CatalogItem(name="Alpha", price=10.0, secret="s1"),
            CatalogItem(name="Beta", price=20.0, secret="s2"),
        ]
    )

    included = (
        await CatalogItem.find()
        .sort("name")
        .raw({"name": 1, "_id": 0})
        .to_list()
    )
    assert included == [{"name": "Alpha"}, {"name": "Beta"}]

    excluded = (
        await CatalogItem.find(CatalogItem.name == "Alpha")
        .raw({"secret": 0})
        .to_list()
    )
    assert len(excluded) == 1
    assert "secret" not in excluded[0]
    assert excluded[0]["name"] == "Alpha"
    assert excluded[0]["price"] == 10.0


async def test_find_many_raw_supports_await_iteration_first_and_modifiers(
    database,
):
    await CatalogItem.insert_many(
        [
            CatalogItem(name="One", price=1.0),
            CatalogItem(name="Two", price=2.0),
            CatalogItem(name="Three", price=3.0),
            CatalogItem(name="Four", price=4.0),
        ]
    )

    base = CatalogItem.find(CatalogItem.price >= 2.0, max_time_ms=5000)
    raw_query = base.raw({"name": 1, "price": 1, "_id": 0}).sort("-price")

    awaited = await raw_query.skip(1).limit(2)
    assert awaited == [
        {"name": "Three", "price": 3.0},
        {"name": "Two", "price": 2.0},
    ]

    looped = [doc async for doc in raw_query.limit(2)]
    assert looped == [
        {"name": "Four", "price": 4.0},
        {"name": "Three", "price": 3.0},
    ]

    first = await raw_query.first_or_none()
    assert first == {"name": "Four", "price": 4.0}

    limited = await raw_query.to_list(1)
    assert limited == [{"name": "Four", "price": 4.0}]

    # Chaining .find() after .raw() keeps raw mode and raw projection
    narrowed = await raw_query.find(CatalogItem.price < 4.0).to_list()
    assert narrowed == [
        {"name": "Three", "price": 3.0},
        {"name": "Two", "price": 2.0},
    ]

    # Immutability: original query still returns typed Document instances
    typed = await base.sort("price").limit(1).to_list()
    assert len(typed) == 1
    assert type(typed[0]) is CatalogItem


async def test_find_many_raw_and_project_stay_separate_and_switchable(
    database,
):
    await CatalogItem(name="Mug", price=9.0, secret="ceramic").insert()

    projected = await CatalogItem.find().project(CatalogProjection).to_list()
    assert len(projected) == 1
    assert type(projected[0]) is CatalogProjection
    assert projected[0].name == "Mug"

    # .project(Model).raw() with projection=None returns ALL stored fields
    full_after_project = (
        await CatalogItem.find().project(CatalogProjection).raw().to_list()
    )
    assert len(full_after_project) == 1
    assert type(full_after_project[0]) is dict
    assert full_after_project[0]["name"] == "Mug"
    assert full_after_project[0]["price"] == 9.0
    assert full_after_project[0]["secret"] == "ceramic"

    full_after_kwarg = (
        await CatalogItem.find(projection_model=CatalogProjection)
        .raw()
        .to_list()
    )
    assert len(full_after_kwarg) == 1
    assert full_after_kwarg[0]["secret"] == "ceramic"

    # .raw({...}).raw() clears the raw projection back to full stored shape
    cleared_raw_proj = (
        await CatalogItem.find().raw({"name": 1}).raw().to_list()
    )
    assert cleared_raw_proj[0]["price"] == 9.0
    assert cleared_raw_proj[0]["secret"] == "ceramic"

    back_to_raw = (
        await CatalogItem.find()
        .project(CatalogProjection)
        .raw({"name": 1, "_id": 0})
        .to_list()
    )
    assert back_to_raw == [{"name": "Mug"}]

    back_to_typed = (
        await CatalogItem.find().raw().project(CatalogProjection).to_list()
    )
    assert len(back_to_typed) == 1
    assert type(back_to_typed[0]) is CatalogProjection

    # Chaining .find(projection_model=...) / .find_many(projection_model=...)
    # and .find_one(projection_model=...) onto .raw() exits raw mode
    via_find_proj = (
        await CatalogItem.find()
        .raw({"name": 1})
        .find(projection_model=CatalogProjection)
        .to_list()
    )
    assert [type(doc) for doc in via_find_proj] == [CatalogProjection]
    assert via_find_proj[0].name == "Mug"

    via_find_many_proj = (
        await CatalogItem.find()
        .raw()
        .find_many(projection_model=CatalogProjection)
        .to_list()
    )
    assert [type(doc) for doc in via_find_many_proj] == [CatalogProjection]
    assert via_find_many_proj[0].name == "Mug"

    via_find_one_proj = await (
        CatalogItem.find_one()
        .raw({"name": 1})
        .find_one(projection_model=CatalogProjection)
    )
    assert type(via_find_one_proj) is CatalogProjection
    assert via_find_one_proj.name == "Mug"

    # .raw().project(None) and .raw().clear_projection() return full Documents
    via_project_none = await CatalogItem.find().raw().project(None).to_list()
    assert [type(doc) for doc in via_project_none] == [CatalogItem]

    via_clear = await CatalogItem.find().raw().clear_projection().to_list()
    assert [type(doc) for doc in via_clear] == [CatalogItem]


async def test_find_one_raw_returns_raw_dict_or_none_and_stays_immutable(
    database,
):
    raw_id = ObjectId()
    await CatalogItem.get_pymongo_collection().insert_many(
        [
            {
                "_id": raw_id,
                "name": "BrokenRow",
                "price": "not-a-float",
                "legacy": True,
            },
            {
                "name": "ValidRow",
                "price": 5.0,
                "up": Decimal128("5.00"),
                "secret": "ok",
            },
        ]
    )

    base = CatalogItem.find_one(CatalogItem.name == "ValidRow")
    raw_full = await base.raw()
    assert type(raw_full) is dict
    assert raw_full["name"] == "ValidRow"
    assert type(raw_full["up"]) is Decimal128

    raw_proj = await base.raw({"name": 1, "_id": 0})
    assert raw_proj == {"name": "ValidRow"}

    # Original FindOne query is unchanged and still parses Document
    typed = await base
    assert type(typed) is CatalogItem
    assert typed.name == "ValidRow"

    # Broken row can be inspected cleanly with FindOne.raw()
    broken = await CatalogItem.find_one({"_id": raw_id}).raw()
    assert type(broken) is dict
    assert broken["_id"] == raw_id
    assert broken["price"] == "not-a-float"
    assert broken["legacy"] is True

    missing = await CatalogItem.find_one(CatalogItem.name == "Missing").raw()
    assert missing is None


async def test_raw_respects_soft_delete_scoping(database):
    live = await SoftArticle(title="Live", views=10).insert()
    removed = await SoftArticle(title="Removed", views=20).insert()
    await removed.delete()

    default_many = await SoftArticle.find().raw().to_list()
    assert [row["title"] for row in default_many] == ["Live"]
    assert default_many[0]["_id"] == ObjectId(str(live.id))

    with_deleted_many = (
        await SoftArticle.find(with_deleted=True).sort("title").raw().to_list()
    )
    assert [row["title"] for row in with_deleted_many] == ["Live", "Removed"]
    removed_raw = with_deleted_many[1]
    assert removed_raw[str(SoftArticle.beanie_state.deleted_at)] is not None

    assert (
        await SoftArticle.find_one(SoftArticle.title == "Removed").raw()
        is None
    )
    found_deleted = await SoftArticle.find_one(
        SoftArticle.title == "Removed", with_deleted=True
    ).raw({"title": 1, "_id": 0})
    assert found_deleted == {"title": "Removed"}


async def test_raw_respects_polymorphic_class_id_and_with_children(database):
    await Vehicle(brand="Base").insert()
    await Car(brand="Sedan", doors=4).insert()
    await Bike(brand="Road", gears=18).insert()

    only_root = await Vehicle.find().raw().to_list()
    assert [row["brand"] for row in only_root] == ["Base"]

    all_family = (
        await Vehicle.find(with_children=True).sort("brand").raw().to_list()
    )
    assert [row["brand"] for row in all_family] == ["Base", "Road", "Sedan"]
    by_brand = {row["brand"]: row for row in all_family}
    assert by_brand["Sedan"]["doors"] == 4
    assert by_brand["Road"]["gears"] == 18

    only_cars = (
        await Car.find().raw({"brand": 1, "doors": 1, "_id": 0}).to_list()
    )
    assert only_cars == [{"brand": "Sedan", "doors": 4}]

    one_child = await Vehicle.find_one(
        Vehicle.brand == "Road", with_children=True
    ).raw()
    assert one_child is not None
    assert one_child["gears"] == 18


async def test_raw_supports_fetch_links_and_active_database_binding(database):
    item = await CatalogItem(name="Kettle", price=35.0).insert()
    await DisplayShelf(label="Front", featured=item).insert()

    many_linked = (
        await DisplayShelf.find(
            DisplayShelf.featured.name == "Kettle", fetch_links=True
        )
        .raw({"label": 1, "featured.name": 1, "_id": 0})
        .to_list()
    )
    assert many_linked == [{"label": "Front", "featured": {"name": "Kettle"}}]

    one_linked = await DisplayShelf.find_one(
        DisplayShelf.featured.name == "Kettle", fetch_links=True
    ).raw({"label": 1, "featured.name": 1, "_id": 0})
    assert one_linked == {"label": "Front", "featured": {"name": "Kettle"}}

    typed_one_linked = await DisplayShelf.find_one(
        DisplayShelf.featured.name == "Kettle", fetch_links=True
    )
    assert typed_one_linked is not None
    assert typed_one_linked.label == "Front"

    # Explicit Database binding via Beanie Database context manager
    async with scratch_database() as secondary:
        secondary_db = await add_database(
            secondary, document_models=[CatalogItem]
        )
        with secondary_db:
            await CatalogItem(name="SecondaryOnly", price=99.0).insert()
            many_q = CatalogItem.find().raw({"name": 1, "_id": 0})
            one_q = CatalogItem.find_one(
                CatalogItem.name == "SecondaryOnly"
            ).raw({"name": 1, "_id": 0})
        # Queries remember the active database even outside the with block
        assert await many_q.to_list() == [{"name": "SecondaryOnly"}]
        assert await one_q == {"name": "SecondaryOnly"}


def test_raw_to_pipeline_reflects_raw_projection(database):
    full_stages = CatalogItem.find(CatalogItem.price > 1).raw().to_pipeline()
    assert not any("$project" in stage for stage in full_stages)

    proj_stages = (
        CatalogItem.find(CatalogItem.price > 1).raw({"name": 1}).to_pipeline()
    )
    assert proj_stages[-1] == {"$project": {"name": 1}}


async def test_raw_cache_keys_and_spec_pickling_are_isolated(database):
    await CachedItem(name="Tea", price=3.0).insert()

    typed = await CachedItem.find().to_list()
    raw_full = await CachedItem.find().raw().to_list()
    raw_proj = await CachedItem.find().raw({"name": 1, "_id": 0}).to_list()

    assert [type(x) for x in typed] == [CachedItem]
    assert [type(x) for x in raw_full] == [dict]
    assert raw_proj == [{"name": "Tea"}]

    full_spec = pickle.loads(
        pickle.dumps(CachedItem.find().raw().spec.replace(database=None))
    )
    assert full_spec.raw is True
    assert full_spec.raw_projection is None

    proj_spec = pickle.loads(
        pickle.dumps(
            CachedItem.find().raw({"name": 1}).spec.replace(database=None)
        )
    )
    assert proj_spec.raw is True
    assert dict(proj_spec.raw_projection) == {"name": 1}
