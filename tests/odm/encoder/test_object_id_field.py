"""A `PydanticObjectId` field: what it takes, what it refuses, how it is
dumped and what its JSON schema says."""

import copy
import json
import pickle

import pytest
from bson import ObjectId
from bson.errors import InvalidId
from pydantic import BaseModel, TypeAdapter, ValidationError

from beanie._odm.fields import BeanieObjectId, PydanticObjectId

pytestmark = pytest.mark.unit

HEX = "5eb7cf5a86d9755df3a6c593"


class Owner(BaseModel):
    ref: BeanieObjectId


class MaybeOwner(BaseModel):
    ref: PydanticObjectId | None = None


class ThreeOwners(BaseModel):
    first: BeanieObjectId
    second: BeanieObjectId
    third: BeanieObjectId | None = None


class SubObjectId(BeanieObjectId):
    """A subclass of the id class, given to a field."""


def test_the_two_names_are_one_class():
    assert PydanticObjectId is BeanieObjectId
    assert issubclass(BeanieObjectId, ObjectId)
    assert BeanieObjectId.__name__ == "BeanieObjectId"


def test_the_value_behaves_like_an_object_id():
    one = BeanieObjectId(HEX)
    assert one == ObjectId(HEX)
    assert hash(one) == hash(ObjectId(HEX))
    assert str(one) == HEX
    assert repr(one) == repr(ObjectId(HEX))
    assert isinstance(BeanieObjectId(), BeanieObjectId)
    assert BeanieObjectId() != BeanieObjectId()
    assert BeanieObjectId(ObjectId(HEX)) == one


def test_an_invalid_text_raises_invalid_id():
    with pytest.raises(InvalidId):
        BeanieObjectId("nope")


def test_copy_and_pickle_give_the_same_class():
    one = BeanieObjectId(HEX)
    for other in (
        copy.copy(one),
        copy.deepcopy(one),
        pickle.loads(pickle.dumps(one)),
    ):
        assert type(other) is BeanieObjectId
        assert other == one


@pytest.mark.parametrize(
    "value",
    [
        ObjectId(HEX),
        BeanieObjectId(HEX),
        HEX,
        HEX.upper(),
        HEX[:12] + HEX[12:].upper(),
        HEX.encode(),
        HEX.upper().encode(),
    ],
)
def test_a_python_value_in_any_accepted_form_becomes_the_id_class(value):
    result = Owner(ref=value).ref
    assert type(result) is BeanieObjectId
    assert result == ObjectId(HEX)


def test_an_object_id_is_copied_into_a_new_object_of_the_class():
    original = BeanieObjectId(HEX)
    assert Owner(ref=original).ref is not original

    result = Owner(ref=SubObjectId(HEX)).ref
    assert type(result) is BeanieObjectId
    assert result == original


@pytest.mark.parametrize(
    "value",
    [
        HEX[:23],
        HEX + "a",
        HEX[:-1] + "g",
        HEX[:-1] + " ",
        HEX + "\n",
        " " + HEX,
        "",
        b"abcdefabcdef",
        b"\xff" * 24,
        bytearray(HEX.encode()),
        5,
        1.5,
        [HEX],
        {"$oid": HEX},
        HEX.encode()[:23],
    ],
)
def test_a_python_value_that_is_not_an_id_is_refused(value):
    with pytest.raises(ValidationError):
        Owner(ref=value)


def test_none_is_refused_when_required_and_taken_when_optional():
    with pytest.raises(ValidationError):
        Owner(ref=None)
    assert MaybeOwner(ref=None).ref is None
    assert MaybeOwner().ref is None
    assert MaybeOwner(ref=HEX).ref == ObjectId(HEX)


@pytest.mark.parametrize(
    "text", [HEX, HEX.upper(), HEX[:12] + HEX[12:].upper()]
)
def test_json_takes_24_hex_digits_in_any_case(text):
    result = Owner.model_validate_json(json.dumps({"ref": text})).ref
    assert result == ObjectId(HEX)
    assert type(result) is BeanieObjectId


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps({"ref": HEX[:23]}),
        json.dumps({"ref": HEX + "a"}),
        json.dumps({"ref": HEX[:-1] + "g"}),
        json.dumps({"ref": ""}),
        '{"ref": 5}',
        '{"ref": null}',
        '{"ref": [1]}',
        json.dumps({"ref": {"$oid": HEX}}),
    ],
)
def test_json_that_is_not_an_id_is_refused(raw):
    with pytest.raises(ValidationError):
        Owner.model_validate_json(raw)


def test_json_null_is_taken_by_an_optional_field():
    assert MaybeOwner.model_validate_json('{"ref": null}').ref is None


def test_python_and_json_read_the_same_case_the_same_way():
    upper = HEX.upper()
    assert (
        Owner(ref=upper).ref
        == Owner.model_validate_json(json.dumps({"ref": upper})).ref
    )


def test_the_json_dump_is_lower_case_hex():
    owner = Owner(ref=HEX.upper())
    assert owner.model_dump(mode="json") == {"ref": HEX}
    assert json.loads(owner.model_dump_json()) == {"ref": HEX}


def test_the_json_dump_of_a_dict_key_is_lower_case_hex():
    adapter = TypeAdapter(dict[BeanieObjectId, int])
    key = BeanieObjectId(HEX)
    assert json.loads(adapter.dump_json({key: 1})) == {HEX: 1}
    assert adapter.dump_python({key: 1}, mode="json") == {HEX: 1}


def test_the_python_dump_keeps_the_object():
    dumped = Owner(ref=HEX).model_dump()["ref"]
    assert type(dumped) is BeanieObjectId
    assert dumped == ObjectId(HEX)


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_the_json_schema_has_one_shared_definition(mode):
    schema = Owner.model_json_schema(mode=mode)
    assert schema["properties"]["ref"] == {"$ref": "#/$defs/BeanieObjectId"}
    definition = schema["$defs"]["BeanieObjectId"]
    assert definition["type"] == "string"
    assert definition["minLength"] == 24
    assert definition["maxLength"] == 24
    assert definition["pattern"] == "^[0-9a-fA-F]{24}$"
    assert definition["examples"] == [HEX]


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_many_fields_of_the_type_share_the_one_definition(mode):
    schema = ThreeOwners.model_json_schema(mode=mode)
    assert list(schema["$defs"]) == ["BeanieObjectId"]
    ref = {"$ref": "#/$defs/BeanieObjectId"}
    assert schema["properties"]["first"] == ref
    assert schema["properties"]["second"] == ref
    assert schema["properties"]["third"]["anyOf"] == [ref, {"type": "null"}]
