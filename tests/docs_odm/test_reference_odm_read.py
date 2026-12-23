"""The examples of contracts/reference/odm-read.md and views.md are run.

The text of every example is embedded here, so the test needs no folder
contracts/ (v3 has none). The reference marks its code blocks by the word
after `python`: `models` (the models, defined once per test), `seed` (the
data that every example starts with) and `run` (an example, run with top
level `await` in a new database; its asserts are the result that the
reference promises)."""

import pytest

from tests.contracts.runner import run_example_code

EMBEDDED = {
    "odm-read.md": (
        """\
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import BackLink, Link

class RfCategory(Document):
    name: str
    products: list[BackLink["RfProduct"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "category"}
    )

    class Settings:
        name = "rf_category"


class RfProduct(Document):
    name: str
    price: float
    stock: int = 0
    tags: list[str] = []
    category: Link[RfCategory] | None = None

    class Settings:
        name = "rf_product"


class RfShelf(Document):
    title: str
    items: list[Link[RfProduct]] = []

    class Settings:
        name = "rf_shelf"


class RfName(BaseModel):
    name: str


class RfTrash(Document):
    title: str

    class Settings:
        name = "rf_trash"
        use_soft_delete = True


class RfCached(Document):
    code: str
    name: str

    class Settings:
        name = "rf_cached"
        use_cache = True
        cache_capacity = 8
""",
        """\
fruit = await RfCategory(name="Fruit").insert()
dairy = await RfCategory(name="Dairy").insert()
apple = await RfProduct(name="Apple", price=1.5, stock=10, tags=["red", "sweet"], category=fruit).insert()
await RfProduct(name="Pear", price=2.0, stock=0, tags=["sweet"], category=fruit).insert()
milk = await RfProduct(name="Milk", price=1.0, stock=5, category=dairy).insert()
await RfProduct(name="Cheese", price=8.0, stock=2, tags=["old"], category=dairy).insert()
await RfShelf(title="Front", items=[apple, milk]).insert()
""",
        [
            (
                "Document #1",
                """\
product = RfProduct(name="Plum", price=3)
assert product.id is None
assert product.stock == 0
saved = await product.insert()
assert saved is product
assert product.id is not None
loaded = await RfProduct.get(product.id)
assert loaded.name == "Plum"
""",
            ),
            (
                "Document #2",
                """\
import pydantic

try:
    RfProduct(name="Plum", price="cheap")
except pydantic.ValidationError:
    failed = True
assert failed
""",
            ),
            (
                "Document.get #3",
                """\
apple = await RfProduct.find_one(RfProduct.name == "Apple")
same = await RfProduct.get(apple.id)
assert same.name == "Apple"
assert await RfProduct.get("0123456789abcdef01234567") is None
assert (await RfProduct.get(str(apple.id))).name == "Apple"
from beanie.exceptions import QueryError

try:
    await RfProduct.get("not an id")
except QueryError:
    refused = True
assert refused
""",
            ),
            (
                "Document.find_one #4",
                """\
milk = await RfProduct.find_one(RfProduct.name == "Milk")
assert milk.price == 1.0
none = await RfProduct.find_one(RfProduct.name == "Nothing")
assert none is None
both = await RfProduct.find_one(RfProduct.price > 1, RfProduct.stock > 0)
assert both.name in {"Apple", "Cheese"}
""",
            ),
            (
                "FindOne #5",
                """\
query = RfProduct.find_one(RfProduct.name == "Pear")
assert await query.exists() is True
assert await query.count() == 1
assert query.get_filter_query() == {"name": "Pear"}
assert (await query).stock == 0
again = query
assert (await again).name == "Pear"
""",
            ),
            (
                "Document.find #6",
                """\
cheap = await RfProduct.find(RfProduct.price < 2).to_list()
assert sorted(p.name for p in cheap) == ["Apple", "Milk"]
assert len(await RfProduct.find().to_list()) == 4
same = await RfProduct.find_many(RfProduct.price < 2).to_list()
assert len(same) == 2
""",
            ),
            (
                "Document.find_all, Document.all #7",
                """\
names = [p.name for p in await RfProduct.find_all(sort="name").to_list()]
assert names == ["Apple", "Cheese", "Milk", "Pear"]
assert len(await RfProduct.all(limit=2).to_list()) == 2
""",
            ),
            (
                "FindMany #8",
                """\
query = RfProduct.find(RfProduct.stock > 0).find(RfProduct.price < 5)
assert query.get_filter_query() == {
    "$and": [{"stock": {"$gt": 0}}, {"price": {"$lt": 5}}]
}
seen = []
async for product in RfProduct.find().sort("name"):
    seen.append(product.name)
assert seen == ["Apple", "Cheese", "Milk", "Pear"]
""",
            ),
            (
                "FindMany.sort #9",
                """\
from beanie.queries import SortDirection

by_price = [p.name for p in await RfProduct.find().sort("-price").to_list()]
assert by_price == ["Cheese", "Pear", "Apple", "Milk"]
by_pair = await RfProduct.find().sort(("price", SortDirection.ASCENDING)).to_list()
assert by_pair[0].name == "Milk"
by_field = await RfProduct.find().sort(-RfProduct.price).to_list()
assert by_field[0].name == "Cheese"
merged = RfProduct.find().sort("stock").sort("name", merge=True)
assert merged.build_aggregation_pipeline()[0]["$sort"] == {"stock": 1, "name": 1}
""",
            ),
            (
                "FindMany.skip, FindMany.limit, clear_skip, clear_limit #10",
                """\
page = await RfProduct.find().sort("name").skip(1).limit(2).to_list()
assert [p.name for p in page] == ["Cheese", "Milk"]
all_again = await RfProduct.find().limit(1).clear_limit().to_list()
assert len(all_again) == 4
""",
            ),
            (
                "FindMany.to_list, first_or_none, count, exists #11",
                """\
q = RfProduct.find(RfProduct.price > 1)
assert await q.count() == 3
assert await q.exists() is True
assert await RfProduct.find(RfProduct.price > 100).exists() is False
assert (await RfProduct.find().sort("name").first_or_none()).name == "Apple"
assert await RfProduct.find(RfProduct.price > 100).first_or_none() is None
assert len(await RfProduct.find().to_list(length=2)) == 2
""",
            ),
            (
                "Document.count, distinct, sum, avg, min, max #12",
                """\
assert await RfProduct.count() == 4
assert sorted(await RfProduct.distinct("tags")) == ["old", "red", "sweet"]
assert await RfProduct.sum(RfProduct.stock) == 17
assert await RfProduct.avg(RfProduct.price) == 3.125
assert await RfProduct.min(RfProduct.price) == 1.0
assert await RfProduct.max(RfProduct.price) == 8.0
assert sorted(await RfProduct.distinct("name", filter={"price": {"$gt": 1.5}})) == ["Cheese", "Pear"]
""",
            ),
            (
                "Сравнение: Eq, NE, GT, GTE, LT, LTE, In, NotIn #13",
                """\
from beanie.operators import Eq, GT, GTE, In, LT, LTE, NE, NotIn

async def names(*criteria):
    return sorted(p.name for p in await RfProduct.find(*criteria).to_list())

assert await names(Eq(RfProduct.name, "Milk")) == ["Milk"]
assert await names(NE(RfProduct.name, "Milk")) == ["Apple", "Cheese", "Pear"]
assert await names(GT(RfProduct.price, 2)) == ["Cheese"]
assert await names(GTE(RfProduct.price, 2)) == ["Cheese", "Pear"]
assert await names(LT(RfProduct.price, 1.5)) == ["Milk"]
assert await names(LTE(RfProduct.price, 1.5)) == ["Apple", "Milk"]
assert await names(In(RfProduct.name, ["Apple", "Pear"])) == ["Apple", "Pear"]
assert await names(NotIn(RfProduct.name, ["Apple", "Pear"])) == ["Cheese", "Milk"]
assert await names(RfProduct.price >= 2) == ["Cheese", "Pear"]
""",
            ),
            (
                "Логика: And, Or, Nor, Not #14",
                """\
from beanie.operators import And, Nor, Not, Or

async def names(*criteria):
    return sorted(p.name for p in await RfProduct.find(*criteria).to_list())

assert await names(Or(RfProduct.name == "Milk", RfProduct.price > 5)) == ["Cheese", "Milk"]
assert await names(And(RfProduct.price > 1, RfProduct.stock > 0)) == ["Apple", "Cheese"]
assert await names(Nor(RfProduct.price > 1, RfProduct.stock == 0)) == ["Milk"]
assert await names(Not(RfProduct.price > 1.5)) == ["Apple", "Milk"]
assert await names((RfProduct.price > 1) & (RfProduct.stock > 0)) == ["Apple", "Cheese"]
assert await names((RfProduct.price > 5) | (RfProduct.stock > 9)) == ["Apple", "Cheese"]
""",
            ),
            (
                "Поле и тип: Exists, Type, Mod, RegEx #15",
                """\
from beanie.operators import Exists, Mod, RegEx, Type

async def names(*criteria):
    return sorted(p.name for p in await RfProduct.find(*criteria).to_list())

assert await names(Exists(RfProduct.name)) == ["Apple", "Cheese", "Milk", "Pear"]
assert await names(Exists("nothing", False)) == ["Apple", "Cheese", "Milk", "Pear"]
assert await names(Type(RfProduct.name, "string")) == ["Apple", "Cheese", "Milk", "Pear"]
assert await names(Type(RfProduct.price, "int")) == []
assert await names(Mod(RfProduct.stock, 5, 0)) == ["Apple", "Milk", "Pear"]
assert await names(RegEx(RfProduct.name, "^p", "i")) == ["Pear"]
assert await names(RegEx(RfProduct.name, "^p")) == []
""",
            ),
            (
                "Массивы: All, ElemMatch, Size #16",
                """\
from beanie.operators import All, ElemMatch, Size

async def names(*criteria):
    return sorted(p.name for p in await RfProduct.find(*criteria).to_list())

assert await names(All(RfProduct.tags, ["red", "sweet"])) == ["Apple"]
assert await names(Size(RfProduct.tags, 1)) == ["Cheese", "Pear"]
assert await names(Size(RfProduct.tags, 0)) == ["Milk"]
assert await names(ElemMatch(RfProduct.tags, {"$in": ["old"]})) == ["Cheese"]
assert await names(RfProduct.tags == "sweet") == ["Apple", "Pear"]
""",
            ),
            (
                "Биты: BitsAllSet, BitsAllClear, BitsAnySet, BitsAnyClear #17",
                """\
from beanie.operators import BitsAllClear, BitsAllSet, BitsAnyClear, BitsAnySet

async def names(*criteria):
    return sorted(p.name for p in await RfProduct.find(*criteria).to_list())

# stock: Apple 10 (1010), Pear 0, Milk 5 (0101), Cheese 2 (0010)
assert await names(BitsAllSet(RfProduct.stock, 0b1010)) == ["Apple"]
assert await names(BitsAllClear(RfProduct.stock, 0b1000)) == ["Cheese", "Milk", "Pear"]
assert await names(BitsAnySet(RfProduct.stock, 0b0011)) == ["Apple", "Cheese", "Milk"]
assert await names(BitsAnyClear(RfProduct.stock, 0b0001)) == ["Apple", "Cheese", "Pear"]
""",
            ),
            (
                "Выражения и схема: Expr, JsonSchema #18",
                """\
from beanie.operators import Expr, JsonSchema

async def names(*criteria):
    return sorted(p.name for p in await RfProduct.find(*criteria).to_list())

assert await names(Expr({"$gt": ["$stock", {"$multiply": ["$price", 3]}]})) == ["Apple", "Milk"]
only_cheap = JsonSchema({"properties": {"price": {"maximum": 1.5}}})
assert await names(only_cheap) == ["Apple", "Milk"]
""",
            ),
            (
                "Текст и география: Text, GeoIntersects, GeoWithin, GeoWithinTypes, Box, Near, NearSphere #19",
                """\
from beanie.operators import Box, GeoIntersects, GeoWithin, GeoWithinTypes, Near, NearSphere, Text

collection = RfProduct.get_pymongo_collection()
await collection.create_index([("name", "text")])
found = await RfProduct.find(Text("apple")).to_list()
assert [p.name for p in found] == ["Apple"]

places = collection.database["rf_places"]
await places.create_index([("loc", "2dsphere")])
await places.create_index([("old", "2d")])
await places.insert_many([
    {"name": "A", "loc": {"type": "Point", "coordinates": [0, 0]}, "old": [0, 0]},
    {"name": "B", "loc": {"type": "Point", "coordinates": [10, 10]}, "old": [10, 10]},
])
square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
near = Near("loc", 0, 0, max_distance=1000)
assert near == {"loc": {"$near": {"$geometry": {"type": "Point", "coordinates": [0, 0]}, "$maxDistance": 1000}}}
assert [d["name"] async for d in places.find(near)] == ["A"]
assert [d["name"] async for d in places.find(NearSphere("loc", 10, 10, max_distance=1000))] == ["B"]
assert [d["name"] async for d in places.find(GeoWithin("loc", GeoWithinTypes.POLYGON, square))] == ["A"]
assert [d["name"] async for d in places.find(GeoIntersects("loc", "Polygon", square))] == ["A"]
assert [d["name"] async for d in places.find(Box("old", [-1, -1], [1, 1]))] == ["A"]
""",
            ),
            (
                "FindMany.project, FindOne.project, clear_projection, get_projection_model #20",
                """\
query = RfProduct.find(RfProduct.price < 2).project(RfName)
assert query.get_projection_model() is RfName
names = sorted(item.name for item in await query.to_list())
assert names == ["Apple", "Milk"]
assert type((await query.to_list())[0]) is RfName
one = await RfProduct.find_one(RfProduct.name == "Pear", projection_model=RfName)
assert one.name == "Pear"
assert query.clear_projection().get_projection_model() is RfProduct
""",
            ),
            (
                "Document.aggregate, FindMany.aggregate #21",
                """\
rows = await RfProduct.aggregate(
    [{"$group": {"_id": None, "total": {"$sum": "$stock"}}}]
).to_list()
assert rows == [{"_id": None, "total": 17}]
cheap_total = await RfProduct.find(RfProduct.price < 2).aggregate(
    [{"$group": {"_id": None, "total": {"$sum": "$stock"}}}]
).to_list()
assert cheap_total == [{"_id": None, "total": 15}]
""",
            ),
            (
                "AggregationQuery #22",
                """\
query = RfProduct.aggregate(
    [{"$group": {"_id": "$stock", "n": {"$sum": 1}}}]
)
assert len(await query.to_list()) == 4
top = RfProduct.aggregate([{"$project": {"name": 1, "_id": 0}}]).sort("-name").limit(2)
assert await top.to_list() == [{"name": "Pear"}, {"name": "Milk"}]
assert top.clear_limit().get_aggregation_pipeline()[-1] == {"$sort": {"name": -1}}
assert await top.to_list() == [{"name": "Pear"}, {"name": "Milk"}]
assert len(await top.clear_limit().to_list()) == 4
""",
            ),
            (
                "FindMany.paginate #23",
                """\
base = RfProduct.find().sort("name")
first = await base.paginate(limit=2, count=True)
assert [p.name for p in first.items] == ["Apple", "Cheese"]
assert first.total == 4
second = await base.paginate(limit=2, cursor=first.next)
assert [p.name for p in second.items] == ["Milk", "Pear"]
assert second.next is None
assert first.has_more is True
assert second.has_more is False
""",
            ),
            (
                "Link #24",
                """\
product = await RfProduct.find_one(RfProduct.name == "Apple")
from beanie.fields import Link

assert isinstance(product.category, Link)
assert product.category.ref.collection == "rf_category"
category = await product.category.fetch()
assert category.name == "Fruit"
assert product.category.to_ref() == product.category.ref
""",
            ),
            (
                "fetch_links (параметр find, find_one, get) #25",
                """\
loaded = await RfProduct.find_one(RfProduct.name == "Apple", fetch_links=True)
assert loaded.category.name == "Fruit"
many = await RfProduct.find(fetch_links=True).sort("name").to_list()
assert [p.category.name for p in many] == ["Fruit", "Dairy", "Dairy", "Fruit"]
by_link = await RfProduct.find(RfProduct.category.name == "Dairy", fetch_links=True).to_list()
assert sorted(p.name for p in by_link) == ["Cheese", "Milk"]
""",
            ),
            (
                "Document.fetch_link, Document.fetch_all_links #26",
                """\
shelf = await RfShelf.find_one(RfShelf.title == "Front")
await shelf.fetch_link("items")
assert sorted(p.name for p in shelf.items) == ["Apple", "Milk"]
shelf2 = await RfShelf.find_one(RfShelf.title == "Front")
await shelf2.fetch_all_links()
assert len(shelf2.items) == 2
""",
            ),
            (
                "LinkList, LinkStatus #27",
                """\
from beanie.fields import LinkList, LinkStatus

shelf = await RfShelf.find_one(RfShelf.title == "Front")
assert isinstance(shelf.items, LinkList)
assert shelf.items.status is LinkStatus.NOT_FETCHED
assert shelf.items.fetched_count == 0
await shelf.fetch_link("items")
assert shelf.items.status is LinkStatus.FETCHED
assert shelf.items.fetched_count == 2
""",
            ),
            (
                "BackLink, BackLinkList #28",
                """\
from beanie.fields import BackLinkList, LinkStatus

fruit = await RfCategory.find_one(RfCategory.name == "Fruit")
assert isinstance(fruit.products, BackLinkList)
assert fruit.products.status is LinkStatus.NOT_FETCHED
loaded = await RfCategory.find_one(RfCategory.name == "Fruit", fetch_links=True)
assert sorted(p.name for p in loaded.products) == ["Apple", "Pear"]
assert loaded.products.status is LinkStatus.FETCHED
""",
            ),
            (
                "Document.link_from_id, Document.to_ref, Document.get_link_fields #29",
                """\
apple = await RfProduct.find_one(RfProduct.name == "Apple")
link = RfProduct.link_from_id(apple.id)
assert (await link.fetch()).name == "Apple"
assert apple.to_ref().collection == "rf_product"
assert set(RfProduct.beanie_links.fields) == {"category"}
assert RfName.__name__ == "RfName"
""",
            ),
            (
                "with_deleted, is_deleted, deleted_at #30",
                """\
note = await RfTrash(title="a").insert()
await RfTrash(title="b").insert()
await note.delete()
assert note.is_deleted() is True
assert note.beanie_state.deleted_at is not None
assert await RfTrash.find().count() == 1
assert await RfTrash.get(note.id) is None
assert await RfTrash.find(with_deleted=True).count() == 2
assert (await RfTrash.get(note.id, with_deleted=True)).title == "a"
assert (await RfProduct.find_one(RfProduct.name == "Milk")).is_deleted() is False
""",
            ),
            (
                "ignore_cache, Document.clear_cache #31",
                """\
await RfCached(code="CR", name="Costa Rica").insert()
first = await RfCached.find_one(RfCached.code == "CR")
assert first.name == "Costa Rica"
await RfCached.get_pymongo_collection().update_one({"code": "CR"}, {"$set": {"name": "Changed outside"}})
stale = await RfCached.find_one(RfCached.code == "CR")
assert stale.name == "Costa Rica"
fresh_one = await RfCached.find_one(RfCached.code == "CR", ignore_cache=True)
assert fresh_one.name == "Changed outside"
await RfCached.clear_cache()
assert (await RfCached.find_one(RfCached.code == "CR")).name == "Changed outside"
stale.name = "mine"
assert (await RfCached.find_one(RfCached.code == "CR")).name == "Changed outside"
""",
            ),
            (
                "CacheBackend, CacheRead #32",
                """\
import copy
import uuid

from beanie.cache import CacheBackend, CacheRead


class DictCache(CacheBackend):
    def __init__(self):
        self.data = {}
        self.versions = {}
        self.calls = []

    async def get(self, scope, key):
        self.calls.append("get")
        version = self.versions.get(scope, "0")
        stored = self.data.get((scope, key))
        if stored is None or stored[0] != version:
            return CacheRead(None, version)
        return CacheRead(copy.deepcopy(stored[1]), version)

    async def set(self, scope, key, value, version):
        self.calls.append("set")
        self.data[(scope, key)] = (version, copy.deepcopy(value))

    async def invalidate(self, scope):
        self.calls.append("invalidate")
        self.versions[scope] = uuid.uuid4().hex


from beanie import Document, init_beanie

backend = DictCache()


class RfCustom(Document):
    code: str

    class Settings:
        name = "rf_custom"
        use_cache = True
        cache_backend = backend


await init_beanie(
    database=RfProduct.get_pymongo_collection().database,
    document_models=[RfCustom],
)
await RfCustom(code="CR").insert()
await RfCustom.find(RfCustom.code == "CR").to_list()
await RfCustom.find(RfCustom.code == "CR").to_list()
assert backend.calls.count("set") == 1
assert "invalidate" in backend.calls
""",
            ),
            (
                "use_database, add_database #33",
                """\
from beanie.database import Database, add_database
from beanie.exceptions import DatabaseMismatchError

main = RfProduct.get_pymongo_collection().database
other = main.client[main.name + "_other"]
try:
    try:
        async with Database(other):
            await RfProduct.find().to_list()
    except DatabaseMismatchError:
        refused = True
    assert refused
    await add_database(other, document_models=[RfProduct])
    async with Database(other):
        assert await RfProduct.find().to_list() == []
        await RfProduct(name="Elsewhere", price=1).insert()
        assert await RfProduct.count() == 1
    assert await RfProduct.count() == 4
finally:
    await main.client.drop_database(other.name)
""",
            ),
            (
                "Settings класса #34",
                """\
settings = RfProduct.beanie_model.settings
assert RfProduct.beanie_model.collection_name == "rf_product"
assert settings.use_cache is False
assert settings.max_nesting_depth == 3
assert settings.keep_nulls is True
assert RfCached.beanie_model.settings.cache_capacity == 8
assert RfTrash.beanie_model.settings.use_soft_delete is True
collection = RfProduct.get_pymongo_collection()
assert collection.name == "rf_product"
assert await collection.count_documents({}) == 4
assert RfProduct.beanie_model.use_state_management is False
""",
            ),
            (
                "Document: служебные чтения #35",
                """\
result = await RfProduct.beanie_model.inspect_collection()
assert result.status.name in {"OK", "FAIL"}
assert len(result.errors) == 0
only_one = await RfProduct.beanie_model.inspect_collection(limit=1)
assert len(only_one.errors) == 0
""",
            ),
            (
                "SortDirection #36",
                """\
from beanie.queries import SortDirection

assert SortDirection.ASCENDING == 1
assert SortDirection.DESCENDING == -1
first = await RfProduct.find().sort(("name", SortDirection.DESCENDING)).first_or_none()
assert first.name == "Pear"
""",
            ),
            (
                "UpdateResponse #37",
                """\
from beanie.queries import UpdateResponse
from beanie.operators import Inc

assert {r.name for r in UpdateResponse} == {"UPDATE_RESULT", "OLD_DOCUMENT", "NEW_DOCUMENT"}
new = await RfProduct.find_one(RfProduct.name == "Milk").update(
    Inc({RfProduct.stock: 1}), response_type=UpdateResponse.NEW_DOCUMENT
)
assert new.stock == 6
""",
            ),
            (
                "UpdateOne, UpdateMany, DeleteOne, DeleteMany #38",
                """\
from beanie.operators import Set
from beanie.queries import UpdateMany

query = RfProduct.find(RfProduct.price < 2).update(Set({RfProduct.stock: 99}))
assert isinstance(query, UpdateMany)
result = await query
assert result.modified_count == 2
assert await RfProduct.find(RfProduct.stock == 99).count() == 2
""",
            ),
            (
                "Операторы обновления #39",
                """\
from beanie.operators import (
    AddToSet, Bit, CurrentDate, Inc, Max, Min, Mul, Pop, Pull, PullAll,
    Push, Rename, Set, SetOnInsert, Unset,
)

async def one(name):
    return await RfProduct.get_pymongo_collection().find_one({"name": name})

apple = RfProduct.find(RfProduct.name == "Apple")
await apple.update(Set({RfProduct.price: 9}), Inc({RfProduct.stock: -4}))
row = await one("Apple")
assert row["price"] == 9 and row["stock"] == 6
await apple.update(Mul({RfProduct.price: 2}))
assert (await one("Apple"))["price"] == 18
await apple.update(Min({RfProduct.price: 5}), Max({RfProduct.stock: 50}))
row = await one("Apple")
assert row["price"] == 5 and row["stock"] == 50
await apple.update(Push({RfProduct.tags: "new"}))
await apple.update(AddToSet({RfProduct.tags: "new"}))
assert (await one("Apple"))["tags"] == ["red", "sweet", "new"]
await apple.update(Pop({RfProduct.tags: 1}))
assert (await one("Apple"))["tags"] == ["red", "sweet"]
await apple.update(Pull({RfProduct.tags: "red"}))
assert (await one("Apple"))["tags"] == ["sweet"]
await apple.update(PullAll({RfProduct.tags: ["sweet"]}))
assert (await one("Apple"))["tags"] == []
await apple.update(Bit({RfProduct.stock: {"and": 6}}))
assert (await one("Apple"))["stock"] == 50 & 6
await apple.update(CurrentDate({"touched": True}))
assert "touched" in await one("Apple")
await apple.update(Rename({"touched": "seen"}))
row = await one("Apple")
assert "seen" in row and "touched" not in row
await apple.update(Unset({"seen": ""}))
assert "seen" not in await one("Apple")
assert SetOnInsert({RfProduct.stock: 1}) == {"$setOnInsert": {RfProduct.stock: 1}}
assert list(map(str, SetOnInsert({RfProduct.stock: 1})["$setOnInsert"])) == ["stock"]
""",
            ),
            (
                "Поля и типы (beanie.fields) #40",
                """\
from decimal import Decimal
from typing import Annotated

import pymongo
from bson import Decimal128, ObjectId
from pymongo import IndexModel

from beanie import Document, init_beanie
from beanie.fields import (
    BeanieObjectId, BsonBinary, DecimalAnnotation, IndexModelField,
    Indexed, PydanticObjectId,
)


class RfTyped(Document):
    ref: PydanticObjectId | None = None
    alt: BeanieObjectId | None = None
    money: DecimalAnnotation = Decimal("0")
    blob: BsonBinary = b""
    code: Annotated[str, Indexed(unique=True)] = "x"
    note: Annotated[str, Indexed()] = ""

    class Settings:
        name = "rf_typed"


await init_beanie(
    database=RfProduct.get_pymongo_collection().database,
    document_models=[RfTyped],
)
oid = ObjectId()
doc = await RfTyped(ref=str(oid), alt=oid, money=Decimal("1.25"), blob=b"ab").insert()
assert doc.ref == oid
stored = await RfTyped.get_pymongo_collection().find_one({"_id": doc.id})
assert isinstance(stored["money"], Decimal128)
assert bytes(stored["blob"]) == b"ab"
assert RfTyped(ref=str(oid).upper()).ref == oid
info = await RfTyped.get_pymongo_collection().index_information()
assert info["code_1"]["unique"] is True
assert "unique" not in info["note_1"]
model = IndexModel([("a", pymongo.ASCENDING)], name="a_idx")
assert IndexModelField(model) == IndexModelField(IndexModel([("a", 1)], name="a_idx"))
""",
            ),
            (
                "beanie.platform.explore._errors.suggestion #41",
                """\
from beanie.platform.explore._errors import suggestion

assert suggestion("pric", ["price", "name"]) == "; did you mean 'price'?"
assert suggestion("zzzzzz", ["price", "name"]) == ""
""",
            ),
            (
                "InitResult #42",
                """\
from beanie import Document, init_beanie

class RfSolo(Document):
    x: int = 1

    class Settings:
        name = "rf_solo"

database = RfProduct.get_pymongo_collection().database
result = await init_beanie(database=database, document_models=[RfSolo])
assert result.database.name == database.name
assert RfSolo in result.document_models
await RfSolo(x=2).insert()
assert await RfSolo.count() == 1
""",
            ),
            (
                "DocumentState #43",
                """\
from beanie import Document, init_beanie

class RfTracked(Document):
    name: str

    class Settings:
        name = "rf_tracked"
        use_state_management = True

await init_beanie(
    database=RfProduct.get_pymongo_collection().database,
    document_models=[RfTracked],
)
doc = await RfTracked(name="a").insert()
assert doc.beanie_state.is_changed is False
doc.name = "b"
assert doc.beanie_state.is_changed is True
assert doc.beanie_state.changes() == {"name": "b"}
doc.beanie_state.rollback()
assert doc.name == "a"
""",
            ),
            (
                "PullAll #44",
                """\
from beanie.operators import AddToSet, All, And, Bit, BitsAllClear, BitsAllSet, BitsAnyClear, BitsAnySet, Box, CurrentDate, ElemMatch, Eq, Exists, Expr, GT, GTE, GeoIntersects, GeoWithin, In, Inc, JsonSchema, LT, LTE, Max, Min, Mod, Mul, NE, Near, NearSphere, Nor, Not, NotIn, Or, Pop, Pull, PullAll, Push, RegEx, Rename, Set, SetOnInsert, Size, Text, Type, Unset

from beanie.exceptions import QueryError

assert dict(Eq(field='price', other=1)) == {'price': 1}
assert dict(NE(field='price', other=1)) == {'price': {'$ne': 1}}
assert dict(GT(field='price', other=1)) == {'price': {'$gt': 1}}
assert dict(GTE(field='price', other=1)) == {'price': {'$gte': 1}}
assert dict(LT(field='price', other=1)) == {'price': {'$lt': 1}}
assert dict(LTE(field='price', other=1)) == {'price': {'$lte': 1}}
assert dict(In(field='price', other=[1, 2])) == {'price': {'$in': [1, 2]}}
assert dict(NotIn(field='price', other=[1, 2])) == {'price': {'$nin': [1, 2]}}
assert dict(And({'a': 1}, {'b': 2})) == {'$and': [{'a': 1}, {'b': 2}]}
assert dict(Or({'a': 1}, {'b': 2})) == {'$or': [{'a': 1}, {'b': 2}]}
assert dict(Nor({'a': 1}, {'b': 2})) == {'$nor': [{'a': 1}, {'b': 2}]}
assert dict(Not(Or({"a": 1}))) == {'$nor': [{'a': 1}]}
assert dict(Exists(field='price', value=True)) == {'price': {'$exists': True}}
assert dict(Type(field='price', types='string')) == {'price': {'$type': 'string'}}
assert dict(Mod(field='price', divisor=5, remainder=0)) == {'price': {'$mod': [5, 0]}}
assert dict(RegEx(field='price', pattern='^a', options='i')) == {'price': {'$regex': '^a', '$options': 'i'}}
assert dict(All(field='price', values=['a', 'b'])) == {'price': {'$all': ['a', 'b']}}
assert dict(ElemMatch(field='price', expression={'$gt': 1})) == {'price': {'$elemMatch': {'$gt': 1}}}
assert dict(Size(field='price', num=2)) == {'price': {'$size': 2}}
assert dict(BitsAllSet(field='price', bitmask=6)) == {'price': {'$bitsAllSet': 6}}
assert dict(BitsAllClear(field='price', bitmask=6)) == {'price': {'$bitsAllClear': 6}}
assert dict(BitsAnySet(field='price', bitmask=6)) == {'price': {'$bitsAnySet': 6}}
assert dict(BitsAnyClear(field='price', bitmask=6)) == {'price': {'$bitsAnyClear': 6}}
assert dict(Expr(expression={'$gt': ['$a', '$b']})) == {'$expr': {'$gt': ['$a', '$b']}}
assert dict(JsonSchema(expression={'required': ['a']})) == {'$jsonSchema': {'required': ['a']}}
assert dict(Text(search='cat', language='en')) == {'$text': {'$search': 'cat', '$caseSensitive': False, '$language': 'en', '$diacriticSensitive': False}}
assert dict(GeoIntersects(field='loc', geo_type='Polygon', coordinates=[[0, 0], [1, 1]])) == {'loc': {'$geoIntersects': {'$geometry': {'type': 'Polygon', 'coordinates': [[0, 0], [1, 1]]}}}}
assert dict(GeoWithin(field='loc', geo_type='Polygon', coordinates=[[0, 0], [1, 1]])) == {'loc': {'$geoWithin': {'$geometry': {'type': 'Polygon', 'coordinates': [[0, 0], [1, 1]]}}}}
assert dict(Box(field='old', lower_left=[0, 0], upper_right=[1, 1])) == {'old': {'$geoWithin': {'$box': [[0, 0], [1, 1]]}}}
assert dict(Near(field='loc', longitude=1.0, latitude=2.0, max_distance=5.0)) == {'loc': {'$near': {'$geometry': {'type': 'Point', 'coordinates': [1.0, 2.0]}, '$maxDistance': 5.0}}}
assert dict(NearSphere(field='loc', longitude=1.0, latitude=2.0, max_distance=5.0)) == {'loc': {'$nearSphere': {'$geometry': {'type': 'Point', 'coordinates': [1.0, 2.0]}, '$maxDistance': 5.0}}}
assert dict(Set(expression={'price': 1})) == {'$set': {'price': 1}}
assert dict(Unset(expression={'seen': ''})) == {'$unset': {'seen': ''}}
assert dict(Inc(expression={'stock': 1})) == {'$inc': {'stock': 1}}
assert dict(Mul(expression={'price': 2})) == {'$mul': {'price': 2}}
assert dict(Min(expression={'price': 1})) == {'$min': {'price': 1}}
assert dict(Max(expression={'price': 1})) == {'$max': {'price': 1}}
assert dict(Rename(expression={'a': 'b'})) == {'$rename': {'a': 'b'}}
assert dict(CurrentDate(expression={'seen': True})) == {'$currentDate': {'seen': True}}
assert dict(SetOnInsert(expression={'stock': 1})) == {'$setOnInsert': {'stock': 1}}
assert dict(Bit(expression={'stock': {'and': 6}})) == {'$bit': {'stock': {'and': 6}}}
assert dict(Push(expression={'tags': 'x'})) == {'$push': {'tags': 'x'}}
assert dict(AddToSet(expression={'tags': 'x'})) == {'$addToSet': {'tags': 'x'}}
assert dict(Pop(expression={'tags': 1})) == {'$pop': {'tags': 1}}
assert dict(Pull(expression={'tags': 'x'})) == {'$pull': {'tags': 'x'}}
assert dict(PullAll(expression={'tags': ['x']})) == {'$pullAll': {'tags': ['x']}}

def refuses(call, error):
    try:
        call()
    except error:
        return True
    return False


assert refuses(lambda: dict(And()), QueryError)
assert refuses(lambda: dict(Or()), QueryError)
assert refuses(lambda: dict(Nor()), QueryError)
assert refuses(lambda: dict(Not(True)), QueryError)
assert refuses(lambda: dict(Not({"$gt": 1})), QueryError)
assert refuses(lambda: All("price", 5), TypeError)
assert Not(RfProduct.price > 1.5) == {"price": {"$not": {"$gt": 1.5}}}
""",
            ),
            (
                "MemcachedCache #45",
                """\
from datetime import timedelta

from beanie.cache.memcached import MemcachedCache
from beanie.cache.redis import RedisCache
from beanie.cache.valkey import ValkeyCache
from beanie.exceptions import CacheError

def refuses(call, error):
    try:
        call()
    except error:
        return True
    return False

for backend in (RedisCache, ValkeyCache, MemcachedCache):
    assert refuses(lambda: backend(object(), expiration_time=timedelta(0)), CacheError)
    assert refuses(lambda: backend(object(), expiration_time=5), TypeError)
assert refuses(lambda: MemcachedCache(object(), namespace="a b"), CacheError)
assert refuses(lambda: MemcachedCache(object(), namespace=""), CacheError)
assert refuses(lambda: MemcachedCache(object(), namespace=5), TypeError)
for backend in (RedisCache, ValkeyCache):
    # braces are the hash tag of a Redis Cluster key; the namespace must be
    # a name (BEANI-1776)
    for namespace in ("", "a b", "a{b}"):
        assert refuses(lambda: backend(object(), namespace=namespace), CacheError)
    assert refuses(lambda: backend(object(), namespace="shop:product"), CacheError)
""",
            ),
            (
                "Page #46",
                """\
from beanie.queries import Page

page = Page(items=[1, 2], limit=2, has_more=True, next="abc")
assert page.total is None
assert page.skip is None
assert page.items == [1, 2]
""",
            ),
            (
                "empty root #47",
                """\
from beanie import Document, init_beanie


class RfShapes(Document):
    class Settings:
        name = "rf_shapes"
        is_root = True


class RfCircle(RfShapes):
    radius: float


class RfSquare(RfShapes):
    side: float


await init_beanie(
    database=RfProduct.get_pymongo_collection().database,
    document_models=[RfShapes, RfCircle, RfSquare],
)
await RfCircle(radius=1.5).insert()
await RfSquare(side=2).insert()
shapes = await RfShapes.find(with_children=True).to_list()
assert {type(s) for s in shapes} == {RfCircle, RfSquare}
assert await RfShapes.find(with_children=True).count() == 2
assert RfShapes.beanie_model.collection_name == "rf_shapes"
stored = await RfShapes.get_pymongo_collection().find_one({"radius": 1.5})
assert stored["_class_id"] == "RfShapes.RfCircle"
""",
            ),
        ],
    ),
    "views.md": (
        """\
from beanie import Document, View
from beanie.fields import Link


class RfOwner(Document):
    name: str

    class Settings:
        name = "rfv_owner"


class RfItem(Document):
    name: str
    price: float
    owner: Link[RfOwner] | None = None

    class Settings:
        name = "rfv_item"


class RfCheap(View):
    name: str
    price_cents: int

    class Settings:
        source = RfItem
        name = "rfv_cheap"
        pipeline = [
            {"$match": {"price": {"$lt": 10}}},
            {
                "$project": {
                    "name": 1,
                    "price_cents": {"$toInt": {"$multiply": ["$price", 100]}},
                }
            },
        ]


class RfItemOwner(View):
    name: str
    owner: Link[RfOwner]

    class Settings:
        source = RfItem
        name = "rfv_item_owner"
        pipeline = [{"$project": {"name": 1, "owner": 1}}]
""",
        """\
ann = await RfOwner(name="Ann").insert()
await RfItem(name="Milka", price=5.5, owner=ann).insert()
await RfItem(name="Steak", price=20.0, owner=ann).insert()
""",
        [
            (
                "View #1",
                """\
cheap = await RfCheap.find().to_list()
assert [(c.name, c.price_cents) for c in cheap] == [("Milka", 550)]
assert await RfCheap.count() == 1
assert (await RfCheap.find(RfCheap.price_cents > 400).to_list())[0].name == "Milka"
assert await RfCheap.find_one(RfCheap.name == "Nothing") is None
total = await RfCheap.aggregate([{"$group": {"_id": None, "n": {"$sum": 1}}}]).to_list()
assert total == [{"_id": None, "n": 1}]
assert not hasattr(RfCheap, "get")
assert not hasattr(RfCheap, "insert")
""",
            ),
            (
                "View #2",
                """\
from pymongo.errors import WriteError

await RfItem(name="Gum", price=1.0).insert()
assert await RfCheap.count() == 2
collection = RfCheap.get_pymongo_collection()
try:
    await collection.insert_one({"name": "x"})
except WriteError:
    refused = True
assert refused
""",
            ),
            (
                "Связь в представлении #3",
                """\
item = (await RfItemOwner.find(fetch_links=True).sort("name").to_list())[0]
assert item.owner.name == "Ann"
""",
            ),
            (
                "Ограничение #4",
                """\
from beanie import init_beanie
from beanie.exceptions import NotSupportedError

database = RfItem.get_pymongo_collection().database
try:
    await init_beanie(database=database, document_models=[RfItem, RfOwner, RfCheap], fast_start=True)
except NotSupportedError:
    refused = True
assert refused
""",
            ),
            (
                "ViewChange #5",
                """\
from beanie import View, init_beanie
from beanie.documents import ViewChange
from beanie.exceptions import ViewChangedError


class RfCheapNew(View):
    name: str
    price_cents: int

    class Settings:
        source = RfItem
        name = "rfv_cheap"
        pipeline = [
            {"$match": {"price": {"$lt": 30}}},
            {"$project": {"name": 1, "price_cents": {"$toInt": {"$multiply": ["$price", 100]}}}},
        ]


database = RfItem.get_pymongo_collection().database
try:
    await init_beanie(database=database, document_models=[RfItem, RfOwner, RfCheapNew])
except ViewChangedError:
    refused = True
assert refused
await init_beanie(
    database=database,
    document_models=[RfItem, RfOwner, RfCheapNew],
    on_view_change=ViewChange.RECREATE,
)
assert await RfCheapNew.count() == 2
""",
            ),
            (
                "ViewChange #6",
                """\
from beanie import View, init_beanie
from beanie.documents import ViewChange


class RfCheapNew(View):
    name: str
    price_cents: int = 0

    class Settings:
        source = RfItem
        name = "rfv_cheap"
        pipeline = [{"$match": {"price": {"$lt": 30}}}]


database = RfItem.get_pymongo_collection().database
await init_beanie(
    database=database,
    document_models=[RfItem, RfOwner, RfCheapNew],
    on_view_change=ViewChange.WARN,
)
assert await RfCheapNew.count() == 1
""",
            ),
            (
                "ViewChange #7",
                """\
from beanie import View, init_beanie
from beanie.exceptions import ViewChangedError

database = RfItem.get_pymongo_collection().database
await database["rfv_plain"].insert_one({"x": 1})


class RfPlainView(View):
    x: int = 0

    class Settings:
        source = RfItem
        name = "rfv_plain"
        pipeline = [{"$match": {}}]


try:
    await init_beanie(database=database, document_models=[RfItem, RfOwner, RfPlainView])
except ViewChangedError:
    refused = True
assert refused
assert await database["rfv_plain"].count_documents({}) == 1
""",
            ),
        ],
    ),
}


CASES = [
    pytest.param(name, models, seed, code, id=f"{name}::{title}")
    for name, (models, seed, runs) in EMBEDDED.items()
    for title, code in runs
]


@pytest.mark.parametrize("name, models, seed, code", CASES)
async def test_the_example_runs_and_its_asserts_hold(name, models, seed, code):
    await run_example_code(
        code,
        models_code=models,
        seed_code=seed,
        module_prefix="reference",
        filename="<reference>",
    )
