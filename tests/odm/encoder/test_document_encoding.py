"""What a Document write stores: the fields in order (class id first, then the
id, then the fields, parents first), a link as its DBRef, a back link not at
all, the revision key in the dump but not in the snapshot, a document inside
a plain model or a container following its own rules, and the same values
from `encode`, `dump` and the snapshot tree."""

import datetime
import enum
import uuid
from typing import Any

import beanie_core
import bson
import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import Encoder
from beanie.fields import BackLink, Link
from tests.support.database import init
from tests.support.encoded import same

pytestmark = pytest.mark.feature


class Memo(Document):
    text: str = "x"


class Loose(Document):
    model_config = ConfigDict(extra="allow")

    quantity: int


class Revised(Document):
    first: int
    second: int = 0

    class Settings:
        use_revision = True
        use_state_management = True


class NullablePart(BaseModel):
    label: str | None = None
    number: int


class NullsOff(Document):
    note: str | None = None
    part: NullablePart

    class Settings:
        keep_nulls = False
        use_state_management = True


class Fuelled(BaseModel):
    fuel: str | None = None


class Vehicle(Document):
    color: str

    class Settings:
        is_root = True


class Bicycle(Vehicle):
    frame: int
    wheels: int


class Car(Vehicle, Fuelled):
    body: str


class Bus(Car, Fuelled):
    seats: int


class Owner(Document):
    name: str
    vehicles: list[Link[Vehicle]] = []


class Shape(Document):
    class Settings:
        name = "shapes"
        class_key = "kind"
        is_root = True


class Circle(Shape):
    radius: int = 0

    class Settings:
        class_key = "kind"
        class_value = "circle"


class Square(Shape):
    side: str = "test"
    partner: Link[Circle] | None = None

    class Settings:
        class_key = "kind"
        class_value = "square"


class Target(Document):
    text: str = "TEST"


class Mirror(Document):
    echo: BackLink["Pointer"] = Field(
        json_schema_extra={"original_field": "link"}
    )
    number: int = 1


class MaybeMirror(Document):
    echo: BackLink["Pointer"] | None = Field(
        json_schema_extra={"original_field": "link"}
    )
    number: int = 1


class Pointer(Document):
    link: Link[Mirror]
    text: str = "TEST"


class Pointers(Document):
    links: list[Link[Target]]
    text: str = "TEST"


class EmptyPointers(Document):
    link: list[Link[Target]]
    text: str = "TEST"


class OptionalLinks(Document):
    link: Link[Target] | None = None
    link_list: list[Link[Target]] | None = None


class Tint(enum.Enum):
    RED = "red"


class Priced(Document):
    color: Tint
    stamp: datetime.datetime

    class Settings:
        bson_encoders = {
            Tint: lambda tint: tint.name.lower() + "!",
            datetime.datetime: lambda moment: moment.isoformat(
                timespec="microseconds"
            ),
        }


class Container(BaseModel):
    inside: Any = None
    listed: list[Any] = []


class Anything(Document):
    value: Any = None

    model_config = {"arbitrary_types_allowed": True}


class Plain(Document):
    note: str | None = None
    data: dict[str, Any] = {}
    tags: list[Any] = []


ID = bson.ObjectId("000000000000000000000001")


def oid(number: int) -> bson.ObjectId:
    return bson.ObjectId(f"{number:024x}")


def ref(name: str, number: int = 100) -> bson.DBRef:
    return bson.DBRef(name, oid(number))


def link(target: type[Document]) -> Link[Any]:
    return Link(ref(target.__name__), target)


def two_outputs(document: Document, keep_nulls: bool = True) -> list[Any]:
    """The dump and the snapshot of one document, as dicts."""
    return [
        Encoder.dump(document, keep_nulls=keep_nulls),
        encode_tree(document, keep_nulls).to_dict(),
    ]


