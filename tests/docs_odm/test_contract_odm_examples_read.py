"""The example of every read rule of contracts/odm.md is run.

The groups QRY, LINK, BACK, SOFT and CACHE. The text of each example is
embedded here (v3 has no folder contracts/). An example is a whole program:
it defines its models, calls `init_beanie(database=db, ...)` (the name `db`
is a new database that is dropped at the end) and asserts the result that
the rule promises."""

import pytest

from tests.contracts.runner import run_example_code
from tests.support.database import unique_database_name

EXAMPLES = [
    (
        "ODM-QRY-01",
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
    ),
    (
        "ODM-QRY-02",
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
    ),
    (
        "ODM-QRY-03",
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
    ),
    (
        "ODM-QRY-04",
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
    ),
    (
        "ODM-QRY-05",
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
    ),
    (
        "ODM-QRY-06",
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
    ),
    (
        "ODM-QRY-07",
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
    ),
    (
        "ODM-QRY-08",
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
    ),
    (
        "ODM-QRY-09",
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
    ),
    (
        "ODM-QRY-10",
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
    ),
    (
        "ODM-QRY-11",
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
    ),
    (
        "ODM-QRY-12",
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
    ),
    (
        "ODM-SOFT-01",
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
    ),
    (
        "ODM-SOFT-02",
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
    ),
    (
        "ODM-SOFT-03",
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
    ),
    (
        "ODM-SOFT-04",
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
    ),
    (
        "ODM-SOFT-05",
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
    ),
    (
        "ODM-SOFT-06",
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
    ),
    (
        "ODM-SOFT-07",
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
    ),
    (
        "ODM-SOFT-08",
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
    ),
    (
        "ODM-LINK-01",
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
    ),
    (
        "ODM-LINK-02",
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
    ),
    (
        "ODM-LINK-03",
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
    ),
    (
        "ODM-LINK-04",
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
    ),
    (
        "ODM-LINK-05",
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
    ),
    (
        "ODM-LINK-06",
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
    ),
    (
        "ODM-LINK-07",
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
    ),
    (
        "ODM-LINK-08",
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
    ),
    (
        "ODM-LINK-09",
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
    ),
    (
        "ODM-LINK-10",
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
from bson import DBRef

assert light.model_dump()["owner"] == DBRef("ex_owner", owner.id)
assert loaded.model_dump(mode="json", context={"beanie_links": "refs"}) == (
    loaded.model_dump(mode="json")
)
""",
    ),
    (
        "ODM-LINK-11",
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
    ),
    (
        "ODM-LINK-12",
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
    ),
    (
        "ODM-LINK-13",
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
    ),
    (
        "ODM-LINK-14",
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
    ),
    (
        "ODM-BACK-01",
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
    ),
    (
        "ODM-BACK-02",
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
    ),
    (
        "ODM-BACK-03",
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
    ),
    (
        "ODM-BACK-04",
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
    ),
    (
        "ODM-CACHE-01",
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
    ),
    (
        "ODM-CACHE-02",
        'from datetime import timedelta\n\nfrom beanie import Document, init_beanie\n\n\nclass Country(Document):\n    code: str\n    name: str\n    population: int = 0\n\n    class Settings:\n        name = "ex_country"\n        use_cache = True\n        cache_expiration_time = timedelta(minutes=5)\n\n\nawait init_beanie(database=db, document_models=[Country])\nawait Country(code="CR", name="Costa Rica", population=5).insert()\nawait Country(code="NO", name="Norway", population=6).insert()\n\n\nasync def change_outside(code, **fields):\n    await Country.get_pymongo_collection().update_one({"code": code}, {"$set": fields})\n\nfrom beanie import Document, init_beanie\nfrom beanie.bulk import BulkWriter\nfrom beanie.operators import Set\n\n\nclass Other(Document):\n    code: str\n\n    class Settings:\n        name = "ex_other"\n\n\nawait init_beanie(database=db, document_models=[Country, Other])\ncountry = await Country.find_one(Country.code == "CR")\ncounter = [0]\n\n\nasync def sees_the_write(write):\n    """Read NO into the cache, change it outside Beanie, check that the read\n    is still the old one, then run the write and check that it is fresh."""\n    counter[0] += 1\n    await Country.clear_cache()\n    old = (await Country.find_one(Country.code == "NO")).name\n    await change_outside("NO", name=f"outside {counter[0]}")\n    assert (await Country.find_one(Country.code == "NO")).name == old\n    await write()\n    assert (await Country.find_one(Country.code == "NO")).name == f"outside {counter[0]}"\n\n\nawait sees_the_write(lambda: country.save())\nawait sees_the_write(lambda: country.set({Country.population: 9}))\nawait sees_the_write(lambda: country.inc({Country.population: 1}))\nawait sees_the_write(lambda: country.update(Set({Country.population: 3})))\nawait sees_the_write(lambda: country.replace())\nawait sees_the_write(lambda: Country(code="SE", name="Sweden").insert())\nawait sees_the_write(lambda: Country.insert_many([Country(code="DK", name="Denmark")]))\nawait sees_the_write(lambda: Country.update_all(Set({Country.population: 1})))\nawait sees_the_write(lambda: Country.find(Country.code == "CR").update(Set({Country.population: 2})))\nawait sees_the_write(lambda: Country.find(Country.code == "SE").delete())\n\n\nasync def with_a_writer():\n    async with BulkWriter() as writer:\n        await Country.insert_one(Country(code="FI", name="Finland"), bulk_writer=writer)\n\n\nawait sees_the_write(with_a_writer)\nawait sees_the_write(lambda: Country.find_one(Country.code == "DK").delete())\nawait sees_the_write(lambda: Country.find_one(Country.code == "XX").upsert(Set({Country.population: 1}), on_insert=Country(code="XX", name="X")))\nawait Country.clear_cache()\nassert (await Country.find_one(Country.code == "NO")).name\nawait change_outside("NO", name="kept")\nawait Other(code="x").insert()\nassert (await Country.find_one(Country.code == "NO")).name != "kept"\n',
    ),
    (
        "ODM-CACHE-03",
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
    ),
    (
        "ODM-CACHE-04",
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
    ),
    (
        "ODM-CACHE-05",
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
    ),
]


@pytest.fixture
async def database(cli):
    name = unique_database_name("ex")
    yield cli[name]
    await cli.drop_database(name)


@pytest.mark.parametrize(
    "code", [c for _, c in EXAMPLES], ids=[r for r, _ in EXAMPLES]
)
async def test_the_example_runs(database, code):
    await run_example_code(
        code,
        database=database,
        module_prefix="example",
        filename="<example>",
    )
