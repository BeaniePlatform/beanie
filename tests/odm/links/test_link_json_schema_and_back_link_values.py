"""The JSON the library reads for a link or a back link and the JSON Schema it
publishes: the schema of `Link[T]` has three options (a reference object, the
old object, a document), `BackLink[T]` is an object; a back link takes
`{"collection": ...}` (an empty placeholder) or a document and refuses any
other value."""

import json
from typing import TypeVar

import pytest
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from beanie import Document
from beanie.exceptions import CollectionNotInitializedError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.contract

T = TypeVar("T")


class Owner(Document):
    name: str = ""
    cars: list[BackLink["Car"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )


class Car(Document):
    plate: str = ""
    owner: Link[Owner] | None = None


class Valet(Document):
    car: BackLink[Car] = Field(json_schema_extra={"original_field": "owner"})


class Archive(Document):
    """Never given to init."""

    n: int = 0


@pytest.fixture
async def database():
    async with init(Owner, Car) as database:
        yield database


@pytest.fixture
async def valet_database():
    async with init(Owner, Car, Valet) as database:
        yield database


def located_at(error: ValidationError, *place):
    return any(item["loc"][: len(place)] == place for item in error.errors())


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_link_schema(database, mode):
    schema = TypeAdapter(Link[Owner]).json_schema(mode=mode)
    assert schema["anyOf"] == [
        {
            "type": "object",
            "properties": {
                "$ref": {"type": "string"},
                "$id": {"type": "string"},
            },
            "required": ["$ref", "$id"],
        },
        {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "collection": {"type": "string"},
            },
            "required": ["id", "collection"],
        },
        {"type": "object", "additionalProperties": True},
    ]
    optional = TypeAdapter(Link[Owner] | None).json_schema(mode=mode)
    assert {"type": "null"} in optional["anyOf"]


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_backlink_schema(database, mode):
    schema = TypeAdapter(BackLink[Car]).json_schema(mode=mode)
    assert schema == {"type": "object", "additionalProperties": True}
    assert (
        Owner.model_json_schema(mode=mode)["properties"]["cars"][
            "original_field"
        ]
        == "owner"
    )


def back(value, target=Car):
    return TypeAdapter(BackLink[target]).validate_python(value)


def test_backlink_dict_and_model(database):
    built = back({"plate": "x"})
    assert isinstance(built, Car)
    assert built.plate == "x"
    assert isinstance(back({}), Car)
    car = Car(plate="p")
    built = back(car)
    assert isinstance(built, Car)
    assert built.plate == "p"
    with pytest.raises(ValidationError):
        back({"plate": [1, 2]})


def test_backlink_of_another_class_and_none(database):
    for value in (BackLink(Owner), None):
        built = back(value)
        assert type(built) is BackLink
        assert built.document_class is Car


def test_backlink_subclass_builds_its_own_class(database):
    class MyBack(BackLink[T]):
        pass

    adapter = TypeAdapter(MyBack[Car])
    assert type(adapter.validate_python(None)) is MyBack
    assert type(adapter.validate_python({"plate": "x"})) is Car


@pytest.mark.parametrize("value", [5, "5", [1], b"x", 1.5])
def test_backlink_refuses_other_values(database, value):
    with pytest.raises(ValidationError):
        back(value)


def test_backlink_json_rows(valet_database):
    loaded = Owner.model_validate_json(
        json.dumps({"name": "z", "cars": [{"collection": "Car"}]})
    )
    assert type(loaded.cars[0]) is BackLink
    assert loaded.cars[0].document_class is Car
    loaded = Owner.model_validate_json(
        json.dumps({"cars": [{"id": "x", "collection": "Car"}]})
    )
    assert type(loaded.cars[0]) is BackLink
    loaded = Owner.model_validate_json(json.dumps({"cars": [{"plate": "x"}]}))
    assert isinstance(loaded.cars[0], Car)
    assert isinstance(
        Valet.model_validate_json('{"car": {"collection": "c"}}').car,
        BackLink,
    )
    for bad in ('"text"', "5", "[1]", "null"):
        with pytest.raises(ValidationError):
            Valet.model_validate_json('{"car": ' + bad + "}")


@pytest.mark.parametrize("bad, kind", [('"text"', "str"), ("5", "int")])
def test_a_json_back_link_that_is_not_an_object_says_what_it_got(
    valet_database, bad, kind
):
    with pytest.raises(ValidationError) as caught:
        Valet.model_validate_json('{"car": ' + bad + "}")
    error = caught.value.errors()[0]
    assert error["msg"] == (
        f"Value error, From JSON a back link needs an object, not a {kind}."
    )
    assert error["ctx"]["error"].beanie_hint == (
        "Pass a JSON object (a dict) for a back link."
    )


def test_backlink_target_failures(valet_database):
    class ArchiveHolder(BaseModel):
        cars: BackLink[Archive]

    with pytest.raises(CollectionNotInitializedError):
        ArchiveHolder.model_validate({"cars": {"n": 1}})
    assert isinstance(Valet.model_validate({}).car, BackLink)


def test_a_backlink_has_no_default_of_its_own(database):
    class Plain(BaseModel):
        car: BackLink[Car]

    with pytest.raises(ValidationError) as caught:
        Plain.model_validate({})
    assert caught.value.errors()[0]["type"] == "missing"
    assert located_at(caught.value, "car")
    assert Plain.model_json_schema()["required"] == ["car"]


@pytest.mark.parametrize(
    "document",
    [
        {"owner": {"id": "656565656565656565656565", "collection": "Owner"}},
        {"owner": {"$ref": "Owner", "$id": "656565656565656565656565"}},
        {"owner": {"name": "z"}},
        {"owner": "656565656565656565656565"},
        {"owner": None},
    ],
)
def test_every_json_form_of_a_link_loads(database, document):
    loaded = Car.model_validate_json(json.dumps(document))
    if isinstance(document["owner"], dict) and "name" in document["owner"]:
        assert isinstance(loaded.owner, Owner)
    elif document["owner"] is None:
        assert loaded.owner is None
    else:
        assert type(loaded.owner) is Link
        assert str(loaded.owner.ref.id) == "656565656565656565656565"


@pytest.mark.parametrize("bad", ["7", '["a"]'])
def test_a_number_or_a_list_for_a_link_is_refused(database, bad):
    with pytest.raises(ValidationError):
        Car.model_validate_json('{"owner": ' + bad + "}")