def documents() -> dict[str, Document]:
    return {
        "plain": Memo(text="x"),
        "extras": Loose(quantity=1, other="x", more=None),
        "revision": Revised(first=1, second=2),
        "keep nulls false": NullsOff(part=NullablePart(number=1)),
        "vehicle": Vehicle(color="red"),
        "bicycle": Bicycle(color="red", frame=1, wheels=2),
        "car": Car(color="red", body="b"),
        "bus": Bus(color="red", body="b", seats=3),
        "class value one": Circle(radius=1),
        "class value two": Square(side="a"),
        "list of links": Pointers(links=[link(Target), link(Target)]),
        "direct link": Pointer(link=link(Mirror)),
        "empty list of links": EmptyPointers(link=[]),
        "optional links set": OptionalLinks(
            link=link(Target), link_list=[link(Target)]
        ),
        "optional links none": OptionalLinks(),
        "back link": Mirror(),
        "optional back link": MaybeMirror(),
        "owner with links": Owner(name="o", vehicles=[link(Vehicle)]),
        "bson encoders": Priced(
            color=Tint.RED, stamp=datetime.datetime(2026, 1, 2, 3, 4, 5)
        ),
    }


TARGET = ref("Target")


def pair(value: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The same expectation with nulls kept and without nulls."""
    return (value, value)


# name -> (the document with nulls kept, the document without nulls). Key
# order: the class id key first, then the fields (parents first, a mixin
# after them); a link is its DBRef; a back link is not stored at all.
EXPECTED: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "plain": pair({"_id": ID, "text": "x"}),
    "extras": (
        {"_id": ID, "quantity": 1, "other": "x", "more": None},
        {"_id": ID, "quantity": 1, "other": "x"},
    ),
    "revision": (
        {"_id": ID, "_revision_id": None, "first": 1, "second": 2},
        {"_id": ID, "first": 1, "second": 2},
    ),
    "keep nulls false": (
        {"_id": ID, "note": None, "part": {"label": None, "number": 1}},
        {"_id": ID, "part": {"number": 1}},
    ),
    "vehicle": pair({"_class_id": "Vehicle", "_id": ID, "color": "red"}),
    "bicycle": pair(
        {
            "_class_id": "Vehicle.Bicycle",
            "_id": ID,
            "color": "red",
            "frame": 1,
            "wheels": 2,
        }
    ),
    "car": (
        {
            "_class_id": "Vehicle.Car",
            "_id": ID,
            "fuel": None,
            "color": "red",
            "body": "b",
        },
        {"_class_id": "Vehicle.Car", "_id": ID, "color": "red", "body": "b"},
    ),
    "bus": (
        {
            "_class_id": "Vehicle.Car.Bus",
            "_id": ID,
            "fuel": None,
            "color": "red",
            "body": "b",
            "seats": 3,
        },
        {
            "_class_id": "Vehicle.Car.Bus",
            "_id": ID,
            "color": "red",
            "body": "b",
            "seats": 3,
        },
    ),
    "class value one": pair(
        {"kind": "circle", "_id": ID, "radius": 1},
    ),
    "class value two": (
        {
            "kind": "square",
            "_id": ID,
            "side": "a",
            "partner": None,
        },
        {"kind": "square", "_id": ID, "side": "a"},
    ),
    "list of links": pair(
        {"_id": ID, "links": [TARGET, TARGET], "text": "TEST"}
    ),
    "direct link": pair({"_id": ID, "link": ref("Mirror"), "text": "TEST"}),
    "empty list of links": pair({"_id": ID, "link": [], "text": "TEST"}),
    "optional links set": pair(
        {"_id": ID, "link": TARGET, "link_list": [TARGET]}
    ),
    "optional links none": (
        {"_id": ID, "link": None, "link_list": None},
        {"_id": ID},
    ),
    "back link": pair({"_id": ID, "number": 1}),
    "optional back link": pair({"_id": ID, "number": 1}),
    "owner with links": pair(
        {"_id": ID, "name": "o", "vehicles": [ref("Vehicle")]}
    ),
    "bson encoders": pair(
        {
            "_id": ID,
            "color": "red!",
            "stamp": "2026-01-02T03:04:05.000000",
        }
    ),
}


@pytest.fixture
async def built():
    models = [
        Memo,
        Loose,
        Revised,
        NullsOff,
        Vehicle,
        Bicycle,
        Car,
        Bus,
        Owner,
        Shape,
        Circle,
        Square,
        Target,
        Mirror,
        MaybeMirror,
        Pointer,
        Pointers,
        EmptyPointers,
        OptionalLinks,
        Priced,
        Anything,
        Plain,
    ]
    async with init(*models):
        yield documents()


@pytest.fixture
async def small():
    async with init(Memo, Revised, Plain, Anything, Target, Shape, Circle):
        yield


def with_id(built: dict[str, Document], name: str) -> Document:
    document = built[name]
    document.id = ID
    return document


@pytest.mark.parametrize("name", list(EXPECTED))
@pytest.mark.parametrize("keep_nulls", [True, False])
def test_a_document_dumps_to_its_listed_values(built, name, keep_nulls):
    document = with_id(built, name)
    expected = EXPECTED[name][0 if keep_nulls else 1]

    dumped = Encoder.dump(document, keep_nulls=keep_nulls)

    assert same(dumped, expected), f"{dumped!r} != {expected!r}"


def test_a_document_without_an_id_encodes_it_as_none_and_dump_leaves_it_out(
    built,
):
    document = built["plain"]

    assert document.id is None
    assert same(Encoder().encode(document), {"_id": None, "text": "x"})
    assert same(Encoder.dump(document), {"text": "x"})
    assert "_id" not in encode_tree(document, True).to_dict()


@pytest.mark.parametrize(
    "name, exclude, expected",
    [
        ("plain", {"_id"}, {"text": "x"}),
        ("plain", {"text"}, {"_id": ID}),
        (
            "revision",
            {"_revision_id"},
            {"_id": ID, "first": 1, "second": 2},
        ),
        ("revision", {"_id", "_revision_id"}, {"first": 1, "second": 2}),
        (
            "car",
            {"_id", "fuel"},
            {"_class_id": "Vehicle.Car", "color": "red", "body": "b"},
        ),
        (
            "direct link",
            {"_id", "text"},
            {"link": ref("Mirror")},
        ),
    ],
    ids=[
        "id excluded",
        "field excluded",
        "revision excluded",
        "id and revision excluded",
        "class id stays",
        "link document",
    ],
)
def test_exclude_applies_to_the_document_itself(
    built, name, exclude, expected
):
    document = with_id(built, name)

    dumped = Encoder.dump(document, exclude=exclude)

    assert same(dumped, expected)


def test_documents_nested_in_documents_and_containers_keep_their_plan(built):
    nested = {
        "docs": [with_id(built, "car"), with_id(built, "class value one")],
        "map": {"a": with_id(built, "plain")},
    }

    encoded = Encoder().encode(nested)

    assert same(
        encoded,
        {
            "docs": [
                EXPECTED["car"][0],
                EXPECTED["class value one"][0],
            ],
            "map": {"a": EXPECTED["plain"][0]},
        },
    )


def test_custom_encoders_of_the_caller_do_not_reach_the_fields_of_a_document(
    built,
):
    document = with_id(built, "plain")
    upper = {str: lambda value: value.upper()}

    # the fields of a document are encoded by its own plan ...
    assert same(
        Encoder(custom_encoders=upper).encode(document), EXPECTED["plain"][0]
    )
    # ... while a plain container beside it is encoded by the caller's rule
    assert same(
        Encoder(custom_encoders=upper).encode({"k": "a", "d": document}),
        {"k": "A", "d": EXPECTED["plain"][0]},
    )


def test_a_revision_document_is_dumped_with_and_without_its_revision(built):
    document = built["revision"]

    assert "_revision_id" in Encoder.dump(document)
    assert "_revision_id" not in Encoder.dump(
        document, exclude={"_revision_id"}
    )


def test_dump_does_not_change_a_set_or_a_frozenset_of_the_caller(small):
    for exclude in ({"first"}, frozenset({"first"})):
        first = Encoder.dump(Revised(first=1), exclude=exclude)
        second = Encoder.dump(Revised(first=1), exclude=exclude)

        assert first == second
        assert "first" not in first
        assert set(exclude) == {"first"}


def test_a_document_with_bson_encoders_calls_back_for_the_encoded_fields(
    built,
):
    document = built["bson encoders"]
    beanie_core.count_callbacks(True)
    try:
        beanie_core.reset_callback_count()
        Encoder.dump(document)  # builds the plan
        before = beanie_core.callback_count()
        Encoder.dump(document)
        assert beanie_core.callback_count() > before
    finally:
        beanie_core.count_callbacks(False)
        beanie_core.reset_callback_count()


def test_a_back_link_is_not_written(
    built,
):
    pointer = Pointer(id=ID, link=link(Mirror))
    holder = MaybeMirror(id=ID)
    holder.echo = pointer

    assert "echo" not in Encoder.dump(holder)
    assert Encoder.dump(Mirror(id=ID)) == EXPECTED["back link"][0]


def test_a_document_becomes_its_fields_with_the_id_first(small):
    document = Memo(text="x")
    expected = {"_id": document.id, "text": "x"}

    assert same(Encoder().encode(document), expected)
    assert same(
        Encoder().encode([document, {"nested": document}]),
        [expected, {"nested": expected}],
    )


def test_a_link_becomes_its_dbref(built):
    dbref = bson.DBRef("c", bson.ObjectId())
    held = Link(dbref, Target)

    assert same(Encoder().encode(held), dbref)
    assert same(Encoder().encode([held, {"x": held}]), [dbref, {"x": dbref}])


def test_a_document_with_links_encodes_each_link_as_a_dbref(built):
    dbref = bson.DBRef("Target", bson.ObjectId())
    held = Link(dbref, Target)
    document = Pointers(links=[held, held])

    assert same(
        Encoder().encode(document),
        {"_id": document.id, "links": [dbref, dbref], "text": "TEST"},
    )


def test_an_unresolved_link_in_a_plain_container_is_its_ref(built):
    dbref = bson.DBRef("Target", ID)
    held = Link(dbref, Target)

    assert Encoder().encode({"l": [held]}) == {"l": [dbref]}


def test_the_class_id_key_is_the_setting_and_comes_before_the_id(built):
    circle = Circle(id=ID, radius=2)

    for result in two_outputs(circle):
        assert list(result)[:2] == ["kind", "_id"]
        assert result["kind"] == "circle"
    assert Encoder.dump(circle) == {
        "kind": "circle",
        "_id": ID,
        "radius": 2,
    }


def test_a_child_of_a_root_gets_its_class_value_from_its_settings(built):
    encoded = Encoder().encode(Circle(radius=5))

    assert encoded[Circle.beanie_model.settings.class_key] == "circle"


def test_the_snapshot_never_holds_the_revision_and_the_dump_does(built):
    revision = uuid.uuid4()
    document = Revised(id=ID, first=1, beanie_revision_id=revision)

    dump = Encoder.dump(document)
    tree = encode_tree(document, True).to_dict()

    assert dump["_revision_id"] == bson.Binary.from_uuid(revision)
    assert "_revision_id" not in tree
    assert tree == Encoder.dump(document, exclude={"_revision_id"})
    assert list(tree) == ["_id", "first", "second"]


@pytest.mark.parametrize(
    "value",
    [bson.Timestamp(1, 2), bson.DatetimeMS(5)],
    ids=["Timestamp", "DatetimeMS"],
)
def test_timestamp_and_datetime_ms_are_kept(small, value):
    document = Anything(id=ID, value=value)
    for result in two_outputs(document):
        assert result["value"] is value or same(result["value"], value)
    tree = encode_tree(document, True)
    assert tree.equals(encode_tree(Anything(id=ID, value=value), True))
    other = (
        bson.Timestamp(1, 3)
        if isinstance(value, bson.Timestamp)
        else bson.DatetimeMS(6)
    )
    assert not tree.equals(encode_tree(Anything(id=ID, value=other), True))


def test_a_document_in_a_plain_model_gets_its_class_id_and_its_own_rules(
    built,
):
    circle = Circle(id=ID)

    result = Encoder().encode(Container(inside=circle, listed=[circle]))

    expected = Encoder.dump(circle)
    assert result == {"inside": expected, "listed": [expected]}
    assert next(iter(result["inside"])) == "kind"


def test_a_key_with_a_dollar_or_a_dot_is_in_every_output(small):
    document = Plain(id=ID, data={"$set": 1, "a.b": {"$in": [1]}})

    for result in two_outputs(document):
        assert result["data"] == {"$set": 1, "a.b": {"$in": [1]}}
