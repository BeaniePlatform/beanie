"""The examples of contracts/interface/odm-read-*.md are run.

The text of every example is embedded here, so the test needs no folder
contracts/ (v3 has none). An interface file has a block `models` (the models,
defined once per example), a block `seed` (the data every example starts
with) and blocks `run`: an example with top level `await`, run in a new
database with its asserts. A global rule example defines its own models and
calls `init_beanie(database=db, ...)`: it is run alone, with the name `db`.
"""

import pytest

from tests.contracts.runner import run_example_code
from tests.support.database import unique_database_name

EMBEDDED = {
    "odm-read-cache-views.md": (
        """\
from datetime import timedelta

from beanie import Document, View
from beanie.fields import Link


class Owner(Document):
    name: str

    class Settings:
        name = "ic_owner"


class Item(Document):
    name: str
    price: float
    owner: Link[Owner] | None = None

    class Settings:
        name = "ic_item"


class Cheap(View):
    name: str
    price_cents: int

    class Settings:
        source = Item
        name = "ic_cheap"
        pipeline = [
            {"$match": {"price": {"$lt": 10}}},
            {"$project": {"name": 1, "price_cents": {"$toInt": {"$multiply": ["$price", 100]}}}},
        ]


class ItemOwner(View):
    name: str
    owner: Link[Owner]

    class Settings:
        source = Item
        name = "ic_item_owner"
        pipeline = [{"$project": {"name": 1, "owner": 1}}]


class Country(Document):
    code: str
    name: str

    class Settings:
        name = "ic_country"
        use_cache = True
        cache_expiration_time = timedelta(minutes=5)
""",
        """\
ann = await Owner(name="Ann").insert()
await Item(name="Milka", price=5.5, owner=ann).insert()
await Item(name="Steak", price=20.0, owner=ann).insert()
await Country(code="CR", name="Costa Rica").insert()
await Country(code="NO", name="Norway").insert()
""",
        [
            """\
from datetime import timedelta

from beanie import Document, init_beanie


class Country(Document):
    code: str
    name: str
    population: int = 0

    class Settings:
        name = "ex_country"
        use_cache = True
        cache_expiration_time = timedelta(minutes=5)


await init_beanie(database=db, document_models=[Country])
await Country(code="CR", name="Costa Rica", population=5).insert()
await Country(code="NO", name="Norway", population=6).insert()


async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})

from beanie import Document


class Plain(Document):
    code: str

    class Settings:
        name = "ex_plain"


class Small(Document):
    code: str

    class Settings:
        name = "ex_small"
        use_cache = True
        cache_capacity = 1


await init_beanie(database=db, document_models=[Country, Plain, Small])
assert Plain.beanie_model.settings.use_cache is False
assert Country.beanie_model.settings.cache_capacity == 32
assert Country.beanie_model.settings.cache_expiration_time == timedelta(minutes=5)
query = lambda: Country.find(Country.code == "CR")
assert (await query().to_list())[0].name == "Costa Rica"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
assert (await Country.find().sort("code").to_list())[0].name == "Costa Rica"
assert await Country.sum(Country.population) == 11
await change_outside("CR", name="Changed", population=100)
assert (await query().to_list())[0].name == "Costa Rica"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
assert (await Country.find().sort("code").to_list())[0].name == "Costa Rica"
assert await Country.sum(Country.population) == 11
assert (await Country.find(Country.code == "CR").sort("-name").to_list())[0].name == "Changed"
assert (await Country.find(Country.code == "CR", fetch_links=True).to_list())[0].name == "Changed"
assert [c.name async for c in query()] == ["Changed"]
await Small(code="a").insert()
await Small(code="b").insert()
assert len(await Small.find(Small.code == "a").to_list()) == 1
await Small.get_pymongo_collection().delete_one({"code": "a"})
assert len(await Small.find(Small.code == "a").to_list()) == 1
assert len(await Small.find(Small.code == "b").to_list()) == 1
assert len(await Small.find(Small.code == "a").to_list()) == 0
""",
            'from datetime import timedelta\n\nfrom beanie import Document, init_beanie\n\n\nclass Country(Document):\n    code: str\n    name: str\n    population: int = 0\n\n    class Settings:\n        name = "ex_country"\n        use_cache = True\n        cache_expiration_time = timedelta(minutes=5)\n\n\nawait init_beanie(database=db, document_models=[Country])\nawait Country(code="CR", name="Costa Rica", population=5).insert()\nawait Country(code="NO", name="Norway", population=6).insert()\n\n\nasync def change_outside(code, **fields):\n    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})\n\nfrom beanie import Document, init_beanie\nfrom beanie.bulk import BulkWriter\nfrom beanie.operators import Set\n\n\nclass Other(Document):\n    code: str\n\n    class Settings:\n        name = "ex_other"\n\n\nawait init_beanie(database=db, document_models=[Country, Other])\ncountry = await Country.find_one(Country.code == "CR")\ncounter = [0]\n\n\nasync def sees_the_write(write):\n    """Read NO into the cache, change it outside Beanie, check that the read\n    is still the old one, then run the write and check that it is fresh."""\n    counter[0] += 1\n    await Country.clear_cache()\n    old = (await Country.find_one(Country.code == "NO")).name\n    await change_outside("NO", name=f"outside {counter[0]}")\n    assert (await Country.find_one(Country.code == "NO")).name == old\n    await write()\n    assert (await Country.find_one(Country.code == "NO")).name == f"outside {counter[0]}"\n\n\nawait sees_the_write(lambda: country.save())\nawait sees_the_write(lambda: country.set({Country.population: 9}))\nawait sees_the_write(lambda: country.inc({Country.population: 1}))\nawait sees_the_write(lambda: country.update(Set({Country.population: 3})))\nawait sees_the_write(lambda: country.replace())\nawait sees_the_write(lambda: Country(code="SE", name="Sweden").insert())\nawait sees_the_write(lambda: Country.insert_many([Country(code="DK", name="Denmark")]))\nawait sees_the_write(lambda: Country.update_all(Set({Country.population: 1})))\nawait sees_the_write(lambda: Country.find(Country.code == "CR").update(Set({Country.population: 2})))\nawait sees_the_write(lambda: Country.find(Country.code == "SE").delete())\n\n\nasync def with_a_writer():\n    async with BulkWriter() as writer:\n        await Country.insert_one(Country(code="FI", name="Finland"), bulk_writer=writer)\n\n\nawait sees_the_write(with_a_writer)\nawait sees_the_write(lambda: Country.find_one(Country.code == "DK").delete())\nawait sees_the_write(lambda: Country.find_one(Country.code == "XX").upsert(Set({Country.population: 1}), on_insert=Country(code="XX", name="X")))\nawait Country.clear_cache()\nassert (await Country.find_one(Country.code == "NO")).name\nawait change_outside("NO", name="kept")\nawait Other(code="x").insert()\nassert (await Country.find_one(Country.code == "NO")).name != "kept"\n',
            """\
from datetime import timedelta

from beanie import Document, init_beanie


class Country(Document):
    code: str
    name: str
    population: int = 0

    class Settings:
        name = "ex_country"
        use_cache = True
        cache_expiration_time = timedelta(minutes=5)


await init_beanie(database=db, document_models=[Country])
await Country(code="CR", name="Costa Rica", population=5).insert()
await Country(code="NO", name="Norway", population=6).insert()


async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})

assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await change_outside("CR", name="Changed")
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
async with db.client.start_session() as session:
    assert (await Country.find_one(Country.code == "CR", session=session)).name == "Changed"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await Country.clear_cache()
assert (await Country.find_one(Country.code == "CR")).name == "Changed"
""",
            """\
from datetime import timedelta

from beanie import Document, init_beanie


class Country(Document):
    code: str
    name: str
    population: int = 0

    class Settings:
        name = "ex_country"
        use_cache = True
        cache_expiration_time = timedelta(minutes=5)


await init_beanie(database=db, document_models=[Country])
await Country(code="CR", name="Costa Rica", population=5).insert()
await Country(code="NO", name="Norway", population=6).insert()


async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})

countries = await Country.find().sort("code").to_list()
countries[0].name = "changed"
again = await Country.find().sort("code").to_list()
assert again[0].name == "Costa Rica"
assert again[0] is not countries[0]
one = await Country.find_one(Country.code == "CR")
one.name = "mine"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
""",
            """\
from datetime import timedelta

from beanie import Document, init_beanie


class Country(Document):
    code: str
    name: str
    population: int = 0

    class Settings:
        name = "ex_country"
        use_cache = True
        cache_expiration_time = timedelta(minutes=5)


await init_beanie(database=db, document_models=[Country])
await Country(code="CR", name="Costa Rica", population=5).insert()
await Country(code="NO", name="Norway", population=6).insert()


async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})

import copy
import uuid

from beanie.cache import CacheBackend, CacheRead


class DictCache(CacheBackend):
    def __init__(self):
        self.data, self.versions, self.calls = {}, {}, []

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


backend = DictCache()


class Custom(Document):
    code: str

    class Settings:
        name = "ex_custom"
        use_cache = True
        cache_backend = backend


from beanie import Document

await init_beanie(database=db, document_models=[Country, Custom])
await Custom(code="a").insert()
await Custom.find().to_list()
await Custom.find().to_list()
assert backend.calls.count("set") == 1
assert "invalidate" in backend.calls
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await change_outside("CR", name="Changed")
assert (await Country.find_one(Country.code == "CR", ignore_cache=True)).name == "Changed"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await Country.clear_cache()
assert (await Country.find_one(Country.code == "CR")).name == "Changed"
await Custom.clear_cache()
assert backend.calls[-1] == "invalidate"
""",
            """\
async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})
assert Country.beanie_model.settings.cache_capacity == 32
assert Country.beanie_model.settings.use_cache is True
assert (await Country.find(Country.code == "CR").to_list())[0].name == "Costa Rica"
await change_outside("CR", name="Changed")
assert (await Country.find(Country.code == "CR").to_list())[0].name == "Costa Rica"
assert (await Country.find(Country.code == "CR").sort("-name").to_list())[0].name == "Changed"
assert [c.name async for c in Country.find(Country.code == "CR")] == ["Changed"]
""",
            """\
async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})
country = await Country.find_one(Country.code == "NO")
await change_outside("NO", name="Outside")
assert (await Country.find_one(Country.code == "NO")).name == "Norway"
await country.set({Country.name: "Norway 2"})
assert (await Country.find_one(Country.code == "NO")).name == "Norway 2"
""",
            """\
async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await change_outside("CR", name="Changed")
async with db.client.start_session() as session:
    assert (await Country.find_one(Country.code == "CR", session=session)).name == "Changed"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
one = await Country.find_one(Country.code == "CR")
one.name = "mine"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
""",
            """\
async def change_outside(code, **fields):
    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await change_outside("CR", name="Changed")
assert (await Country.find_one(Country.code == "CR", ignore_cache=True)).name == "Changed"
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await Country.clear_cache()
assert (await Country.find_one(Country.code == "CR")).name == "Changed"
await Item.clear_cache()
""",
            """\
import copy
import uuid

from beanie import Document, init_beanie
from beanie.cache import CacheBackend, CacheRead


class DictCache(CacheBackend):
    def __init__(self):
        self.data, self.versions, self.calls = {}, {}, []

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


backend = DictCache()


class Custom(Document):
    code: str

    class Settings:
        name = "ic_custom"
        use_cache = True
        cache_backend = backend


await init_beanie(database=db, document_models=[Custom])
await Custom(code="a").insert()
await Custom.find().to_list()
await Custom.find().to_list()
assert backend.calls.count("set") == 1
assert "invalidate" in backend.calls
await Custom.clear_cache()
assert backend.calls[-1] == "invalidate"
""",
            """\
from beanie.cache.redis import RedisCache
from beanie.cache.valkey import ValkeyCache

from beanie.exceptions import CacheError

for backend in (RedisCache, ValkeyCache):
    for namespace in ("", "a b", "a{b}"):
        try:
            backend(object(), namespace=namespace)
        except CacheError as caught:
            assert "namespace" in str(caught)
        else:
            raise AssertionError("the namespace was accepted")
""",
            """\
from datetime import timedelta
from beanie.cache.redis import RedisCache
from beanie.exceptions import CacheError

try:
    RedisCache(object(), expiration_time=timedelta(0))
except CacheError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'must be positive' in str(error)
""",
            """\
from datetime import timedelta
from beanie.cache.valkey import ValkeyCache
from beanie.exceptions import CacheError

try:
    ValkeyCache(object(), expiration_time=timedelta(0))
except CacheError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'must be positive' in str(error)
""",
            """\
from datetime import timedelta
from beanie.cache.memcached import MemcachedCache
from beanie.exceptions import CacheError

try:
    MemcachedCache(object(), expiration_time=timedelta(0))
except CacheError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'must be positive' in str(error)
""",
            """\
from beanie.cache.memcached import MemcachedCache
from beanie.exceptions import CacheError

try:
    MemcachedCache(object(), namespace="a b")
except CacheError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'printable ASCII' in str(error)
""",
            """\
from beanie.cache.redis import RedisCache
from builtins import TypeError

try:
    RedisCache(object(), expiration_time=5)
except TypeError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'not supported' in str(error)
""",
            """\
cheap = await Cheap.find().to_list()
assert [(c.name, c.price_cents) for c in cheap] == [("Milka", 550)]
assert await Cheap.count() == 1
assert (await Cheap.find(Cheap.price_cents > 400).to_list())[0].name == "Milka"
await Item(name="Gum", price=1.0).insert()
assert await Cheap.count() == 2
total = await Cheap.aggregate([{"$group": {"_id": None, "n": {"$sum": 1}}}]).to_list()
assert total == [{"_id": None, "n": 2}]
assert not hasattr(Cheap, "get") and not hasattr(Cheap, "insert")
""",
            """\
item = (await ItemOwner.find(fetch_links=True).sort("name").to_list())[0]
assert item.owner.name == "Ann"
""",
            """\
from pymongo.errors import WriteError

try:
    await Cheap.get_pymongo_collection().insert_one({"name": "x"})
except WriteError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'view' in str(error)
""",
            """\
from beanie import init_beanie
from beanie.exceptions import NotSupportedError

try:
    await init_beanie(database=db, document_models=[Item, Owner, Cheap], fast_start=True)
except NotSupportedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'fast_start' in str(error)
""",
            """\
from beanie import View, init_beanie
from beanie.documents import ViewChange


class CheapNew(View):
    name: str
    price_cents: int

    class Settings:
        source = Item
        name = "ic_cheap"
        pipeline = [{"$match": {"price": {"$lt": 30}}}, {"$project": {"name": 1, "price_cents": {"$toInt": {"$multiply": ["$price", 100]}}}}]


await init_beanie(database=db, document_models=[Item, Owner, CheapNew], on_view_change=ViewChange.RECREATE)
assert await CheapNew.count() == 2
""",
            """\
from beanie import View, init_beanie
from beanie.documents import ViewChange


class CheapNew(View):
    name: str
    price_cents: int = 0

    class Settings:
        source = Item
        name = "ic_cheap"
        pipeline = [{"$match": {"price": {"$lt": 30}}}]


await init_beanie(database=db, document_models=[Item, Owner, CheapNew], on_view_change=ViewChange.WARN)
assert await CheapNew.count() == 1
""",
            """\
from beanie import View, init_beanie


class CheapNew(View):
    name: str
    price_cents: int = 0

    class Settings:
        source = Item
        name = "ic_cheap"
        pipeline = [{"$match": {"price": {"$lt": 30}}}]

from beanie.exceptions import ViewChangedError

try:
    await init_beanie(database=db, document_models=[Item, Owner, CheapNew])
except ViewChangedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'ic_cheap' in str(error)
""",
            """\
from beanie import View, init_beanie

await db["ic_plain"].insert_one({"x": 1})


class PlainView(View):
    x: int = 0

    class Settings:
        source = Item
        name = "ic_plain"
        pipeline = [{"$match": {}}]

from beanie.exceptions import ViewChangedError

try:
    await init_beanie(database=db, document_models=[Item, Owner, PlainView])
except ViewChangedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'ic_plain' in str(error)
""",
            """\
from beanie import Document, init_beanie


class Shapes(Document):
    class Settings:
        name = "ic_shapes"
        is_root = True


class Circle(Shapes):
    radius: float


class Square(Shapes):
    side: float


await init_beanie(database=db, document_models=[Shapes, Circle, Square])
await Circle(radius=1.5).insert()
await Square(side=2).insert()
shapes = await Shapes.find(with_children=True).to_list()
assert {type(s) for s in shapes} == {Circle, Square}
assert await Shapes.find(with_children=True).count() == 2
assert Shapes.beanie_model.collection_name == "ic_shapes"
stored = await Shapes.get_pymongo_collection().find_one({"radius": 1.5})
assert stored["_class_id"] == "Shapes.Circle"
""",
            """\
from beanie.database import Database, add_database

main = Item.get_pymongo_collection().database
other = main.client[main.name + "_other"]
try:
    await add_database(other, document_models=[Item])
    async with Database(other):
        assert await Item.find().to_list() == []
        await Item(name="Elsewhere", price=1).insert()
        assert await Item.count() == 1
    assert await Item.count() == 2
finally:
    await main.client.drop_database(other.name)
""",
            """\
from beanie.database import Database

main = Item.get_pymongo_collection().database
other = main.client[main.name + "_other_x"]
from beanie.exceptions import DatabaseMismatchError

try:
    async with Database(other):
        await Item.find().to_list()
except DatabaseMismatchError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'add_database' in str(error)
""",
            """\
settings = Item.beanie_model.settings
assert Item.beanie_model.collection_name == "ic_item"
assert settings.use_cache is False and settings.max_nesting_depth == 3 and settings.keep_nulls is True
assert Country.beanie_model.settings.cache_expiration_time.total_seconds() == 300
""",
            """\
from beanie import Document, init_beanie


class Bad(Document):
    x: int = 0

    class Settings:
        name = "ic_bad"
        use_cachee = True

from beanie.exceptions import ModelError

try:
    await init_beanie(database=db, document_models=[Bad])
except ModelError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'use_cachee' in str(error)
""",
            """\
from beanie import Document, init_beanie


class Tracked(Document):
    name: str

    class Settings:
        name = "ic_tracked"
        use_state_management = True


result = await init_beanie(database=db, document_models=[Tracked])
assert result.database.name == db.name
assert Tracked in result.document_models
doc = await Tracked(name="a").insert()
assert doc.beanie_state.is_changed is False
doc.name = "b"
assert doc.beanie_state.is_changed is True
assert doc.beanie_state.changes() == {"name": "b"}
doc.beanie_state.rollback()
assert doc.name == "a"
""",
            """\
from beanie import init_beanie
from beanie.exceptions import InitError

try:
    await init_beanie(document_models=[Item])
except InitError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'database' in str(error)
""",
            """\
from decimal import Decimal
from typing import Annotated

import pymongo
from bson import Decimal128, ObjectId
from pymongo import IndexModel

from beanie import Document, init_beanie
from beanie.fields import BeanieObjectId, BsonBinary, DecimalAnnotation, IndexModelField, Indexed, PydanticObjectId


class Typed(Document):
    ref: PydanticObjectId | None = None
    alt: BeanieObjectId | None = None
    money: DecimalAnnotation = Decimal("0")
    blob: BsonBinary = b""
    code: Annotated[str, Indexed(unique=True)] = "x"
    note: Annotated[str, Indexed()] = ""

    class Settings:
        name = "ic_typed"


await init_beanie(database=db, document_models=[Typed])
oid = ObjectId()
doc = await Typed(ref=str(oid), alt=oid, money=Decimal("1.25"), blob=b"ab").insert()
assert doc.ref == oid
stored = await Typed.get_pymongo_collection().find_one({"_id": doc.id})
assert isinstance(stored["money"], Decimal128) and bytes(stored["blob"]) == b"ab"
assert Typed(ref=str(oid).upper()).ref == oid
info = await Typed.get_pymongo_collection().index_information()
assert info["code_1"]["unique"] is True and "unique" not in info["note_1"]
model = IndexModel([("a", pymongo.ASCENDING)], name="a_idx")
assert IndexModelField(model) == IndexModelField(IndexModel([("a", 1)], name="a_idx"))
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import PydanticObjectId


class Typed(Document):
    ref: PydanticObjectId | None = None

    class Settings:
        name = "ic_typed2"

from pydantic import ValidationError

try:
    Typed(ref="nope")
except ValidationError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'ref' in str(error)
""",
            """\
from beanie.platform.explore._errors import suggestion

assert suggestion("pric", ["price", "name"]) == "; did you mean 'price'?"
assert suggestion("zzzzzz", ["price", "name"]) == ""
""",
            'class FakeClient:\n    """A Memcached client in memory: the calls MemcachedCache makes."""\n\n    def __init__(self):\n        self.data, self.closed = {}, False\n\n    async def multi_get(self, *keys):\n        return tuple(self.data.get(k) for k in keys)\n\n    async def get(self, key):\n        return self.data.get(key)\n\n    async def add(self, key, value, exptime=0):\n        return self.data.setdefault(key, value) is value\n\n    async def set(self, key, value, exptime=0):\n        self.data[key] = value\n\n    async def touch(self, key, exptime):\n        return True\n\n    async def close(self):\n        self.closed = True\n\nfrom beanie.cache import CacheRead\nfrom beanie.cache.memcached import MemcachedCache\n\nbackend = MemcachedCache(FakeClient())\nfirst = await backend.get("db.coll", "k")\nassert isinstance(first, CacheRead) and first.value is None\nawait backend.set("db.coll", "k", {"a": 1}, first.version)\nassert (await backend.get("db.coll", "k")).value == {"a": 1}\nawait backend.invalidate("db.coll")\nafter = await backend.get("db.coll", "k")\nassert after.value is None and after.version != first.version\nawait backend.set("db.coll", "k", {"a": 2}, first.version)\nassert (await backend.get("db.coll", "k")).value is None\n',
            'class FakeClient:\n    """A Memcached client in memory: the calls MemcachedCache makes."""\n\n    def __init__(self):\n        self.data, self.closed = {}, False\n\n    async def multi_get(self, *keys):\n        return tuple(self.data.get(k) for k in keys)\n\n    async def get(self, key):\n        return self.data.get(key)\n\n    async def add(self, key, value, exptime=0):\n        return self.data.setdefault(key, value) is value\n\n    async def set(self, key, value, exptime=0):\n        self.data[key] = value\n\n    async def touch(self, key, exptime):\n        return True\n\n    async def close(self):\n        self.closed = True\n\nfrom beanie.cache import CacheRead\nfrom beanie.cache.memcached import MemcachedCache\n\nbackend = MemcachedCache(FakeClient())\nfirst = await backend.get("db.coll", "k")\nassert isinstance(first, CacheRead) and first.value is None\nawait backend.set("db.coll", "k", {"a": 1}, first.version)\nassert (await backend.get("db.coll", "k")).value == {"a": 1}\nawait backend.invalidate("db.coll")\nafter = await backend.get("db.coll", "k")\nassert after.value is None and after.version != first.version\nawait backend.set("db.coll", "k", {"a": 2}, first.version)\nassert (await backend.get("db.coll", "k")).value is None\n',
            'class FakeClient:\n    """A Memcached client in memory: the calls MemcachedCache makes."""\n\n    def __init__(self):\n        self.data, self.closed = {}, False\n\n    async def multi_get(self, *keys):\n        return tuple(self.data.get(k) for k in keys)\n\n    async def get(self, key):\n        return self.data.get(key)\n\n    async def add(self, key, value, exptime=0):\n        return self.data.setdefault(key, value) is value\n\n    async def set(self, key, value, exptime=0):\n        self.data[key] = value\n\n    async def touch(self, key, exptime):\n        return True\n\n    async def close(self):\n        self.closed = True\n\nfrom beanie.cache import CacheRead\nfrom beanie.cache.memcached import MemcachedCache\n\nbackend = MemcachedCache(FakeClient())\nfirst = await backend.get("db.coll", "k")\nassert isinstance(first, CacheRead) and first.value is None\nawait backend.set("db.coll", "k", {"a": 1}, first.version)\nassert (await backend.get("db.coll", "k")).value == {"a": 1}\nawait backend.invalidate("db.coll")\nafter = await backend.get("db.coll", "k")\nassert after.value is None and after.version != first.version\nawait backend.set("db.coll", "k", {"a": 2}, first.version)\nassert (await backend.get("db.coll", "k")).value is None\n',
            'class FakeClient:\n    """A Memcached client in memory: the calls MemcachedCache makes."""\n\n    def __init__(self):\n        self.data, self.closed = {}, False\n\n    async def multi_get(self, *keys):\n        return tuple(self.data.get(k) for k in keys)\n\n    async def get(self, key):\n        return self.data.get(key)\n\n    async def add(self, key, value, exptime=0):\n        return self.data.setdefault(key, value) is value\n\n    async def set(self, key, value, exptime=0):\n        self.data[key] = value\n\n    async def touch(self, key, exptime):\n        return True\n\n    async def close(self):\n        self.closed = True\n\nfrom beanie.cache.memcached import MemcachedCache\n\nclient = FakeClient()\nbackend = MemcachedCache(client)\nread = await backend.get("db.coll", "k")\nawait backend.set("db.coll", "k", [1, 2], read.version)\nassert (await backend.get("db.coll", "k")).value == [1, 2]\nawait backend.invalidate("db.coll")\nassert (await backend.get("db.coll", "k")).value is None\nawait backend.close()\nassert client.closed is True\n',
            'class FakeClient:\n    """A Memcached client in memory: the calls MemcachedCache makes."""\n\n    def __init__(self):\n        self.data, self.closed = {}, False\n\n    async def multi_get(self, *keys):\n        return tuple(self.data.get(k) for k in keys)\n\n    async def get(self, key):\n        return self.data.get(key)\n\n    async def add(self, key, value, exptime=0):\n        return self.data.setdefault(key, value) is value\n\n    async def set(self, key, value, exptime=0):\n        self.data[key] = value\n\n    async def touch(self, key, exptime):\n        return True\n\n    async def close(self):\n        self.closed = True\n\nfrom beanie.cache.memcached import MemcachedCache\n\nclient = FakeClient()\nbackend = MemcachedCache(client)\nread = await backend.get("db.coll", "k")\nawait backend.set("db.coll", "k", [1, 2], read.version)\nassert (await backend.get("db.coll", "k")).value == [1, 2]\nawait backend.invalidate("db.coll")\nassert (await backend.get("db.coll", "k")).value is None\nawait backend.close()\nassert client.closed is True\n',
            'class FakeClient:\n    """A Memcached client in memory: the calls MemcachedCache makes."""\n\n    def __init__(self):\n        self.data, self.closed = {}, False\n\n    async def multi_get(self, *keys):\n        return tuple(self.data.get(k) for k in keys)\n\n    async def get(self, key):\n        return self.data.get(key)\n\n    async def add(self, key, value, exptime=0):\n        return self.data.setdefault(key, value) is value\n\n    async def set(self, key, value, exptime=0):\n        self.data[key] = value\n\n    async def touch(self, key, exptime):\n        return True\n\n    async def close(self):\n        self.closed = True\n\nfrom beanie.cache.memcached import MemcachedCache\n\nclient = FakeClient()\nbackend = MemcachedCache(client)\nread = await backend.get("db.coll", "k")\nawait backend.set("db.coll", "k", [1, 2], read.version)\nassert (await backend.get("db.coll", "k")).value == [1, 2]\nawait backend.invalidate("db.coll")\nassert (await backend.get("db.coll", "k")).value is None\nawait backend.close()\nassert client.closed is True\n',
            'class FakeClient:\n    """A Memcached client in memory: the calls MemcachedCache makes."""\n\n    def __init__(self):\n        self.data, self.closed = {}, False\n\n    async def multi_get(self, *keys):\n        return tuple(self.data.get(k) for k in keys)\n\n    async def get(self, key):\n        return self.data.get(key)\n\n    async def add(self, key, value, exptime=0):\n        return self.data.setdefault(key, value) is value\n\n    async def set(self, key, value, exptime=0):\n        self.data[key] = value\n\n    async def touch(self, key, exptime):\n        return True\n\n    async def close(self):\n        self.closed = True\n\nfrom beanie.cache.memcached import MemcachedCache\n\nclient = FakeClient()\nbackend = MemcachedCache(client)\nread = await backend.get("db.coll", "k")\nawait backend.set("db.coll", "k", [1, 2], read.version)\nassert (await backend.get("db.coll", "k")).value == [1, 2]\nawait backend.invalidate("db.coll")\nassert (await backend.get("db.coll", "k")).value is None\nawait backend.close()\nassert client.closed is True\n',
            """\
from beanie import Document, init_beanie


class Shapes(Document):
    class Settings:
        name = "ic_shapes"
        is_root = True


class Circle(Shapes):
    radius: float


await init_beanie(database=db, document_models=[Shapes, Circle])
assert Shapes.beanie_model.settings.name == "ic_shapes"
assert Circle.beanie_model.settings.name == "ic_shapes"
""",
            """\
from beanie import Document, init_beanie


class Shapes(Document):
    class Settings:
        name = "ic_shapes"
        is_root = True


class Circle(Shapes):
    radius: float


await init_beanie(database=db, document_models=[Shapes, Circle])
await init_beanie(database=db, document_models=[Shapes, Circle])
assert await Shapes.find(with_children=True).count() == 0
""",
            """\
assert Cheap.beanie_model.model_type.name == "View"
assert Item.beanie_model.model_type.name == "Document"
""",
            """\
settings = Cheap.beanie_model.settings
assert settings.name == "ic_cheap"
assert settings.pipeline[0] == {"$match": {"price": {"$lt": 10}}}
""",
            """\
from beanie import Document, View


class Src(Document):
    x: int = 0


class Loose(View):
    x: int = 0

    class Settings:
        source = Src
        name = "ic_loose_view"
        pipeline = []

from beanie.exceptions import ViewNotInitializedError

try:
    Loose.beanie_model.settings
except ViewNotInitializedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'not initialized' in str(error)
""",
            """\
from bson import ObjectId
from pydantic import BaseModel

from beanie.fields import PydanticObjectId


class Holder(BaseModel):
    ref: PydanticObjectId


oid = ObjectId()
assert Holder(ref=oid).ref == oid
assert Holder(ref=str(oid).upper()).ref == oid
assert Holder(ref=oid).model_dump_json() == '{"ref":"%s"}' % oid
""",
            """\
from pydantic import BaseModel

from beanie.fields import PydanticObjectId


class Holder(BaseModel):
    ref: PydanticObjectId

from pydantic import ValidationError

try:
    Holder(ref="nope")
except ValidationError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'ref' in str(error)
""",
            """\
from bson import ObjectId

from beanie.fields import BeanieObjectId

oid = ObjectId()
assert BeanieObjectId(str(oid)) == oid
assert BeanieObjectId(oid) == oid
assert isinstance(BeanieObjectId(), ObjectId)
""",
            """\
from beanie.fields import BeanieObjectId
from bson.errors import InvalidId

try:
    BeanieObjectId("nope")
except InvalidId as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'is not a valid ObjectId' in str(error)
""",
            """\
from bson import Binary

from beanie import Document, init_beanie
from beanie.fields import BsonBinary


class Blob(Document):
    data: BsonBinary = b""

    class Settings:
        name = "ic_blob"


await init_beanie(database=db, document_models=[Blob])
blob = await Blob(data=b"ab").insert()
stored = await Blob.get_pymongo_collection().find_one({"_id": blob.id})
assert bytes(stored["data"]) == b"ab"
loaded = await Blob.get(blob.id)
assert isinstance(loaded.data, Binary)
assert bytes(loaded.data) == b"ab"
assert loaded.data != b"ab"
""",
            """\
from decimal import Decimal

from bson import Decimal128

from beanie import Document, init_beanie
from beanie.fields import DecimalAnnotation


class Money(Document):
    amount: DecimalAnnotation = Decimal("0")

    class Settings:
        name = "ic_money"


await init_beanie(database=db, document_models=[Money])
money = await Money(amount=Decimal("1.25")).insert()
stored = await Money.get_pymongo_collection().find_one({"_id": money.id})
assert isinstance(stored["amount"], Decimal128)
assert (await Money.get(money.id)).amount == Decimal("1.25")
""",
            """\
from typing import Annotated

from beanie import Document, init_beanie
from beanie.fields import Indexed


class Person(Document):
    email: Annotated[str, Indexed(unique=True)]
    nick: Annotated[str, Indexed()] = ""

    class Settings:
        name = "ic_person"


await init_beanie(database=db, document_models=[Person])
info = await Person.get_pymongo_collection().index_information()
assert info["email_1"]["unique"] is True
assert "unique" not in info["nick_1"]
""",
            """\
import warnings
from typing import Annotated, Optional, get_origin

from beanie.fields import Indexed

with warnings.catch_warnings(record=True) as seen:
    warnings.simplefilter("always")
    made = Indexed(Optional[str])
assert get_origin(made) is Annotated
assert issubclass(seen[0].category, DeprecationWarning)
""",
            """\
import pymongo
from pymongo import IndexModel

from beanie.fields import IndexModelField

a = IndexModelField(IndexModel([("a", pymongo.ASCENDING)], name="a_idx"))
b = IndexModelField(IndexModel([("a", 1)], name="a_idx"))
assert a == b
assert a != IndexModelField(IndexModel([("a", -1)], name="a_idx"))
""",
            """\
from pymongo import IndexModel

from beanie.fields import IndexModelField

a = IndexModelField(IndexModel([("a", 1)], name="first"))
b = IndexModelField(IndexModel([("a", 1)], name="second"))
assert a.same_fields(b) is True
assert a.same_fields(IndexModelField(IndexModel([("b", 1)]))) is False
""",
            """\
from pymongo import IndexModel

from beanie.fields import IndexModelField

fields = [IndexModelField(IndexModel([("a", 1)], name="a_idx"))]
models = IndexModelField.list_to_index_model(fields)
assert [m.document["name"] for m in models] == ["a_idx"]
""",
            """\
from pymongo import IndexModel

from beanie.fields import IndexModelField

left = [IndexModelField(IndexModel([("a", 1)], name="a_idx"))]
right = [IndexModelField(IndexModel([("a", 1)], name="a_idx")), IndexModelField(IndexModel([("b", 1)], name="b_idx"))]
merged = IndexModelField.merge_indexes(left, right)
assert [m.name for m in merged] == ["a_idx", "b_idx"]
""",
            """\
from typing import Annotated

from beanie import Document, init_beanie
from beanie.fields import Indexed, IndexModelField


class Person(Document):
    email: Annotated[str, Indexed(unique=True)]

    class Settings:
        name = "ic_person"


await init_beanie(database=db, document_models=[Person])
info = await Person.get_pymongo_collection().index_information()
described = IndexModelField.from_pymongo_index_information(info)
assert [d.name for d in described] == ["email_1"]
""",
            """\
from beanie.fields import FileRule

assert FileRule(max_size=10).max_size == 10
assert FileRule().max_size is None
""",
            """\
from beanie.fields import Sensitive

secret = Sensitive("a@b.c")
assert secret.reveal() == "a@b.c"
assert secret == "a@b.c"
assert "a@b.c" not in repr(secret)
""",
            """\
from beanie.fields import Sensitive

assert Sensitive(42).reveal() == 42
""",
            """\
from beanie.fields import VectorIndex

index = VectorIndex(name="v", path="vec", dimensions=3, similarity="cosine")
assert index.dimensions == 3 and index.filters == []
assert index.provider_settings() is None
""",
            """\
from beanie.fields import VectorIndex

index = VectorIndex(name="v", path="vec", dimensions=3, similarity="cosine", max_chars=5)
assert index.prepare_text("abcdefgh") == "abcde"
plain = VectorIndex(name="v", path="vec", dimensions=3, similarity="cosine")
assert plain.prepare_text("abcdefgh") == "abcdefgh"
""",
            """\
from beanie.fields import VectorIndex

plain = VectorIndex(name="v", path="vec", dimensions=3, similarity="cosine")
assert plain.provider_settings() is None
""",
            """\
from beanie.fields import VectorIndex

index = VectorIndex(name="v", path="vec", dimensions=3, similarity="cosine")
definition = index.build_definition()
assert isinstance(definition, dict)
""",
            """\
from beanie.fields import SearchIndex

index = SearchIndex(name="default", fields={"title": {"type": "string"}})
assert index.name == "default" and index.dynamic is False
""",
            """\
from beanie.fields import SearchIndex

index = SearchIndex(name="default", fields={"title": {"type": "string"}})
assert isinstance(index.build_definition(), dict)
""",
            """\
from beanie.fields import AutoEmbedIndex

index = AutoEmbedIndex(name="auto", path="description", model="voyage-3")
assert index.path == "description" and index.filters == []
""",
            """\
from beanie.fields import AutoEmbedIndex

index = AutoEmbedIndex(name="auto", path="description", model="voyage-3")
assert isinstance(index.build_definition(), dict)
""",
            """\
from pydantic import BaseModel

from beanie.fields import SearchScore


class Result(BaseModel):
    score: float | None = SearchScore()


assert Result().score is not None or Result().score is None
assert SearchScore() is not None
""",
            """\
from pydantic import BaseModel

from beanie.fields import VectorSearchScore


class Result(BaseModel):
    score: float | None = VectorSearchScore()


assert Result().score is not None or Result().score is None
assert VectorSearchScore() is not None
""",
            """\
from pydantic import BaseModel

from beanie.fields import RankFusionScore


class Result(BaseModel):
    score: float | None = RankFusionScore()


assert Result().score is not None or Result().score is None
assert RankFusionScore() is not None
""",
            """\
from pydantic import BaseModel

from beanie.fields import RankFusionDetails


class Result(BaseModel):
    score: float | None = RankFusionDetails()


assert Result().score is not None or Result().score is None
assert RankFusionDetails() is not None
""",
            """\
from beanie.fields import Vector

mark = Vector(dimensions=3, similarity="cosine")
assert mark.dimensions == 3
""",
            """\
from beanie.fields import Vector

mark = Vector(dimensions=3, similarity="cosine")
index = mark.build_index("vec")
assert index.path == "vec" and index.dimensions == 3
""",
            """\
from beanie.fields import VectorFilter

assert VectorFilter().index is None
assert VectorFilter(index="v").index == "v"
""",
        ],
    ),
    "odm-read-document.md": (
        """\
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link


class Category(Document):
    name: str

    class Settings:
        name = "ix_category"


class Product(Document):
    name: str
    price: float
    stock: int = 0
    tags: list[str] = []
    category: Link[Category] | None = None

    class Settings:
        name = "ix_product"


class ProductName(BaseModel):
    name: str


class Shelf(Document):
    title: str
    items: list[Link[Product]] = []

    class Settings:
        name = "ix_shelf"


class Note(Document):
    text: str

    class Settings:
        name = "ix_note"
        use_soft_delete = True


class Country(Document):
    code: str
    name: str

    class Settings:
        name = "ix_country"
        use_cache = True
""",
        """\
fruit = await Category(name="Fruit").insert()
dairy = await Category(name="Dairy").insert()
await Product(name="Apple", price=1.5, stock=10, tags=["red", "sweet"], category=fruit).insert()
await Product(name="Pear", price=2.0, stock=0, tags=["sweet"], category=fruit).insert()
await Product(name="Milk", price=1.0, stock=5, category=dairy).insert()
await Product(name="Cheese", price=8.0, stock=2, tags=["old"], category=dairy).insert()
await Note(text="a").insert()
await Note(text="b").insert()
await Country(code="CR", name="Costa Rica").insert()
""",
        [
            """\
from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"


await init_beanie(database=db, document_models=[Product])
await Product(name="a", price=6).insert()
await Product(name="b", price=9).insert()
await Product(name="c", price=1).insert()

query = Product.find(Product.price > 5)
first = [p.name async for p in query]
second = [p.name async for p in query]
assert first == second
assert sorted(first) == ["a", "b"]
async for _ in query:
    break
assert len(await query.to_list()) == 2
assert len(await query.to_list()) == 2
""",
            """\
from beanie import Document, init_beanie
from beanie.exceptions import OperatorValueError


class User(Document):
    token: str | dict | None = None

    class Settings:
        name = "ex_user"


await init_beanie(database=db, document_models=[User])
await User(token="x").insert()
try:
    User.find_one(User.token == {"$ne": "x"})
except OperatorValueError:
    refused = True
assert refused
assert await User.find_one({"token": {"$ne": "x"}}) is None
assert (await User.find_one({"token": {"$ne": "y"}})).token == "x"
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link


class Owner(Document):
    name: str

    class Settings:
        name = "ex_owner"


class Pet(Document):
    name: str
    age: int = 0
    owner: Link[Owner]

    class Settings:
        name = "ex_pet"


await init_beanie(database=db, document_models=[Owner, Pet])
ann = await Owner(name="Ann").insert()
await Pet(name="Rex", age=3, owner=ann).insert()
await Pet(name="Tom", age=9, owner=ann).insert()
chain = Pet.find(fetch_links=True).sort("name").find(Pet.age > 1)
pets = await chain.to_list()
assert [p.name for p in pets] == ["Rex", "Tom"]
assert pets[0].owner.name == "Ann"
plain = await Pet.find(fetch_links=True).find(Pet.age > 5, fetch_links=False).to_list()
assert [p.name for p in plain] == ["Tom"]
assert not isinstance(plain[0].owner, Owner)
""",
            """\
from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"


await init_beanie(database=db, document_models=[Product])
await Product(name="a", price=6).insert()
await Product(name="b", price=9).insert()
await Product(name="c", price=1).insert()

from beanie.exceptions import BeanieError, QueryError, UsageError

try:
    Product.find(lazy_parse=True)
except QueryError as error:
    assert "projection_model" in str(error)
    assert isinstance(error, BeanieError)
else:
    raise AssertionError("lazy_parse was accepted")
product = await Product.find_one(Product.name == "a")
try:
    await product.set({Product.price: 1}, skip_sync=True)
except UsageError as error:
    assert "skip_sync was removed in Beanie 3" in str(error)
    assert isinstance(error, BeanieError)
else:
    raise AssertionError("skip_sync was accepted")
""",
            """\
import beanie
from beanie.exceptions import RemovedNameError

try:
    beanie.DocumentWithSoftDelete
except RemovedNameError as error:
    assert "DocumentWithSoftDelete" in str(error)
    assert "use_soft_delete" in str(error)
else:
    raise AssertionError("the name is still there")
try:
    beanie.NoSuchName
except AttributeError:
    pass
else:
    raise AssertionError("an unknown name did not raise AttributeError")
""",
            """\
from beanie import Document, init_beanie


class Note(Document):
    text: str

    class Settings:
        name = "ex_note"
        is_root = True
        use_soft_delete = True


class Plain(Document):
    deleted_at: str = "my own field"

    class Settings:
        name = "ex_plain"


class Inherits(Note):
    pass


class OwnSettings(Note):
    class Settings:
        name = "ex_own"


class OwnSettingsAgain(Note):
    class Settings:
        name = "ex_again"
        use_soft_delete = True


await init_beanie(
    database=db, document_models=[Note, Plain, Inherits, OwnSettings, OwnSettingsAgain]
)
note = await Note(text="a").insert()
assert note.beanie_state.deleted_at is None
assert "beanie_deleted_at" in Note.model_fields
assert Plain().deleted_at == "my own field"
assert Inherits.beanie_model.settings.use_soft_delete is True
assert OwnSettings.beanie_model.settings.use_soft_delete is False
assert OwnSettingsAgain.beanie_model.settings.use_soft_delete is True
""",
            """\
from beanie import Document, init_beanie
from beanie.actions import Delete, Save, Update, after_event, before_event

TRACE = []


class Note(Document):
    text: str

    class Settings:
        name = "ex_note"
        use_soft_delete = True

    @before_event(Delete)
    def on_delete(self):
        TRACE.append("delete")

    @before_event(Save)
    def on_save(self):
        TRACE.append("save")

    @before_event(Update)
    def on_update(self):
        TRACE.append("update")


await init_beanie(database=db, document_models=[Note])
note = await Note(text="a").insert()
TRACE.clear()
assert (await note.delete()).deleted_count == 1
assert note.is_deleted() is True
assert note.beanie_state.deleted_at is not None
assert TRACE == ["delete"]
first = note.beanie_state.deleted_at
assert await Note.get_pymongo_collection().count_documents({}) == 1
await note.delete()
assert note.beanie_state.deleted_at == first
assert TRACE == ["delete"]
""",
            """\
from beanie import Document, init_beanie


class Note(Document):
    text: str
    tag: str = ""

    class Settings:
        name = "ex_note"
        use_soft_delete = True


await init_beanie(database=db, document_models=[Note])

from beanie import Document

note = await Note(text="a").insert()
await Note(text="b").insert()
await note.delete()
assert [n.text for n in await Note.find().to_list()] == ["b"]
assert await Note.count() == 1
assert await Note.get(note.id) is None
assert await Note.find_one(Note.text == "a") is None
assert await Note.distinct("text") == ["b"]
assert await Note.aggregate([{"$count": "n"}]).to_list() == [{"n": 1}]
assert sorted(n.text for n in await Note.find(with_deleted=True).to_list()) == ["a", "b"]
assert (await Note.get(note.id, with_deleted=True)).text == "a"
assert await Note.count(with_deleted=True) == 2
assert len(await Note.find_all(with_deleted=True).to_list()) == 2


class Plain(Document):
    text: str

    class Settings:
        name = "ex_plain"


from beanie import init_beanie

await init_beanie(database=db, document_models=[Note, Plain])
await Plain(text="x").insert()
assert len(await Plain.find(with_deleted=True).to_list()) == 1
frame = await Note.find().frame().to_list()
assert len(frame) == 1
""",
            """\
from beanie import Document, init_beanie


class Note(Document):
    text: str
    tag: str = ""

    class Settings:
        name = "ex_note"
        use_soft_delete = True


await init_beanie(database=db, document_models=[Note])

a = await Note(text="a", tag="c").insert()
await Note(text="b", tag="c").insert()
await Note(text="d", tag="x").insert()
await a.delete()
await Note.find(Note.tag == "x").delete()
assert await Note.count() == 1
assert await Note.get_pymongo_collection().count_documents({}) == 3
result = await Note.find(Note.tag == "c", with_deleted=True).delete(hard=True)
assert result.deleted_count == 2
assert await Note.get_pymongo_collection().count_documents({}) == 1
extra = await Note(text="e").insert()
result = await extra.delete(hard=True)
assert result.deleted_count == 1
assert not hasattr(extra, "hard_delete")
await Note.delete_all()
assert await Note.count() == 0
assert await Note.count(with_deleted=True) == 1
await Note.update_all({"$set": {"tag": "changed"}}, with_deleted=True)
assert (await Note.find_one(with_deleted=True)).tag == "changed"
""",
            """\
from beanie import Document, init_beanie


class Note(Document):
    text: str
    tag: str = ""

    class Settings:
        name = "ex_note"
        use_soft_delete = True


await init_beanie(database=db, document_models=[Note])

from beanie import Document
from beanie.exceptions import QueryError, SoftDeleteNotEnabledError

note = await Note(text="a", tag="old").insert()
live = await Note(text="b", tag="old").insert()
await note.delete()
await note.restore()
assert note.beanie_state.deleted_at is None
assert (await Note.get(note.id)) is not None
await live.restore()
assert live.beanie_state.deleted_at is None
await note.delete()
await live.delete()
result = await Note.find(Note.tag == "old", with_deleted=True).restore()
assert result.modified_count == 2
assert await Note.count() == 2
try:
    await Note.find(Note.tag == "old").restore()
except QueryError:
    refused = True
assert refused


class Plain(Document):
    text: str

    class Settings:
        name = "ex_plain"


from beanie import init_beanie

await init_beanie(database=db, document_models=[Plain])
plain = await Plain(text="x").insert()
assert plain.is_deleted() is False
try:
    await plain.restore()
except SoftDeleteNotEnabledError:
    refused = True
assert refused
""",
            """\
from beanie import Document, init_beanie


class Note(Document):
    text: str
    tag: str = ""

    class Settings:
        name = "ex_note"
        use_soft_delete = True


await init_beanie(database=db, document_models=[Note])

from beanie.exceptions import DocumentNotFoundError, ReplaceError

note = await Note(text="a").insert()
await note.delete()
note.text = "changed"
for call in (lambda: note.save(), lambda: note.replace()):
    try:
        await call()
    except DocumentNotFoundError as error:
        assert "with_deleted" in str(error)
    else:
        raise AssertionError("write of a deleted document worked")
try:
    await note.set({Note.text: "x"})
except DocumentNotFoundError:
    refused = True
assert refused
try:
    await Note.replace_many([note])
except ReplaceError:
    refused = True
assert refused
await note.save(with_deleted=True)
assert note.is_deleted() is True
assert (await Note.get(note.id, with_deleted=True)).text == "changed"
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import DeleteRules, Link, WriteRules


class Tag(Document):
    name: str

    class Settings:
        name = "ex_tag"
        use_soft_delete = True


class Comment(Document):
    body: str

    class Settings:
        name = "ex_comment"


class Note(Document):
    text: str
    tag: Link[Tag] | None = None
    comment: Link[Comment] | None = None

    class Settings:
        name = "ex_note"
        use_soft_delete = True


await init_beanie(database=db, document_models=[Tag, Comment, Note])
note = Note(text="a", tag=Tag(name="t"), comment=Comment(body="c"))
await note.insert(link_rule=WriteRules.WRITE)
loaded = await Note.get(note.id, fetch_links=True)
await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
assert loaded.is_deleted() is True
assert (await Tag.get(loaded.tag.id, with_deleted=True)).is_deleted() is True
assert await Comment.get_pymongo_collection().count_documents({}) == 0
assert await Tag.get_pymongo_collection().count_documents({}) == 1
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link


class Tag(Document):
    name: str

    class Settings:
        name = "ex_tag"
        use_soft_delete = True


class Note(Document):
    text: str
    tags: list[Link[Tag]] = []
    main: Link[Tag] | None = None

    class Settings:
        name = "ex_note"


await init_beanie(database=db, document_models=[Tag, Note])
a = await Tag(name="a").insert()
b = await Tag(name="b").insert()
c = await Tag(name="c").insert()
note = await Note(text="n", tags=[c, a, b], main=a).insert()
await a.delete()
loaded = await Note.get(note.id, fetch_links=True)
assert isinstance(loaded.main, Link)
assert [type(t).__name__ for t in loaded.tags] == ["Tag", "Link", "Tag"]
assert [t.name for t in loaded.tags if isinstance(t, Tag)] == ["c", "b"]
fetched = await Link.fetch_one(loaded.tags[1])
assert isinstance(fetched, Link)
""",
            """\
product = Product(name="Plum", price=3)
assert product.id is None
assert product.stock == 0
saved = await product.insert()
assert saved is product
assert product.id is not None
assert (await Product.get(product.id)).name == "Plum"
""",
            """\
from bson import ObjectId

wanted = ObjectId()
product = await Product(id=wanted, name="Plum", price=3).insert()
assert product.id == wanted
assert (await Product.get(wanted)).name == "Plum"
""",
            """\
first = Product(name="a", price=1)
second = Product(name="b", price=1)
first.tags.append("x")
assert second.tags == []
""",
            """\
from pydantic import ValidationError

try:
    Product(name="Plum", price="cheap")
except ValidationError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'price' in str(error)
""",
            """\
from beanie.exceptions import CollectionNotInitializedError

try:
    class Loose(Document):
        x: int = 0

    await Loose.find().to_list()
except CollectionNotInitializedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert "is not set up" in str(error)
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
assert (await Product.get(apple.id)).name == "Apple"
assert await Product.get("0123456789abcdef01234567") is None
from beanie.exceptions import QueryError
try:
    await Product.get(None)
except QueryError as caught:
    assert "get() needs an id, got None" in str(caught)
else:
    raise AssertionError("get(None) was accepted")
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
assert (await Product.get(str(apple.id))).name == "Apple"
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
loaded = await Product.get(apple.id, fetch_links=True)
assert loaded.category.name == "Fruit"
plain = await Product.get(apple.id)
assert not isinstance(plain.category, Category)
""",
            """\
note = await Note.find_one(Note.text == "a")
await note.delete()
assert await Note.get(note.id) is None
assert (await Note.get(note.id, with_deleted=True)).text == "a"
""",
            """\
country = await Country.find_one(Country.code == "CR")
assert (await Country.get(country.id)).name == "Costa Rica"
await Country.get_pymongo_collection().update_one({"code": "CR"}, {"$set": {"name": "Changed"}})
assert (await Country.get(country.id)).name == "Costa Rica"
assert (await Country.get(country.id, ignore_cache=True)).name == "Changed"
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.get(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'does not fit the id' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.get("not an id")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'does not fit the id' in str(error)
""",
            """\
milk = await Product.find_one(Product.name == "Milk")
assert milk.price == 1.0
both = await Product.find_one(Product.price > 1, Product.stock > 5)
assert both.name == "Apple"
assert await Product.find_one(Product.name == "Nothing") is None
""",
            """\
assert (await Product.find_one({"name": "Pear"})).price == 2.0
""",
            """\
assert (await Product.find_one()) is not None
""",
            """\
one = await Product.find_one(Product.name == "Pear", projection_model=ProductName)
assert type(one) is ProductName
assert one.name == "Pear"
""",
            """\
from beanie.exceptions import QueryError

for wrong in (5, "x"):
    try:
        await Product.find_one(wrong)
    except QueryError as caught:
        assert "criterion 1 is" in str(caught)
    else:
        raise AssertionError("the call was accepted")
""",
            """\
found = await Product.find_one(Product.category.name == "Dairy", Product.price > 5, fetch_links=True)
assert found.name == "Cheese"
assert found.category.name == "Dairy"
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find_one(True)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'got a bool' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find_one(Product.category.name == "Dairy")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'fetch_links=True' in error.beanie_hint
""",
            """\
cheap = await Product.find(Product.price < 2).to_list()
assert sorted(p.name for p in cheap) == ["Apple", "Milk"]
both = await Product.find(Product.price > 1, Product.stock > 0).to_list()
assert sorted(p.name for p in both) == ["Apple", "Cheese"]
assert len(await Product.find().to_list()) == 4
assert len(await Product.find_many(Product.price < 2).to_list()) == 2
assert len(await Product.find({"name": "Pear"}).to_list()) == 1
""",
            """\
names = [p.name for p in await Product.find(Product.stock >= 0, sort="name", skip=1, limit=2).to_list()]
assert names == ["Cheese", "Milk"]
""",
            """\
from beanie.queries import SortDirection

assert [p.name for p in await Product.find(Product.stock >= 0, sort="-price").to_list()][0] == "Cheese"
assert [p.name for p in await Product.find(Product.stock >= 0, sort=[("price", SortDirection.ASCENDING)]).to_list()][0] == "Milk"
""",
            """\
views = await Product.find(Product.stock >= 0, projection_model=ProductName, sort="name").to_list()
assert [type(v) for v in views] == [ProductName] * 4
assert [v.name for v in views] == ["Apple", "Cheese", "Milk", "Pear"]
""",
            """\
rows = await Product.find(Product.stock >= 0, fetch_links=True, sort="name").to_list()
assert [p.category.name for p in rows] == ["Fruit", "Dairy", "Dairy", "Fruit"]
shallow = await Product.find(Product.stock >= 0, fetch_links=True, nesting_depth=1, sort="name").to_list()
assert shallow[0].category.name == "Fruit"
""",
            """\
note = await Note.find_one(Note.text == "a")
await note.delete()
assert len(await Note.find().to_list()) == 1
assert len(await Note.find(with_deleted=True).to_list()) == 2
""",
            """\
assert [c.name for c in await Country.find().to_list()] == ["Costa Rica"]
await Country.get_pymongo_collection().update_one({"code": "CR"}, {"$set": {"name": "Changed"}})
assert [c.name for c in await Country.find().to_list()] == ["Costa Rica"]
assert [c.name for c in await Country.find(ignore_cache=True).to_list()] == ["Changed"]
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find(Product.stock >= 0, skip=-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes zero or a positive number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find(Product.stock >= 0, skip="x")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'whole number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find(Product.stock >= 0, limit=-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes zero or a positive number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find(Product.stock >= 0, sort=5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'a sort key' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find(Product.stock >= 0, sort="")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'needs a field name' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find(True).to_list()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'got a bool' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find(Product.category.name == "Dairy").to_list()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'fetch_links=True' in error.beanie_hint
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find(5).to_list()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'criterion 1 is int' in str(error)
""",
            """\
assert len(await Product.find_all().to_list()) == 4
assert [p.name for p in await Product.all(sort="name", limit=2).to_list()] == ["Apple", "Cheese"]
""",
            """\
names = [p.name for p in await Product.find_all(sort="name", skip=1, limit=2).to_list()]
assert names == ["Cheese", "Milk"]
""",
            """\
from beanie.queries import SortDirection

assert [p.name for p in await Product.find_all(sort="-price").to_list()][0] == "Cheese"
assert [p.name for p in await Product.find_all(sort=[("price", SortDirection.ASCENDING)]).to_list()][0] == "Milk"
""",
            """\
views = await Product.find_all(projection_model=ProductName, sort="name").to_list()
assert [type(v) for v in views] == [ProductName] * 4
assert [v.name for v in views] == ["Apple", "Cheese", "Milk", "Pear"]
""",
            """\
rows = await Product.find_all(fetch_links=True, sort="name").to_list()
assert [p.category.name for p in rows] == ["Fruit", "Dairy", "Dairy", "Fruit"]
shallow = await Product.find_all(fetch_links=True, nesting_depth=1, sort="name").to_list()
assert shallow[0].category.name == "Fruit"
""",
            """\
note = await Note.find_one(Note.text == "a")
await note.delete()
assert len(await Note.find_all().to_list()) == 1
assert len(await Note.find_all(with_deleted=True).to_list()) == 2
""",
            """\
assert [c.name for c in await Country.find_all().to_list()] == ["Costa Rica"]
await Country.get_pymongo_collection().update_one({"code": "CR"}, {"$set": {"name": "Changed"}})
assert [c.name for c in await Country.find_all().to_list()] == ["Costa Rica"]
assert [c.name for c in await Country.find_all(ignore_cache=True).to_list()] == ["Changed"]
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find_all(skip=-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes zero or a positive number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find_all(skip="x")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'whole number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find_all(limit=-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes zero or a positive number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find_all(sort=5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'a sort key' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find_all(sort="")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'needs a field name' in str(error)
""",
            """\
assert await Product.count() == 4
assert await Note.count() == 2
note = await Note.find_one(Note.text == "a")
await note.delete()
assert await Note.count() == 1
assert await Note.count(with_deleted=True) == 2
""",
            """\
await Product.get_pymongo_collection().delete_many({})
assert await Product.count() == 0
""",
            """\
assert sorted(await Product.distinct("tags")) == ["old", "red", "sweet"]
assert sorted(await Product.distinct("name", filter={"price": {"$gt": 1.5}})) == ["Cheese", "Pear"]
assert await Product.distinct("no_such_field") == []
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.distinct(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'must be text' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.distinct("name", filter=5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
# the type is checked before the server is asked (decision 92 B)
assert "must be a mapping" in str(error)
assert error.beanie_hint
""",
            """\
assert await Product.sum(Product.stock) == 17
assert await Product.sum("stock") == 17
""",
            """\
assert await Product.sum("no_such_field") in (None, 0)
await Product.get_pymongo_collection().delete_many({})
assert await Product.sum(Product.price) in (None, 0)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.sum(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
assert await Product.avg(Product.price) == 3.125
""",
            """\
assert await Product.avg("no_such_field") in (None, 0)
await Product.get_pymongo_collection().delete_many({})
assert await Product.avg(Product.price) in (None, 0)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.avg(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
assert await Product.min(Product.price) == 1.0
""",
            """\
assert await Product.min("no_such_field") in (None, 0)
await Product.get_pymongo_collection().delete_many({})
assert await Product.min(Product.price) in (None, 0)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.min(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
assert await Product.max(Product.price) == 8.0
""",
            """\
assert await Product.max("no_such_field") in (None, 0)
await Product.get_pymongo_collection().delete_many({})
assert await Product.max(Product.price) in (None, 0)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.max(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
rows = await Product.aggregate([{"$group": {"_id": None, "total": {"$sum": "$stock"}}}]).to_list()
assert rows == [{"_id": None, "total": 17}]
""",
            """\
views = await Product.aggregate([{"$project": {"name": 1}}], projection_model=ProductName).to_list()
assert sorted(v.name for v in views) == ["Apple", "Cheese", "Milk", "Pear"]
""",
            """\
note = await Note.find_one(Note.text == "a")
await note.delete()
assert await Note.aggregate([{"$count": "n"}]).to_list() == [{"n": 1}]
assert await Note.aggregate([{"$count": "n"}], with_deleted=True).to_list() == [{"n": 2}]
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.aggregate("x")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert "aggregate() takes a list of stages" in str(error)
assert error.beanie_hint is not None
""",
            """\
settings = Product.beanie_model.settings
assert Product.beanie_model.collection_name == "ix_product"
assert settings.use_cache is False
assert Country.beanie_model.settings.use_cache is True
collection = Product.get_pymongo_collection()
assert collection.name == "ix_product"
assert await collection.count_documents({}) == 4
assert Product.beanie_model.use_state_management is False
assert Product.beanie_model.model_type.name == "Document"
assert isinstance(Product.beanie_model.bson_encoders, dict)
""",
            """\
from beanie.exceptions import CollectionNotInitializedError

try:
    class Loose(Document):
        x: int = 0

    Loose.beanie_model.settings
except CollectionNotInitializedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert "is not set up" in str(error)
""",
            """\
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await Country.get_pymongo_collection().update_one({"code": "CR"}, {"$set": {"name": "Changed"}})
assert (await Country.find_one(Country.code == "CR")).name == "Costa Rica"
await Country.clear_cache()
assert (await Country.find_one(Country.code == "CR")).name == "Changed"
await Product.clear_cache()
""",
            """\
note = await Note.find_one(Note.text == "a")
assert note.is_deleted() is False
await note.delete()
assert note.is_deleted() is True
apple = await Product.find_one(Product.name == "Apple")
assert apple.is_deleted() is False
ref = apple.to_ref()
assert ref.collection == "ix_product" and ref.id == apple.id
""",
            """\
from beanie.exceptions import DocumentNotSavedError

try:
    Product(name="x", price=1).to_ref()
except DocumentNotSavedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'without id' in str(error)
""",
            """\
result = await Product.beanie_model.inspect_collection()
assert result.status.name == "OK"
assert len(result.errors) == 0
await Product.get_pymongo_collection().insert_one({"name": "bad", "price": "cheap"})
broken = await Product.beanie_model.inspect_collection()
assert len(broken.errors) == 1
assert len((await Product.beanie_model.inspect_collection(limit=1)).errors) <= 1
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
assert apple.is_same_database(Product.find()) is True
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.beanie_model.inspect_collection(limit=-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'must not be negative' in str(error)
""",
            """\
from beanie.exceptions import UsageError

try:
    Product(name='x', price=1).is_same_database(5)
except UsageError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'compares a document or a query' in str(error)
""",
            """\
product = Product(name="x", price=1)
assert product.id is None
assert product.model_post_init(None) is None
""",
            """\
state = Product(name="x", price=1).beanie_state
assert type(state).__name__ == "DocumentState"
""",
            """\
import json

apple = await Product.find_one(Product.name == "Apple", fetch_links=True)
whole = json.loads(apple.model_dump_json())
assert whole["category"]["name"] == "Fruit"
light = await Product.find_one(Product.name == "Apple")
refs = light.model_dump(mode="json")
assert refs["category"] == {"$ref": "ix_category", "$id": str(light.category.ref.id)}
assert light.model_dump()["category"] == light.category.ref
assert light.model_dump()["name"] == "Apple"
""",
            """\
apple = await Product.find_one(Product.name == "Apple", fetch_links=True)
# the context key of the old mode is not read: a fetched link is whole
dumped = apple.model_dump(mode="json", context={"beanie_links": "nonsense"})
assert dumped["category"]["name"] == "Fruit"
""",
            """\
class Child(Product):
    class Settings:
        name = "ix_product"

Product._add_child("Child", Child)
from beanie._odm.binding import family_of
assert family_of(Product).children["Child"] is Child
""",
            """\
product = await Product.find_one(Product.name == "Apple")
assert type(product.model_dump()) is dict
""",
            """\
from beanie.fields import LinkList

shelf = Shelf(title="x", items=[])
assert isinstance(shelf.items, LinkList)
""",
        ],
    ),
    "odm-read-links.md": (
        """\
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, Link


class Category(Document):
    name: str
    products: list[BackLink["Product"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "category"}
    )

    class Settings:
        name = "ix_category"


class Product(Document):
    name: str
    price: float
    category: Link[Category] | None = None

    class Settings:
        name = "ix_product"


class Shelf(Document):
    title: str
    items: list[Link[Product]] = []

    class Settings:
        name = "ix_shelf"
""",
        """\
fruit = await Category(name="Fruit").insert()
dairy = await Category(name="Dairy").insert()
apple = await Product(name="Apple", price=1.5, category=fruit).insert()
await Product(name="Pear", price=2.0, category=fruit).insert()
milk = await Product(name="Milk", price=1.0, category=dairy).insert()
await Product(name="Cheese", price=8.0, category=dairy).insert()
await Shelf(title="Front", items=[apple, milk]).insert()
""",
        [
            """\
from bson import DBRef, ObjectId
from pydantic import ValidationError

from beanie import Document, init_beanie
from beanie.fields import Link


class Home(Document):
    address: str

    class Settings:
        name = "Houses"


class Person(Document):
    name: str
    home: Link[Home]
    pets: list[Link[Home]] = []

    class Settings:
        name = "ex_person"


await init_beanie(database=db, document_models=[Home, Person])
home = await Home(address="x").insert()


def refuses(**kwargs):
    try:
        Person(name="a", **kwargs)
    except ValidationError:
        return True
    return False


assert refuses(home=None)
assert refuses(home={"id": home.id, "collection": "Wrong"})
assert refuses(home={"id": None, "collection": "Houses"})
assert refuses(home={"id": home.id, "collection": 5})
assert refuses(home={"id": home.id, "collection": ""})
assert refuses(home=home.id, pets=[None])
for good in (
    {"id": home.id, "collection": "Houses"},
    DBRef("Houses", home.id),
    Link(DBRef("Houses", home.id), Home),
    home,
):
    assert Person(name="a", home=good).home is not None
saved = await Person(name="a", home=home).insert()
loaded = await Person.get(saved.id)
assert isinstance(loaded.home, Link)
""",
            """\
from beanie import Document, init_beanie
from beanie.exceptions import LinkTargetNotListedError
from beanie.fields import Link


class Door(Document):
    height: int

    class Settings:
        name = "ex_door"


class House(Document):
    name: str
    door: Link[Door]

    class Settings:
        name = "ex_house"


try:
    await init_beanie(database=db, document_models=[House])
except LinkTargetNotListedError as error:
    assert "House.door" in str(error)
    assert "Door" in str(error)
    assert "document_models" in error.beanie_hint
else:
    raise AssertionError("a link to a class that init_beanie was not given passed")
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link, WriteRules


class Lock(Document):
    key: str

    class Settings:
        name = "ex_lock"


class Door(Document):
    height: int
    lock: Link[Lock] | None = None

    class Settings:
        name = "ex_door"


class Window(Document):
    size: int

    class Settings:
        name = "ex_window"


class House(Document):
    name: str
    door: Link[Door] | None = None
    windows: list[Link[Window]] = []

    class Settings:
        name = "ex_house"


await init_beanie(database=db, document_models=[Lock, Door, Window, House])

from beanie.exceptions import DocumentNotSavedError

house = House(name="h", door=Door(height=200, lock=Lock(key="k")), windows=[Window(size=1)])
try:
    await house.insert()
except DocumentNotSavedError:
    refused = True
assert refused
assert await House.get_pymongo_collection().count_documents({}) == 0
await house.insert(link_rule=WriteRules.WRITE)
assert house.door.id is not None
assert await Lock.get_pymongo_collection().count_documents({}) == 1
assert await Door.get_pymongo_collection().count_documents({}) == 1
assert await Window.get_pymongo_collection().count_documents({}) == 1
house.door.height = 999
await house.save()
assert (await Door.find_one()).height == 200
await house.save(link_rule=WriteRules.WRITE)
assert (await Door.find_one()).height == 999
shared = Window(size=7)
a = House(name="a", windows=[shared])
b = House(name="b", windows=[shared])
await House.insert_many([a, b], link_rule=WriteRules.WRITE)
assert await Window.find(Window.size == 7).count() == 1
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link, WriteRules


class Lock(Document):
    key: str

    class Settings:
        name = "ex_lock"


class Door(Document):
    height: int
    lock: Link[Lock] | None = None

    class Settings:
        name = "ex_door"


class Window(Document):
    size: int

    class Settings:
        name = "ex_window"


class House(Document):
    name: str
    door: Link[Door] | None = None
    windows: list[Link[Window]] = []

    class Settings:
        name = "ex_house"


await init_beanie(database=db, document_models=[Lock, Door, Window, House])

lock = await Lock(key="k").insert()
door = await Door(height=200, lock=lock).insert()
w1, w2 = await Window(size=1).insert(), await Window(size=2).insert()
house = await House(name="h", door=door, windows=[w2, w1, w2]).insert()
plain = await House.get(house.id)
assert isinstance(plain.door, Link)
loaded = await House.get(house.id, fetch_links=True)
assert loaded.door.height == 200
assert loaded.door.lock.key == "k"
assert [w.size for w in loaded.windows] == [2, 1, 2]
await w1.delete()
gone = await House.get(house.id, fetch_links=True)
assert [type(w).__name__ for w in gone.windows] == ["Window", "Link", "Window"]
one = await House.get(house.id)
await one.fetch_link("door")
assert one.door.height == 200
assert isinstance(one.windows[0], Link)
await one.fetch_all_links()
assert one.windows[0].size == 2
link = Door.link_from_id(door.id)
assert (await link.fetch()).height == 200
many = await Link.fetch_many([Window.link_from_id(w2.id), Window.link_from_id(w2.id)])
assert [w.size for w in many] == [2, 2]
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link, WriteRules


class Lock(Document):
    key: str

    class Settings:
        name = "ex_lock"


class Door(Document):
    height: int
    lock: Link[Lock] | None = None

    class Settings:
        name = "ex_door"


class Window(Document):
    size: int

    class Settings:
        name = "ex_window"


class House(Document):
    name: str
    door: Link[Door] | None = None
    windows: list[Link[Window]] = []

    class Settings:
        name = "ex_house"


await init_beanie(database=db, document_models=[Lock, Door, Window, House])

lock = await Lock(key="k").insert()
door = await Door(height=200, lock=lock).insert()
house = await House(name="h", door=door).insert()
assert House.beanie_model.settings.max_nesting_depth == 3
full = await House.get(house.id, fetch_links=True)
assert full.door.lock.key == "k"
shallow = await House.get(house.id, fetch_links=True, nesting_depth=1)
assert shallow.door.height == 200
assert isinstance(shallow.door.lock, Link)
per_field = await House.get(house.id, fetch_links=True, nesting_depths_per_field={"door": 1})
assert isinstance(per_field.door.lock, Link)
deeper = await House.get(house.id, fetch_links=True, nesting_depth=10)
assert deeper.door.lock.key == "k"
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link, WriteRules


class Lock(Document):
    key: str

    class Settings:
        name = "ex_lock"


class Door(Document):
    height: int
    lock: Link[Lock] | None = None

    class Settings:
        name = "ex_door"


class Window(Document):
    size: int

    class Settings:
        name = "ex_window"


class House(Document):
    name: str
    door: Link[Door] | None = None
    windows: list[Link[Window]] = []

    class Settings:
        name = "ex_house"


await init_beanie(database=db, document_models=[Lock, Door, Window, House])

door = await Door(height=200).insert()
w = await Window(size=1).insert()
house = await House(name="h", door=door, windows=[w]).insert()
async with db.client.start_session() as session:
    loaded = await House.get(house.id, session=session)
    await loaded.fetch_link("door", session=session)
    assert loaded.door.height == 200
    await loaded.fetch_all_links(session=session)
    assert loaded.windows[0].size == 1
    many = await Link.fetch_many([Window.link_from_id(w.id)], session=session)
    assert many[0].size == 1
""",
            """\
from beanie import Document, init_beanie
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError
from beanie.fields import Link
from beanie.operators import Set


class Customer(Document):
    country: str

    class Settings:
        name = "ex_customer"


class Order(Document):
    number: int
    status: str = "new"
    customer: Link[Customer]

    class Settings:
        name = "ex_order"
        use_soft_delete = True


await init_beanie(database=db, document_models=[Customer, Order])
de = await Customer(country="DE").insert()
fr = await Customer(country="FR").insert()
for number, customer in ((1, de), (2, de), (3, fr)):
    await Order(number=number, customer=customer).insert()
result = await Order.find(Order.customer.country == "DE").update(Set({Order.status: "sent"}))
assert result.modified_count == 2
assert sorted(o.number for o in await Order.find(Order.status == "sent").to_list()) == [1, 2]
try:
    async with BulkWriter() as writer:
        await Order.find(Order.customer.country == "DE").update(Set({Order.status: "x"}), bulk_writer=writer)
except BeanieError as error:
    assert "bulk_writer" in str(error)
else:
    raise AssertionError("bulk_writer was accepted")
await Order.find(Order.customer.country == "DE").delete()
assert await Order.count() == 1
assert await Order.count(with_deleted=True) == 3
rows = await Order.find(Order.number == 1, with_deleted=True).to_list()
first = rows[0].beanie_state.deleted_at
await Order.find(Order.customer.country == "DE", with_deleted=True).delete()
rows = await Order.find(Order.number == 1, with_deleted=True).to_list()
assert rows[0].beanie_state.deleted_at == first
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link, WriteRules


class Lock(Document):
    key: str

    class Settings:
        name = "ex_lock"


class Door(Document):
    height: int
    lock: Link[Lock] | None = None

    class Settings:
        name = "ex_door"


class Window(Document):
    size: int

    class Settings:
        name = "ex_window"


class House(Document):
    name: str
    door: Link[Door] | None = None
    windows: list[Link[Window]] = []

    class Settings:
        name = "ex_house"


await init_beanie(database=db, document_models=[Lock, Door, Window, House])

from beanie.exceptions import QueryError

door = await Door(height=210).insert()
await House(name="tall", door=door).insert()
low = await Door(height=190).insert()
await House(name="low", door=low).insert()
found = await House.find(House.door.height > 205, fetch_links=True).to_list()
assert [h.name for h in found] == ["tall"]
try:
    await House.find(House.door.height > 205).to_list()
except QueryError as error:
    assert "fetch_links=True" in error.beanie_hint
else:
    raise AssertionError("the read without fetch_links did not refuse")
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link, WriteRules


class Lock(Document):
    key: str

    class Settings:
        name = "ex_lock"


class Door(Document):
    height: int
    lock: Link[Lock] | None = None

    class Settings:
        name = "ex_door"


class Window(Document):
    size: int

    class Settings:
        name = "ex_window"


class House(Document):
    name: str
    door: Link[Door] | None = None
    windows: list[Link[Window]] = []

    class Settings:
        name = "ex_house"


await init_beanie(database=db, document_models=[Lock, Door, Window, House])

from beanie.fields import LinkList, LinkStatus

w1, w2, w3 = [await Window(size=n).insert() for n in (1, 2, 3)]
house = await House(name="h", windows=[w1, w2, w3]).insert()
plain = await House.get(house.id)
assert isinstance(plain.windows, LinkList)
assert plain.windows.status is LinkStatus.NOT_FETCHED
assert plain.windows.fetched_count == 0
full = await House.get(house.id, fetch_links=True)
assert full.windows.status is LinkStatus.FETCHED
assert full.windows.fetched_count == 3
await w3.delete()
partial = await House.get(house.id, fetch_links=True)
assert len(partial.windows) == 3
assert partial.windows.fetched_count == 2
assert partial.windows.status is LinkStatus.PARTIAL
empty = await House(name="e").insert()
assert (await House.get(empty.id, fetch_links=True)).windows.status in {LinkStatus.FETCHED, LinkStatus.NOT_FETCHED}
""",
            """\
import json

from beanie import Document, init_beanie
from beanie.fields import Link


class Owner(Document):
    name: str

    class Settings:
        name = "ex_owner"


class Pet(Document):
    name: str
    owner: Link[Owner] | None = None

    class Settings:
        name = "ex_pet"


await init_beanie(database=db, document_models=[Owner, Pet])
owner = await Owner(name="Ann").insert()
pet = await Pet(name="Rex", owner=owner).insert()
loaded = await Pet.get(pet.id, fetch_links=True)
whole = json.loads(loaded.model_dump_json())
assert whole["owner"]["name"] == "Ann"
light = await Pet.get(pet.id)
refs = light.model_dump(mode="json")
assert refs["owner"] == {"$ref": "ex_owner", "$id": str(owner.id)}
dumped = loaded.model_dump(mode="json", context={"beanie_links": "nonsense"})
assert dumped["owner"]["name"] == "Ann"
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link


class Customer(Document):
    city: str

    class Settings:
        name = "ex_customer"


class Order(Document):
    number: int
    status: str = "new"
    customer: Link[Customer]

    class Settings:
        name = "ex_order"


await init_beanie(database=db, document_models=[Customer, Order])
oslo = await Customer(city="Oslo").insert()
rome = await Customer(city="Rome").insert()
for number, customer in ((1, oslo), (2, oslo), (3, rome)):
    await Order(number=number, customer=customer).insert()
result = await Order.find_one(Order.customer.city == "Oslo").update({"$set": {"status": "sent"}})
assert result.modified_count == 1
assert await Order.find(Order.status == "sent").count() == 1
none = await Order.find_one(Order.customer.city == "Paris").update({"$set": {"status": "sent"}})
assert none.matched_count == 0
await Order.find_one(Order.customer.city == "Rome").delete()
assert await Order.count() == 2
""",
            """\
from beanie import Document, init_beanie
from beanie.exceptions import QueryError
from beanie.fields import Link


class Customer(Document):
    city: str

    class Settings:
        name = "ex_customer"


class Order(Document):
    number: int
    customer: Link[Customer]

    class Settings:
        name = "ex_order"
        max_linked_ids = 2


await init_beanie(database=db, document_models=[Customer, Order])
oslo = await Customer(city="Oslo").insert()
for number in range(3):
    await Order(number=number, customer=oslo).insert()
try:
    await Order.find(Order.customer.city == "Oslo").update({"$set": {"number": 9}})
except QueryError as error:
    assert "(3)" in str(error) and "max_linked_ids (2)" in str(error)
else:
    raise AssertionError("the limit was not applied")
""",
            """\
from beanie import Document, init_beanie
from beanie.bulk import BulkWriter
from beanie.fields import Link


class Author(Document):
    name: str
    book: Link["Book"] | None = None

    class Settings:
        name = "ex_author"


class Book(Document):
    title: str
    author: Link[Author] | None = None

    class Settings:
        name = "ex_book"


await init_beanie(database=db, document_models=[Author, Book])
author = Author(name="a")
book = Book(title="b")
async with BulkWriter() as writer:
    await Book.insert_one(book, bulk_writer=writer)
assert book.id is not None
author.book = Book.link_from_id(book.id)
async with BulkWriter() as writer:
    await Author.insert_one(author, bulk_writer=writer)
book.author = Author.link_from_id(author.id)
await book.save()
loaded = await Author.get(author.id, fetch_links=True)
assert loaded.book.title == "b"
assert await Author.count() == 1
assert await Book.count() == 1
""",
            """\
from beanie import Document, init_beanie
from beanie.fields import Link, WriteRules


class Lock(Document):
    key: str

    class Settings:
        name = "ex_lock"


class Door(Document):
    height: int
    lock: Link[Lock] | None = None

    class Settings:
        name = "ex_door"


class Window(Document):
    size: int

    class Settings:
        name = "ex_window"


class House(Document):
    name: str
    door: Link[Door] | None = None
    windows: list[Link[Window]] = []

    class Settings:
        name = "ex_house"


await init_beanie(database=db, document_models=[Lock, Door, Window, House])

from beanie.exceptions import QueryError

door = await Door(height=210).insert()
await House(name="tall", door=door).insert()
reads = (
    lambda: House.find(House.door.height > 205).to_list(),
    lambda: House.find(House.door.height > 205).count(),
    lambda: House.find(House.door.height > 205).exists(),
    lambda: House.find(House.door.height > 205).first_or_none(),
    lambda: House.find_one(House.door.height > 205),
)
for read in reads:
    try:
        await read()
    except QueryError as error:
        assert "fetch_links=True" in error.beanie_hint
    else:
        raise AssertionError("a read without fetch_links did not refuse")
""",
            """\
from pydantic import Field

from beanie import Document, init_beanie
from beanie.fields import BackLink, Link


class Home(Document):
    address: str
    residents: list[BackLink["Person"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "home"}
    )

    class Settings:
        name = "ex_home"


class Person(Document):
    name: str
    home: Link[Home] | None = None

    class Settings:
        name = "ex_person"


await init_beanie(database=db, document_models=[Home, Person])

home = await Home(address="x").insert()
await Person(name="ann", home=home).insert()
await Person(name="bob", home=home).insert()
await Person(name="eve").insert()
loaded = await Home.get(home.id, fetch_links=True)
assert sorted(p.name for p in loaded.residents) == ["ann", "bob"]
stored = await Home.get_pymongo_collection().find_one({"_id": home.id})
assert "residents" not in stored
fresh = Home(address="unsaved")
await fresh.fetch_link("residents")
assert fresh.id is None
from beanie.exceptions import QueryError

try:
    await loaded.fetch_link("no_such_field")
except QueryError as error:
    assert "no_such_field" in str(error)
    assert "Home" in str(error)
else:
    raise AssertionError("a name that is not a field was accepted")
""",
            """\
from pydantic import Field

from beanie import Document, init_beanie
from beanie.fields import BackLink, Link


class Home(Document):
    address: str
    residents: list[BackLink["Person"]] = Field(
        json_schema_extra={"original_field": "home"}
    )

    class Settings:
        name = "ex_home"


class Person(Document):
    name: str
    home: Link[Home] | None = None

    class Settings:
        name = "ex_person"


await init_beanie(database=db, document_models=[Home, Person])

home = await Home(address="x", residents=[]).insert()
await Person(name="ann", home=home).insert()
lonely = await Home(address="y", residents=[]).insert()
before = await Home.get(home.id)
assert len(before.residents) == 1
assert isinstance(before.residents[0], BackLink)
after = await Home.get(home.id, fetch_links=True)
assert [p.name for p in after.residents] == ["ann"]
empty = await Home.get(lonely.id, fetch_links=True)
assert list(empty.residents) == []
await after.save()
await before.replace()
stored = await Home.get_pymongo_collection().find_one({"_id": home.id})
assert "residents" not in stored
assert [p.name for p in (await Home.get(home.id, fetch_links=True)).residents] == ["ann"]
""",
            """\
from pydantic import Field

from beanie import Document, init_beanie
from beanie.fields import BackLink, Link


class Owner(Document):
    name: str
    pet: BackLink["Pet"] = Field(json_schema_extra={"original_field": "owner"})
    maybe: BackLink["Pet"] | None = Field(
        default=None, json_schema_extra={"original_field": "owner"}
    )

    class Settings:
        name = "ex_owner"


class Pet(Document):
    name: str
    owner: Link[Owner]

    class Settings:
        name = "ex_pet"


await init_beanie(database=db, document_models=[Owner, Pet])
crowded = await Owner(name="crowded", pet=BackLink(Pet)).insert()
first = await Pet(name="first", owner=crowded).insert()
await Pet(name="second", owner=crowded).insert()
alone = await Owner(name="alone", pet=BackLink(Pet)).insert()
rows = await Owner.find(Owner.name == "crowded", fetch_links=True).to_list()
assert len(rows) == 1
assert rows[0].pet.id == first.id
assert rows[0].maybe.id == first.id
loaded = await Owner.get(alone.id, fetch_links=True)
assert loaded.maybe is None
assert isinstance(loaded.pet, BackLink)
""",
            """\
from pydantic import Field

from beanie import Document, init_beanie
from beanie.fields import BackLink, Link


class Home(Document):
    address: str
    residents: list[BackLink["Person"]] = Field(
        json_schema_extra={"original_field": "home"}
    )

    class Settings:
        name = "ex_home"


class Person(Document):
    name: str
    home: Link[Home] | None = None

    class Settings:
        name = "ex_person"


await init_beanie(database=db, document_models=[Home, Person])

from beanie.fields import BackLinkList, LinkStatus

home = await Home(address="x", residents=[]).insert()
unloaded = await Home.get(home.id)
assert isinstance(unloaded.residents, BackLinkList)
assert unloaded.residents.status is LinkStatus.NOT_FETCHED
assert len(unloaded.residents) == 1
assert isinstance(unloaded.residents[0], BackLink)
assert unloaded.residents.fetched_count == 0
await Person(name="ann", home=home).insert()
await Person(name="bob", home=home).insert()
found = await Home.get(home.id, fetch_links=True)
assert isinstance(found.residents, BackLinkList)
assert found.residents.status is LinkStatus.FETCHED
assert found.residents.fetched_count == 2
lonely = await Home(address="y", residents=[]).insert()
none = await Home.get(lonely.id, fetch_links=True)
assert list(none.residents) == []
""",
            """\
product = await Product.find_one(Product.name == "Apple")
assert isinstance(product.category, Link)
assert product.category.ref.collection == "ix_category"
assert product.category.to_ref() == product.category.ref
""",
            """\
from bson import DBRef

fruit = await Category.find_one(Category.name == "Fruit")
for good in ({"id": fruit.id, "collection": "ix_category"}, DBRef("ix_category", fruit.id), fruit):
    assert Product(name="x", price=1, category=good).category is not None
""",
            """\
fruit = await Category.find_one(Category.name == "Fruit")
await fruit.delete()
loaded = await Product.find_one(Product.name == "Apple", fetch_links=True)
assert isinstance(loaded.category, Link)
""",
            """\
from bson import ObjectId
from pydantic import ValidationError

try:
    Product(name="x", price=1, category={"id": ObjectId(), "collection": "Wrong"})
except ValidationError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'Wrong' in str(error)
""",
            """\
from pydantic import ValidationError

try:
    Shelf(title="x", items=[None])
except ValidationError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'items' in str(error)
""",
            """\
product = await Product.find_one(Product.name == "Apple")
category = await product.category.fetch()
assert category.name == "Fruit"
assert (await Link.fetch_one(product.category)).name == "Fruit"
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
milk = await Product.find_one(Product.name == "Milk")
links = [Product.link_from_id(milk.id), Product.link_from_id(apple.id), Product.link_from_id(milk.id)]
many = await Link.fetch_many(links)
assert [p.name for p in many] == ["Milk", "Apple", "Milk"]
assert [p.name for p in await Link.fetch_list(links)] == ["Milk", "Apple", "Milk"]
""",
            """\
milk = await Product.find_one(Product.name == "Milk")
link = Product.link_from_id(milk.id)
await Product.get_pymongo_collection().delete_one({"_id": milk.id})
assert isinstance(await Link.fetch_one(link), Link)
""",
            """\
products = await Product.find(fetch_links=True).sort("name").to_list()
assert [p.category.name for p in products] == ["Fruit", "Dairy", "Dairy", "Fruit"]
plain = await Product.find().to_list()
assert all(isinstance(p.category, Link) for p in plain)
""",
            """\
found = await Product.find(Product.category.name == "Dairy", fetch_links=True).to_list()
assert sorted(p.name for p in found) == ["Cheese", "Milk"]
""",
            """\
assert Shelf.beanie_model.settings.max_nesting_depth == 3
shelf = await Shelf.find_one(Shelf.title == "Front", fetch_links=True)
assert shelf.items[0].category.name in {"Fruit", "Dairy"}
shallow = await Shelf.find_one(Shelf.title == "Front", fetch_links=True, nesting_depth=1)
assert shallow.items[0].name == "Apple"
assert isinstance(shallow.items[0].category, Link)
per_field = await Shelf.find_one(Shelf.title == "Front", fetch_links=True, nesting_depths_per_field={"items": 1})
assert isinstance(per_field.items[0].category, Link)
deeper = await Shelf.find_one(Shelf.title == "Front", fetch_links=True, nesting_depth=10)
assert deeper.items[0].category.name in {"Fruit", "Dairy"}
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find(Product.category.name == "Dairy").to_list()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'fetch_links=True' in error.beanie_hint
""",
            """\
shelf = await Shelf.find_one(Shelf.title == "Front")
await shelf.fetch_link("items")
assert sorted(p.name for p in shelf.items) == ["Apple", "Milk"]
other = await Shelf.find_one(Shelf.title == "Front")
await other.fetch_all_links()
assert len(other.items) == 2
""",
            """\
shelf = Shelf(title="new")
await shelf.fetch_link("items")
assert shelf.id is None and shelf.items == []
""",
            """\
from beanie.exceptions import QueryError

try:
    await (await Shelf.find_one()).fetch_link("nope")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'nope' in str(error)
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
link = Product.link_from_id(apple.id)
assert (await link.fetch()).name == "Apple"
assert set(Product.beanie_links.fields) == {"category"}
assert set(Shelf.beanie_links.fields) == {"items"}
assert set(Category.beanie_links.fields) == {"products"}
""",
            """\
from bson import ObjectId

from beanie import Document


class Loose(Document):
    x: int = 0

from beanie.exceptions import CollectionNotInitializedError

try:
    Loose.link_from_id(ObjectId())
except CollectionNotInitializedError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert "is not set up" in str(error)
""",
            """\
from beanie.fields import LinkList, LinkStatus

shelf = await Shelf.find_one(Shelf.title == "Front")
assert isinstance(shelf.items, LinkList)
assert shelf.items.status is LinkStatus.NOT_FETCHED
assert shelf.items.fetched_count == 0
await shelf.fetch_link("items")
assert shelf.items.status is LinkStatus.FETCHED
assert shelf.items.fetched_count == 2
""",
            """\
from beanie.fields import LinkStatus

milk = await Product.find_one(Product.name == "Milk")
await Product.get_pymongo_collection().delete_one({"_id": milk.id})
shelf = await Shelf.find_one(Shelf.title == "Front", fetch_links=True)
assert len(shelf.items) == 2
assert shelf.items.fetched_count == 1
assert shelf.items.status is LinkStatus.PARTIAL
""",
            """\
from beanie.fields import BackLinkList, LinkStatus

fruit = await Category.find_one(Category.name == "Fruit")
assert isinstance(fruit.products, BackLinkList)
assert fruit.products.status is LinkStatus.NOT_FETCHED
loaded = await Category.find_one(Category.name == "Fruit", fetch_links=True)
assert sorted(p.name for p in loaded.products) == ["Apple", "Pear"]
assert loaded.products.status is LinkStatus.FETCHED
assert "products" not in await Category.get_pymongo_collection().find_one({"name": "Fruit"})
""",
            """\
empty = await Category(name="Empty").insert()
loaded = await Category.get(empty.id, fetch_links=True)
assert list(loaded.products) == []
""",
            """\
from beanie.fields import DeleteRules, RestoreRules, WriteRules

assert {r.name for r in WriteRules} == {"DO_NOTHING", "WRITE"}
assert {r.name for r in DeleteRules} == {"DO_NOTHING", "DELETE_LINKS"}
assert {r.name for r in RestoreRules} == {"DO_NOTHING", "RESTORE_LINKS"}
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
ref = apple.category.ref
assert ref.collection == "ix_category"
assert ref.id == apple.category.to_ref().id
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
assert apple.category.to_ref() == apple.category.ref
""",
            """\
apple = await Product.find_one(Product.name == "Apple")
data = apple.model_dump(mode="json")["category"]
assert data == {"$ref": "ix_category", "$id": str(apple.category.ref.id)}
""",
            """\
from beanie.fields import LinkStatus

shelf = await Shelf.find_one(Shelf.title == "Front")
assert shelf.items.status is LinkStatus.NOT_FETCHED
await shelf.fetch_link("items")
assert shelf.items.status is LinkStatus.FETCHED
""",
            """\
shelf = await Shelf.find_one(Shelf.title == "Front")
assert len(shelf.items) == 2 and shelf.items.fetched_count == 0
await shelf.fetch_link("items")
assert shelf.items.fetched_count == 2
""",
            """\
from beanie.fields import BackLink

stub = BackLink(Product)
assert stub.document_class is Product
""",
            """\
from beanie.fields import LinkStatus

fruit = await Category.find_one(Category.name == "Fruit")
assert fruit.products.status is LinkStatus.NOT_FETCHED
loaded = await Category.find_one(Category.name == "Fruit", fetch_links=True)
assert loaded.products.status is LinkStatus.FETCHED
""",
        ],
    ),
    "odm-read-operators.md": (
        """\
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link


class Category(Document):
    name: str

    class Settings:
        name = "ix_category"


class Product(Document):
    name: str
    price: float
    stock: int = 0
    tags: list[str] = []
    category: Link[Category] | None = None

    class Settings:
        name = "ix_product"


class ProductName(BaseModel):
    name: str


class Shelf(Document):
    title: str
    items: list[Link[Product]] = []

    class Settings:
        name = "ix_shelf"


class Note(Document):
    text: str

    class Settings:
        name = "ix_note"
        use_soft_delete = True


class Country(Document):
    code: str
    name: str

    class Settings:
        name = "ix_country"
        use_cache = True
""",
        """\
fruit = await Category(name="Fruit").insert()
dairy = await Category(name="Dairy").insert()
await Product(name="Apple", price=1.5, stock=10, tags=["red", "sweet"], category=fruit).insert()
await Product(name="Pear", price=2.0, stock=0, tags=["sweet"], category=fruit).insert()
await Product(name="Milk", price=1.0, stock=5, category=dairy).insert()
await Product(name="Cheese", price=8.0, stock=2, tags=["old"], category=dairy).insert()
await Note(text="a").insert()
await Note(text="b").insert()
await Country(code="CR", name="Costa Rica").insert()
""",
        [
            """\
from beanie.operators import Eq

expression = Eq(Product.name, "Milk")
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Milk']
""",
            """\
from beanie.operators import NE

expression = NE(Product.name, "Milk")
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Cheese', 'Pear']
""",
            """\
from beanie.operators import GT

expression = GT(Product.price, 2)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Cheese']
""",
            """\
from beanie.operators import GTE

expression = GTE(Product.price, 2)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Cheese', 'Pear']
""",
            """\
from beanie.operators import LT

expression = LT(Product.price, 1.5)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Milk']
""",
            """\
from beanie.operators import LTE

expression = LTE(Product.price, 1.5)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Milk']
""",
            """\
from beanie.operators import In

expression = In(Product.name, ["Apple", "Pear"])
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Pear']
""",
            """\
from beanie.operators import NotIn

expression = NotIn(Product.name, ["Apple", "Pear"])
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Cheese', 'Milk']
""",
            """\
from beanie.operators import Exists

expression = Exists("no_such_field", False)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Cheese', 'Milk', 'Pear']
""",
            """\
from beanie.operators import Type

expression = Type(Product.name, "string")
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Cheese', 'Milk', 'Pear']
""",
            """\
from beanie.operators import Mod

expression = Mod(Product.stock, 5, 0)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Milk', 'Pear']
""",
            """\
from beanie.operators import RegEx

expression = RegEx(Product.name, "^p", "i")
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Pear']
""",
            """\
from beanie.operators import All

expression = All(Product.tags, ["red", "sweet"])
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple']
""",
            """\
from beanie.exceptions import QueryError
from beanie.operators import All

try:
    All(Product.tags, 5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'needs a list of values' in str(error)
""",
            """\
from beanie.operators import ElemMatch

expression = ElemMatch(Product.tags, {"$in": ["old"]})
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Cheese']
""",
            """\
from beanie.operators import Size

expression = Size(Product.tags, 1)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Cheese', 'Pear']
""",
            """\
from beanie.operators import BitsAllSet

expression = BitsAllSet(Product.stock, 0b1010)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple']
""",
            """\
from beanie.operators import BitsAllClear

expression = BitsAllClear(Product.stock, 0b1000)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Cheese', 'Milk', 'Pear']
""",
            """\
from beanie.operators import BitsAnySet

expression = BitsAnySet(Product.stock, 0b0011)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Cheese', 'Milk']
""",
            """\
from beanie.operators import BitsAnyClear

expression = BitsAnyClear(Product.stock, 0b0001)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Cheese', 'Pear']
""",
            """\
from beanie.operators import Expr

expression = Expr({"$gt": ["$stock", {"$multiply": ["$price", 3]}]})
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Milk']
""",
            """\
from beanie.operators import JsonSchema

expression = JsonSchema({"properties": {"price": {"maximum": 1.5}}})
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Milk']
""",
            """\
from beanie.operators import And

expression = And(Product.price > 1, Product.stock > 0)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Cheese']
""",
            """\
from beanie.operators import And
from beanie.exceptions import QueryError

try:
    dict(And())
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'at least one query expression' in str(error)
""",
            """\
from beanie.operators import Or

expression = Or(Product.name == "Milk", Product.price > 5)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Cheese', 'Milk']
""",
            """\
from beanie.operators import Or
from beanie.exceptions import QueryError

try:
    dict(Or())
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'at least one query expression' in str(error)
""",
            """\
from beanie.operators import Nor

expression = Nor(Product.price > 1, Product.stock == 0)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Milk']
""",
            """\
from beanie.operators import Nor
from beanie.exceptions import QueryError

try:
    dict(Nor())
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'at least one query expression' in str(error)
""",
            """\
from beanie.operators import Not

expression = Not(Product.price > 1.5)
assert isinstance(dict(expression), dict)
found = await Product.find(expression).to_list()
assert sorted(p.name for p in found) == ['Apple', 'Milk']
""",
            """\
from beanie.operators import Not
from beanie.exceptions import QueryError

try:
    dict(Not(True))
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'needs a query expression' in str(error)
""",
            """\
from beanie.operators import Not
from beanie.exceptions import QueryError

try:
    dict(Not({"$gt": 1}))
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'can not negate' in str(error)
""",
            """\
from pymongo import IndexModel

from beanie import Document, init_beanie
from beanie.operators import Text


class Article(Document):
    title: str

    class Settings:
        name = "ix_article"
        indexes = [IndexModel([("title", "text")])]


await init_beanie(database=db, document_models=[Article])
await Article(title="cat food").insert()
await Article(title="dog food").insert()
assert dict(Text("cat", language="en")) == {"$text": {"$search": "cat", "$language": "en", "$caseSensitive": False, "$diacriticSensitive": False}}
assert [a.title for a in await Article.find(Text("cat")).to_list()] == ["cat food"]
""",
            """\
from beanie import Document, init_beanie
from beanie.operators import GeoIntersects


class Place(Document):
    name: str
    loc: dict
    old: list[float] = []

    class Settings:
        name = "ix_place"


await init_beanie(database=db, document_models=[Place])
await Place.get_pymongo_collection().create_index([("loc", "2dsphere")])
await Place.get_pymongo_collection().create_index([("old", "2d")])
await Place(name="A", loc={"type": "Point", "coordinates": [0, 0]}, old=[0, 0]).insert()
await Place(name="B", loc={"type": "Point", "coordinates": [10, 10]}, old=[10, 10]).insert()
square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = GeoIntersects("loc", "Polygon", square)
assert isinstance(dict(expression), dict)
found = [d["name"] async for d in Place.get_pymongo_collection().find(dict(expression))]
assert found == ['A']
""",
            """\
from beanie import Document, init_beanie
from beanie.operators import GeoWithin, GeoWithinTypes


class Place(Document):
    name: str
    loc: dict
    old: list[float] = []

    class Settings:
        name = "ix_place"


await init_beanie(database=db, document_models=[Place])
await Place.get_pymongo_collection().create_index([("loc", "2dsphere")])
await Place.get_pymongo_collection().create_index([("old", "2d")])
await Place(name="A", loc={"type": "Point", "coordinates": [0, 0]}, old=[0, 0]).insert()
await Place(name="B", loc={"type": "Point", "coordinates": [10, 10]}, old=[10, 10]).insert()
square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = GeoWithin("loc", GeoWithinTypes.POLYGON, square)
assert isinstance(dict(expression), dict)
found = [d["name"] async for d in Place.get_pymongo_collection().find(dict(expression))]
assert found == ['A']
""",
            """\
from beanie import Document, init_beanie
from beanie.operators import Box


class Place(Document):
    name: str
    loc: dict
    old: list[float] = []

    class Settings:
        name = "ix_place"


await init_beanie(database=db, document_models=[Place])
await Place.get_pymongo_collection().create_index([("loc", "2dsphere")])
await Place.get_pymongo_collection().create_index([("old", "2d")])
await Place(name="A", loc={"type": "Point", "coordinates": [0, 0]}, old=[0, 0]).insert()
await Place(name="B", loc={"type": "Point", "coordinates": [10, 10]}, old=[10, 10]).insert()
square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = Box("old", [-1, -1], [1, 1])
assert isinstance(dict(expression), dict)
found = [d["name"] async for d in Place.get_pymongo_collection().find(dict(expression))]
assert found == ['A']
""",
            """\
from beanie import Document, init_beanie
from beanie.operators import Near


class Place(Document):
    name: str
    loc: dict
    old: list[float] = []

    class Settings:
        name = "ix_place"


await init_beanie(database=db, document_models=[Place])
await Place.get_pymongo_collection().create_index([("loc", "2dsphere")])
await Place.get_pymongo_collection().create_index([("old", "2d")])
await Place(name="A", loc={"type": "Point", "coordinates": [0, 0]}, old=[0, 0]).insert()
await Place(name="B", loc={"type": "Point", "coordinates": [10, 10]}, old=[10, 10]).insert()
square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = Near("loc", 0, 0, max_distance=1000)
assert isinstance(dict(expression), dict)
found = [d["name"] async for d in Place.get_pymongo_collection().find(dict(expression))]
assert found == ['A']
""",
            """\
from beanie import Document, init_beanie
from beanie.operators import NearSphere


class Place(Document):
    name: str
    loc: dict
    old: list[float] = []

    class Settings:
        name = "ix_place"


await init_beanie(database=db, document_models=[Place])
await Place.get_pymongo_collection().create_index([("loc", "2dsphere")])
await Place.get_pymongo_collection().create_index([("old", "2d")])
await Place(name="A", loc={"type": "Point", "coordinates": [0, 0]}, old=[0, 0]).insert()
await Place(name="B", loc={"type": "Point", "coordinates": [10, 10]}, old=[10, 10]).insert()
square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = NearSphere("loc", 10, 10, max_distance=1000)
assert isinstance(dict(expression), dict)
found = [d["name"] async for d in Place.get_pymongo_collection().find(dict(expression))]
assert found == ['B']
""",
            """\
from beanie.operators import GeoWithinTypes

assert [m.value for m in GeoWithinTypes] == ["Polygon", "MultiPolygon"]
assert GeoWithinTypes.POLYGON == "Polygon"
""",
            """\
from beanie.operators import Set

expression = Set({Product.price: 9})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["price"] == 9
""",
            """\
from beanie.operators import Unset

expression = Unset({"note": ""})
assert isinstance(dict(expression), dict)
await Product.get_pymongo_collection().update_one({"name": "Apple"}, {"$set": {"note": "n"}})
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert "note" not in row
""",
            """\
from beanie.operators import Inc

expression = Inc({Product.stock: -4})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["stock"] == 6
""",
            """\
from beanie.operators import Mul

expression = Mul({Product.price: 2})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["price"] == 3.0
""",
            """\
from beanie.operators import Min

expression = Min({Product.price: 1})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["price"] == 1
""",
            """\
from beanie.operators import Max

expression = Max({Product.stock: 50})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["stock"] == 50
""",
            """\
from beanie.operators import Rename

expression = Rename({"note": "memo"})
assert isinstance(dict(expression), dict)
await Product.get_pymongo_collection().update_one({"name": "Apple"}, {"$set": {"note": "n"}})
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert "memo" in row and "note" not in row
""",
            """\
from beanie.operators import CurrentDate

expression = CurrentDate({"touched": True})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert "touched" in row
""",
            """\
from beanie.operators import SetOnInsert

expression = SetOnInsert({Product.stock: 1})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["stock"] == 10
""",
            """\
from beanie.operators import Bit

expression = Bit({Product.stock: {"and": 6}})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["stock"] == 10 & 6
""",
            """\
from beanie.operators import Push

expression = Push({Product.tags: "new"})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["tags"] == ["red", "sweet", "new"]
""",
            """\
from beanie.operators import AddToSet

expression = AddToSet({Product.tags: "red"})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["tags"] == ["red", "sweet"]
""",
            """\
from beanie.operators import Pop

expression = Pop({Product.tags: 1})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["tags"] == ["red"]
""",
            """\
from beanie.operators import Pull

expression = Pull({Product.tags: "red"})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["tags"] == ["sweet"]
""",
            """\
from beanie.operators import PullAll

expression = PullAll({Product.tags: ["red", "sweet"]})
assert isinstance(dict(expression), dict)
await Product.find(Product.name == "Apple").update(expression)
row = await Product.get_pymongo_collection().find_one({"name": "Apple"})
assert row["tags"] == []
""",
            """\
from beanie.operators import All


expression = All(Product.tags, ["red", "sweet"])
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Bit


expression = Bit({Product.stock: {"and": 6}})
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Box

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = Box("old", [-1, -1], [1, 1])
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import ElemMatch


expression = ElemMatch(Product.tags, {"$in": ["old"]})
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Eq


expression = Eq(Product.name, "Milk")
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Exists

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = Exists("no_such_field", False)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Expr

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = Expr({"$gt": ["$stock", {"$multiply": ["$price", 3]}]})
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import GeoIntersects

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = GeoIntersects("loc", "Polygon", square)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import GeoWithin, GeoWithinTypes

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = GeoWithin("loc", GeoWithinTypes.POLYGON, square)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import JsonSchema

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = JsonSchema({"properties": {"price": {"maximum": 1.5}}})
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Mod


expression = Mod(Product.stock, 5, 0)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Near

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = Near("loc", 0, 0, max_distance=1000)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Nor


expression = Nor(Product.price > 1, Product.stock == 0)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Nor
from beanie.exceptions import QueryError

try:
    Nor().query
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'at least one query expression' in str(error)
""",
            """\
from beanie.operators import Not


expression = Not(Product.price > 1.5)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Not
from beanie.exceptions import QueryError

try:
    Not(True).query
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'needs a query expression' in str(error)
""",
            """\
from beanie.operators import NotIn


expression = NotIn(Product.name, ["Apple", "Pear"])
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import RegEx


expression = RegEx(Product.name, "^p", "i")
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Size


expression = Size(Product.tags, 1)
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Text

square = [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
expression = Text("cat")
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Type


expression = Type(Product.name, "string")
assert expression.query == dict(expression)
assert isinstance(expression.query, dict)
""",
            """\
from beanie.operators import Box

box = Box("old", [-1, -1], [1, 1])
assert box.coordinates == [[-1, -1], [1, 1]]
""",
        ],
    ),
    "odm-read-queries.md": (
        """\
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link


class Category(Document):
    name: str

    class Settings:
        name = "ix_category"


class Product(Document):
    name: str
    price: float
    stock: int = 0
    tags: list[str] = []
    category: Link[Category] | None = None

    class Settings:
        name = "ix_product"


class ProductName(BaseModel):
    name: str


class Shelf(Document):
    title: str
    items: list[Link[Product]] = []

    class Settings:
        name = "ix_shelf"


class Note(Document):
    text: str

    class Settings:
        name = "ix_note"
        use_soft_delete = True


class Country(Document):
    code: str
    name: str

    class Settings:
        name = "ix_country"
        use_cache = True
""",
        """\
fruit = await Category(name="Fruit").insert()
dairy = await Category(name="Dairy").insert()
await Product(name="Apple", price=1.5, stock=10, tags=["red", "sweet"], category=fruit).insert()
await Product(name="Pear", price=2.0, stock=0, tags=["sweet"], category=fruit).insert()
await Product(name="Milk", price=1.0, stock=5, category=dairy).insert()
await Product(name="Cheese", price=8.0, stock=2, tags=["old"], category=dairy).insert()
await Note(text="a").insert()
await Note(text="b").insert()
await Country(code="CR", name="Costa Rica").insert()
""",
        [
            """\
from pymongo import IndexModel

from beanie import Document, init_beanie
from beanie.exceptions import QueryError
from beanie.operators import And, Or, Text


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"
        indexes = [IndexModel([("name", "text")])]


await init_beanie(database=db, document_models=[Product])
await Product(name="cat food", price=3).insert()
await Product(name="dog food", price=9).insert()
found = await Product.find(Text("cat"), Product.price < 5).to_list()
assert [p.name for p in found] == ["cat food"]
branch = And(Product.price > 0, Text("cat"))
assert [p.name for p in await Product.find(branch).to_list()] == ["cat food"]
nested = And(Product.price > 0, And(Text("cat"), Product.price < 5))
try:
    await Product.find(nested).to_list()
except QueryError:
    nested_refused = True
assert nested_refused
try:
    await Product.find(Text("cat")).search({"text": {"query": "x", "path": "name"}}).to_list()
except QueryError:
    refused = True
assert refused
try:
    await Product.find(Or(Text("cat"), Product.price < 5)).to_list()
except QueryError:
    refused_before_sending = True
assert refused_before_sending
""",
            """\
from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"


await init_beanie(database=db, document_models=[Product])
await Product(name="a", price=6).insert()
await Product(name="b", price=9).insert()
await Product(name="c", price=1).insert()

from beanie.exceptions import QueryError


def refuses(call):
    try:
        call()
    except QueryError:
        return True
    return False


assert [p.name for p in await Product.find().sort("-price").to_list()] == ["b", "a", "c"]
assert [p.name for p in await Product.find().sort("+name").to_list()] == ["a", "b", "c"]
assert [p.name for p in await Product.find().sort(Product.price).to_list()] == ["c", "a", "b"]
assert refuses(lambda: Product.find().sort())
assert refuses(lambda: Product.find().sort(None))
assert refuses(lambda: Product.find().sort([]))
assert refuses(lambda: Product.find().sort("id"))
assert refuses(lambda: Product.find().sort("-price", "name").sort("-name"))
assert Product.find(sort=None) is not None
assert refuses(lambda: Product.find(sort=[]))
query = Product.find().sort("price").sort("name", merge=True)
assert query.build_aggregation_pipeline()[0]["$sort"] == {"price": 1, "name": 1}
assert query.clear_sort().build_aggregation_pipeline() == []
""",
            """\
from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"


await init_beanie(database=db, document_models=[Product])
await Product(name="a", price=6).insert()
await Product(name="b", price=9).insert()
await Product(name="c", price=1).insert()

from beanie.exceptions import QueryError


def refuses(call):
    try:
        call()
    except QueryError:
        return True
    return False


assert refuses(lambda: Product.find().limit(-1))
assert refuses(lambda: Product.find().skip("x"))
assert refuses(lambda: Product.find().skip(1.5))
assert refuses(lambda: Product.find().limit(True))
assert refuses(lambda: Product.find().limit(Product))
query = Product.find().sort("name").skip(1).limit(1)
assert [p.name for p in await query.to_list()] == ["b"]
assert await query.count() == 1
assert await query.exists() is True
assert len(await query.skip(None).limit(None).to_list()) == 3
assert len(await query.skip(0).limit(0).to_list()) == 3
limited = Product.find().limit(1)
assert await limited.count() == 1
assert len(await limited.distinct("name")) == 3
""",
            """\
from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"


await init_beanie(database=db, document_models=[Product])
await Product(name="a", price=6).insert()
await Product(name="b", price=9).insert()
await Product(name="c", price=1).insert()

import warnings

from beanie.queries import (
    AggregationQuery, DeleteMany, DeleteOne, FindMany, FindOne, UpdateMany, UpdateOne,
)
from beanie.operators import Set

assert type(Product.find()) is FindMany
assert type(Product.find_one()) is FindOne
update_many = Product.find().update(Set({Product.price: 1}))
update_one = Product.find_one().update(Set({Product.price: 1}))
delete_many = Product.find().delete()
delete_one = Product.find_one().delete()
assert type(update_many) is UpdateMany
assert type(update_one) is UpdateOne
assert type(delete_many) is DeleteMany
assert type(delete_one) is DeleteOne
await update_many
await update_one
await delete_many
await delete_one
assert type(Product.aggregate([])) is AggregationQuery
import beanie.queries as queries

assert not hasattr(queries, "FindQuery")
assert not hasattr(queries, "UpdateQuery")
assert not hasattr(queries, "DeleteQuery")
""",
            """\
from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"


await init_beanie(database=db, document_models=[Product])
await Product(name="a", price=6).insert()
await Product(name="b", price=9).insert()
await Product(name="c", price=1).insert()

from pydantic import BaseModel

from beanie.exceptions import QueryError


class ProductView(BaseModel):
    name: str


views = await Product.find(Product.price > 5).sort("name").project(ProductView).to_list()
assert [type(v) for v in views] == [ProductView, ProductView]
assert [v.name for v in views] == ["a", "b"]
query = Product.find().project(ProductView)
assert query.project(None).get_projection_model() is Product
assert query.clear_projection().get_projection_model() is Product
try:
    Product.find_all(ProductView)
except TypeError:
    refused = True
assert refused
""",
            """\
from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float = 0

    class Settings:
        name = "ex_product"


await init_beanie(database=db, document_models=[Product])
await Product(name="a", price=6).insert()
await Product(name="b", price=9).insert()
await Product(name="c", price=1).insert()

from beanie.exceptions import QueryError
from beanie.operators import Nor

for build in (lambda: Nor(True), lambda: Nor({"a": 1}, True)):
    try:
        dict(build())
    except QueryError as error:
        assert "bool" in str(error)
    else:
        raise AssertionError("Nor with a bool was accepted")
assert dict(Nor({"price": 6})) == {"$nor": [{"price": 6}]}
""",
            """\
from beanie import Document, init_beanie
from beanie.operators import Near


class Place(Document):
    name: str
    loc: dict

    class Settings:
        name = "ex_place"


await init_beanie(database=db, document_models=[Place])
await Place.get_pymongo_collection().create_index([("loc", "2dsphere")])
await Place(name="a", loc={"type": "Point", "coordinates": [1, 2]}).insert()
query = Place.find(Near(Place.loc, 1, 2))
assert len(await query.to_list()) == 1
try:
    await query.count()
except Exception as error:
    assert type(error).__name__ in {"OperationFailure", "OperationFailureDriverError"}
else:
    raise AssertionError("count() with Near worked: the rule is outdated")
""",
            """\
query = Product.find(Product.stock > 0).find(Product.price < 5)
assert query.get_filter_query() == {"$and": [{"stock": {"$gt": 0}}, {"price": {"$lt": 5}}]}
seen = [p.name async for p in Product.find().sort("name")]
assert seen == ["Apple", "Cheese", "Milk", "Pear"]
assert [p.name async for p in query] == [p.name async for p in query]
""",
            """\
query = Product.find().sort("name")
limited = query.limit(1)
assert len(await query.to_list()) == 4
assert len(await limited.to_list()) == 1
query.limit(2)
assert len(await query.to_list()) == 4
""",
            """\
docs = await Product.find()
assert docs == await Product.find().to_list()
assert len(docs) == 4
""",
            """\
assert [p.name for p in await Product.find().sort("-price").to_list()] == ["Cheese", "Pear", "Apple", "Milk"]
assert [p.name for p in await Product.find().sort("+name").to_list()] == ["Apple", "Cheese", "Milk", "Pear"]
""",
            """\
from beanie.queries import SortDirection

assert (await Product.find().sort(Product.price).to_list())[0].name == "Milk"
assert (await Product.find().sort(-Product.price).to_list())[0].name == "Cheese"
assert (await Product.find().sort(("price", SortDirection.DESCENDING)).to_list())[0].name == "Cheese"
assert (await Product.find().sort([("stock", 1), ("name", -1)]).to_list())[0].name == "Pear"
""",
            """\
query = Product.find().sort("stock").sort("name", merge=True)
assert query.build_aggregation_pipeline()[0]["$sort"] == {"stock": 1, "name": 1}
assert query.clear_sort().build_aggregation_pipeline() == []
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().sort()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'at least one key' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().sort(None)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'a sort key is None' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().sort(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'a sort key is not a int' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().sort(("name", 5))
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'direction of 1 or -1' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().sort("id")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert '_id' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().sort("name").sort("name")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'merge=True' in str(error)
""",
            """\
page = await Product.find().sort("name").skip(1).limit(2).to_list()
assert [p.name for p in page] == ["Cheese", "Milk"]
""",
            """\
query = Product.find().skip(2).limit(1)
assert len(await query.to_list()) == 1
assert len(await query.clear_skip().clear_limit().to_list()) == 4
assert len(await Product.find().skip(1).skip(None).to_list()) == 4
assert len(await Product.find().limit(1).limit(0).to_list()) == 4
""",
            """\
limited = Product.find().limit(1)
assert await limited.count() == 1
assert await limited.exists() is True
assert len(await limited.distinct("name")) == 4
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().limit(-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes zero or a positive number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().skip("x")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'whole number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().skip(1.5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'whole number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().limit(True)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'whole number' in str(error)
""",
            """\
query = Product.find(Product.price > 1)
assert await query.count() == 3
assert await query.exists() is True
assert await Product.find(Product.price > 100).exists() is False
assert (await Product.find().sort("name").first_or_none()).name == "Apple"
assert await Product.find(Product.price > 100).first_or_none() is None
assert len(await Product.find().to_list(length=2)) == 2
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().to_list(length=0)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert '1 or more' in str(error)
""",
            """\
assert sorted(await Product.find(Product.price < 5).distinct("name")) == ["Apple", "Milk", "Pear"]
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().distinct(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'must be text' in str(error)
""",
            """\
assert await Product.find(Product.price < 5).sum(Product.stock) == 15
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().sum(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
assert await Product.find(Product.price < 5).avg(Product.price) == (1.5 + 2.0 + 1.0) / 3
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().avg(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
assert await Product.find(Product.stock > 0).min(Product.price) == 1.0
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().min(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
assert await Product.find(Product.stock > 0).max(Product.price) == 8.0
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().max(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'takes a field or an expression' in str(error)
""",
            """\
query = Product.find(Product.price < 2).project(ProductName)
assert query.get_projection_model() is ProductName
assert sorted(v.name for v in await query.to_list()) == ["Apple", "Milk"]
assert type((await query.to_list())[0]) is ProductName
assert query.clear_projection().get_projection_model() is Product
assert query.project(None).get_projection_model() is Product
""",
            """\
try:
    Product.find_all(ProductName)
except TypeError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'positional' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().project(5).to_list()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'model class' in str(error)
""",
            """\
total = await Product.find(Product.price < 2).aggregate([{"$group": {"_id": None, "total": {"$sum": "$stock"}}}]).to_list()
assert total == [{"_id": None, "total": 15}]
""",
            """\
base = Product.find().sort("name")
first = await base.paginate(limit=2, count=True)
assert [p.name for p in first.items] == ["Apple", "Cheese"]
assert first.total == 4 and first.has_more is True
second = await base.paginate(limit=2, cursor=first.next)
assert [p.name for p in second.items] == ["Milk", "Pear"]
assert second.next is None and second.has_more is False
""",
            """\
page = await Product.find().sort("name").paginate(limit=2, skip=2)
assert [p.name for p in page.items] == ["Milk", "Pear"]
assert page.skip == 2
""",
            """\
from beanie.queries import Page

page = Page(items=[1, 2], limit=2, has_more=True, next="abc")
assert page.total is None and page.skip is None and page.items == [1, 2]
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().sort("name").paginate(limit=0)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'limit must be 1 or more' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().sort("name").paginate(limit=1, skip=-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'skip must be 0 or more' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().sort("name").paginate(limit=1, skip=1, cursor="x")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'use one of' in str(error)
""",
            """\
from beanie.exceptions import CursorError

try:
    await Product.find().sort("name").paginate(limit=1, cursor="garbage")
except CursorError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'not a cursor' in str(error)
""",
            """\
query = Product.find(Product.price > 1).sort("name").limit(2)
assert query.get_filter_query() == {"price": {"$gt": 1}}
assert query.build_aggregation_pipeline() == [{"$match": {"price": {"$gt": 1}}}, {"$sort": {"name": 1}}, {"$limit": 2}]
assert query.build_aggregation_pipeline({"$count": "n"})[-1] == {"$count": "n"}
async with db.client.start_session() as session:
    assert len(await query.set_session(session).to_list()) == 2
""",
            """\
query = Product.find(Product.category.name == "Dairy")
assert "category" in str(query.get_filter_query(for_write=True))
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find(Product.category.name == "Dairy").get_filter_query()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'fetch_links=True' in error.beanie_hint
""",
            """\
query = Product.find_one(Product.name == "Pear")
assert await query.exists() is True
assert await query.count() == 1
assert query.get_filter_query() == {"name": "Pear"}
assert (await query).stock == 0
assert (await query).name == "Pear"
""",
            """\
query = Product.find_one(Product.name == "Pear").project(ProductName)
assert query.get_projection_model() is ProductName
assert (await query).name == "Pear"
assert query.clear_projection().get_projection_model() is Product
""",
            """\
query = Product.find_one(Product.price > 1).find_one(Product.stock == 0)
assert (await query).name == "Pear"
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find_one(True)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'got a bool' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find_one(Product.category.name == "Dairy")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'fetch_links=True' in error.beanie_hint
""",
            """\
query = Product.aggregate([{"$group": {"_id": "$stock", "n": {"$sum": 1}}}])
assert len(await query.to_list()) == 4
top = Product.aggregate([{"$project": {"name": 1, "_id": 0}}]).sort("-name").limit(2)
assert await top.to_list() == [{"name": "Pear"}, {"name": "Milk"}]
assert top.clear_limit().get_aggregation_pipeline()[-1] == {"$sort": {"name": -1}}
assert len(await top.clear_limit().to_list()) == 4
assert len(await top.to_list()) == 2
assert [r["name"] async for r in top] == ["Pear", "Milk"]
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.aggregate([]).limit(-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'positive number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.aggregate([]).skip("x")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'whole number' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.aggregate([]).sort(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'a sort key' in str(error)
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.aggregate([]).to_list(length=0)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert '1 or more' in str(error)
""",
            """\
from beanie.queries import SortDirection, UpdateResponse

assert SortDirection.ASCENDING == 1 and SortDirection.DESCENDING == -1
first = await Product.find().sort(("name", SortDirection.DESCENDING)).first_or_none()
assert first.name == "Pear"
assert {r.name for r in UpdateResponse} == {"UPDATE_RESULT", "OLD_DOCUMENT", "NEW_DOCUMENT"}
""",
            """\
from beanie.operators import Set
from beanie.queries import DeleteMany, DeleteOne, UpdateMany, UpdateOne

update_many = Product.find().update(Set({Product.price: 1}))
update_one = Product.find_one().update(Set({Product.price: 1}))
delete_many = Product.find().delete()
delete_one = Product.find_one().delete()
assert type(update_many) is UpdateMany
assert type(update_one) is UpdateOne
assert type(delete_many) is DeleteMany
assert type(delete_one) is DeleteOne
await update_many
await update_one
await delete_many
await delete_one
""",
            """\
query = Product.aggregate([{"$project": {"name": 1, "_id": 0}}]).sort("-name")
assert query.get_aggregation_pipeline()[-1] == {"$sort": {"name": -1}}
assert (await query.to_list())[0] == {"name": "Pear"}
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.aggregate([]).sort(5)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'a sort key' in str(error)
""",
            """\
query = Product.aggregate([]).sort("name")
assert query.clear_sort().get_aggregation_pipeline() == []
""",
            """\
query = Product.aggregate([]).sort("name").skip(3)
assert len(await query.to_list()) == 1
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.aggregate([]).skip("x")
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'whole number' in str(error)
""",
            """\
query = Product.aggregate([]).sort("name").limit(2)
assert len(await query.to_list()) == 2
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.aggregate([]).limit(-1)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'positive number' in str(error)
""",
            """\
query = Product.aggregate([]).skip(2).clear_skip()
assert len(await query.to_list()) == 4
""",
            """\
query = Product.aggregate([]).limit(1).clear_limit()
assert len(await query.to_list()) == 4
""",
            """\
pipeline = Product.aggregate([{"$match": {"price": {"$gt": 1}}}]).sort("name").limit(1).get_aggregation_pipeline()
assert pipeline == [{"$match": {"price": {"$gt": 1}}}, {"$sort": {"name": 1}}, {"$limit": 1}]
""",
            """\
cursor = await Product.aggregate([]).get_cursor()
assert len([row async for row in cursor]) == 4
""",
            """\
assert Product.aggregate([]).get_projection_model() is None
assert Product.aggregate([], projection_model=ProductName).get_projection_model() is ProductName
""",
            """\
query = Product.find(Product.price > 1).sort("name").find(Product.stock > 0)
assert [p.name for p in await query.to_list()] == ["Apple", "Cheese"]
assert query.get_filter_query() == {"$and": [{"price": {"$gt": 1}}, {"stock": {"$gt": 0}}]}
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find().find(True).to_list()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'got a bool' in str(error)
""",
            """\
assert len(await Product.find().find_many(Product.price < 2).to_list()) == 2
""",
            """\
from beanie.exceptions import QueryError

try:
    Product.find().find_many(lazy_parse=True)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'lazy_parse was removed' in str(error)
""",
            """\
from beanie.operators import Set

result = await Product.find(Product.price < 2).update(Set({Product.stock: 99}))
assert result.modified_count == 2
assert await Product.find(Product.stock == 99).count() == 2
""",
            """\
from beanie.operators import Inc

result = await Product.find(Product.price < 2).update_many(Inc({Product.stock: 1}))
assert result.modified_count == 2
""",
            """\
from beanie.operators import Set

query = Product.find(Product.name == "Gum")
await query.upsert(Set({Product.price: 3}), on_insert=Product(name="Gum", price=3))
assert await Product.find(Product.name == "Gum").count() == 1
await query.upsert(Set({Product.price: 7}), on_insert=Product(name="Gum", price=3))
assert (await Product.find_one(Product.name == "Gum")).price == 7
assert await Product.find(Product.name == "Gum").count() == 1
""",
            """\
result = await Product.find(Product.price > 5).delete_many()
assert result.deleted_count == 1
assert await Product.count() == 3
""",
            """\
note = await Note.find_one(Note.text == "a")
await note.delete()
result = await Note.find(Note.text == "a", with_deleted=True).restore()
assert result.modified_count == 1
assert await Note.count() == 2
""",
            """\
from beanie.exceptions import QueryError

try:
    await Note.find(Note.text == "a").restore()
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'with_deleted' in str(error)
""",
            """\
frame = Product.find(Product.price < 2).frame()
assert type(frame).__name__ == "Frame"
""",
            """\
query = Product.find().search({"text": {"query": "x", "path": "name"}})
assert type(query).__name__ == "FindMany"
""",
            """\
S = {"text": {"query": "x", "path": "name"}}
from beanie.exceptions import QueryError

try:
    Product.find().rank_fusion({"a": Product.find().search(S), "b": Product.find().search(S)}, limit=3).search(S)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'cannot be combined' in str(error)
""",
            """\
query = Product.find().search({"text": {"query": "x", "path": "name"}})
assert type(query).__name__ == "FindMany"
""",
            """\
from beanie.exceptions import VectorIndexNotFoundError

try:
    Product.find().vector_search([0.1, 0.2], path="vec", limit=3)
except VectorIndexNotFoundError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'search_indexes' in str(error)
""",
            """\
query = Product.rank_fusion(limit=3, a=Product.find().search({"text": {"query": "x", "path": "name"}}), b=Product.find().search({"text": {"query": "y", "path": "name"}}))
assert type(query).__name__ == "FindMany"
""",
            """\
from beanie.exceptions import SearchDefinitionError

try:
    Product.rank_fusion(limit=3, a=Product.find(), b=Product.find())
except SearchDefinitionError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'must be' in str(error)
""",
            """\
query = Product.find()
assert await query.resolve_query_text() is query
""",
            """\
query = Product.find_one(Product.price > 1).find_one(Product.stock == 0)
assert (await query).name == "Pear"
""",
            """\
from beanie.exceptions import QueryError

try:
    await Product.find_one().find_one(True)
except QueryError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert 'got a bool' in str(error)
""",
            """\
query = Product.find_one(Product.name == "Pear").project(ProductName)
assert type(await query) is ProductName
assert query.project(None).get_projection_model() is Product
""",
            """\
assert await Product.find_one(Product.name == "Pear").count() == 1
assert await Product.find_one(Product.name == "Nothing").count() == 0
""",
            """\
assert await Product.find_one(Product.name == "Pear").exists() is True
assert await Product.find_one(Product.name == "Nothing").exists() is False
""",
            """\
from beanie.operators import Set

result = await Product.find_one(Product.name == "Pear").update(Set({Product.stock: 4}))
assert result.modified_count == 1
assert (await Product.find_one(Product.name == "Pear")).stock == 4
""",
            """\
from beanie.operators import Inc

result = await Product.find_one(Product.name == "Pear").update_one(Inc({Product.stock: 1}))
assert result.modified_count == 1
""",
            """\
from beanie.operators import Set

query = Product.find_one(Product.name == "Gum")
await query.upsert(Set({Product.price: 3}), on_insert=Product(name="Gum", price=3))
assert await Product.find(Product.name == "Gum").count() == 1
""",
            """\
result = await Product.find_one(Product.name == "Pear").delete_one()
assert result.deleted_count == 1
assert await Product.count() == 3
""",
            """\
note = await Note.find_one(Note.text == "a")
await note.delete()
result = await Note.find_one(Note.text == "a", with_deleted=True).restore()
assert result.modified_count == 1
assert await Note.count() == 2
""",
            """\
await Product.find_one(Product.name == "Pear").replace_one(Product(name="Pear2", price=9))
assert await Product.find(Product.name == "Pear").count() == 0
assert (await Product.find_one(Product.name == "Pear2")).price == 9
""",
            """\
from beanie.exceptions import DocumentNotFoundError

try:
    await Product.find_one(Product.name == "Nothing").replace_one(Product(name="x", price=1))
except DocumentNotFoundError as caught:
    error = caught
else:
    raise AssertionError("the call was accepted")
assert str(error) == "replace_one matched no Product document"
assert error.beanie_hint
""",
            """\
from beanie.operators import Set
from beanie.queries import UpdateMany

query = Product.find(Product.name == "Pear").update(Set({Product.stock: 1}))
assert type(query) is UpdateMany
result = await query
assert result.modified_count == 1
""",
            """\
from beanie.operators import Set

query = Product.find(Product.name == "Pear").update(Set({Product.stock: 1}))
more = query.update(Set({Product.stock: 2}))
assert more is not query
await more
assert (await Product.find_one(Product.name == "Pear")).stock == 2
""",
            """\
from beanie.operators import Set

query = Product.find(Product.name == "Gum").update(Set({Product.stock: 1}))
await query.upsert(Set({Product.stock: 2}), on_insert=Product(name="Gum", price=1))
assert (await Product.find_one(Product.name == "Gum")).price == 1
""",
            """\
from beanie.operators import Set

query = Product.find(Product.name == "Pear").update(Set({Product.stock: 1}))
more = query.update_many(Set({Product.stock: 2}))
assert more is not query
await more
assert (await Product.find_one(Product.name == "Pear")).stock == 2
""",
            """\
from beanie.operators import Set
from beanie.queries import UpdateOne

query = Product.find_one(Product.name == "Pear").update(Set({Product.stock: 1}))
assert type(query) is UpdateOne
result = await query
assert result.modified_count == 1
""",
            """\
from beanie.operators import Set

query = Product.find_one(Product.name == "Pear").update(Set({Product.stock: 1}))
more = query.update(Set({Product.stock: 2}))
assert more is not query
await more
assert (await Product.find_one(Product.name == "Pear")).stock == 2
""",
            """\
from beanie.operators import Set

query = Product.find_one(Product.name == "Gum").update(Set({Product.stock: 1}))
await query.upsert(Set({Product.stock: 2}), on_insert=Product(name="Gum", price=1))
assert (await Product.find_one(Product.name == "Gum")).price == 1
""",
            """\
from beanie.operators import Set

query = Product.find_one(Product.name == "Pear").update(Set({Product.stock: 1}))
more = query.update_one(Set({Product.stock: 2}))
assert more is not query
await more
assert (await Product.find_one(Product.name == "Pear")).stock == 2
""",
            """\
from beanie.queries import DeleteMany

query = Product.find(Product.price > 5).delete()
assert type(query) is DeleteMany
result = await query
assert result.deleted_count == 1
""",
            """\
from beanie.queries import DeleteOne

query = Product.find_one(Product.price > 5).delete()
assert type(query) is DeleteOne
result = await query
assert result.deleted_count == 1
""",
        ],
    ),
}


CASES = [
    pytest.param(name, models, seed, code, id=f"{name}#{index}")
    for name, (models, seed, runs) in EMBEDDED.items()
    for index, code in enumerate(runs)
]


@pytest.fixture
async def database(cli):
    name = unique_database_name("if")
    yield cli[name]
    await cli.drop_database(name)


@pytest.mark.parametrize("name, models, seed, code", CASES)
async def test_the_example_runs_and_its_asserts_hold(
    database, name, models, seed, code
):
    await run_example_code(
        code,
        database=database,
        models_code=models,
        seed_code=seed,
        module_prefix="interface",
        filename="<example>",
    )
