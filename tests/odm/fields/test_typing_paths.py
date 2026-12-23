"""Dotted paths into models and dicts (`beanie/_odm/utils/typing.py`): the names
that may start a path, the stored spelling of a path, and reading and writing
a value at a path. A path names a field by its stored key or by its attribute
name; the stored key wins when two fields claim one name."""

from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from beanie._odm.utils.typing import (
    attribute_of,
    field_names,
    get_extra_field_info,
    get_path,
    set_path,
    stored_path,
)

pytestmark = pytest.mark.unit


class Address(BaseModel):
    city: str
    zip_code: str = Field(alias="zip")


class Parcel(BaseModel):
    label: str = Field("x", alias="lbl")
    address: Address = Address(city="a", zip="b")
    weight: int = 0
    fragile: bool = False
    note: str = ""
    items: list[int] = []


class Crossed(BaseModel):
    first: int = Field(1, alias="second")
    second: int = Field(2, alias="third")


class Sealed(BaseModel):
    code: int = Field(1, frozen=True)


class Checked(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    amount: int = 0


class Weighing(BaseModel):
    net: int = Field(0, json_schema_extra={"unit": "kg", "nothing": None})
    gross: int = 0
    tare: int = Field(0, json_schema_extra=lambda schema: None)


def a_parcel() -> Parcel:
    return Parcel(address=Address(city="Oslo", zip="0150"))


def test_the_names_that_start_a_path_are_stored_keys_then_attribute_names():
    assert field_names(Parcel) == [
        "lbl",
        "address",
        "weight",
        "fragile",
        "note",
        "items",
        "label",
    ]


def test_the_names_of_a_model_with_an_alias_list_the_alias_before_the_name():
    assert field_names(Address) == ["city", "zip", "zip_code"]


def test_when_an_alias_is_the_name_of_another_field_the_stored_key_comes_first():
    assert field_names(Crossed) == ["second", "third", "first"]


@pytest.mark.parametrize(
    "name, attribute",
    [
        pytest.param("lbl", "label", id="a-stored-key"),
        pytest.param("label", "label", id="an-attribute-name"),
        pytest.param("address", "address", id="a-field-without-alias"),
        pytest.param("zip", None, id="a-key-of-another-model"),
        pytest.param("nothing", None, id="an-unknown-name"),
    ],
)
def test_the_attribute_of_a_name_is_the_field_the_name_points_at(
    name: str, attribute: str | None
):
    assert attribute_of(Parcel, name) == attribute


@pytest.mark.parametrize(
    "name, attribute",
    [
        pytest.param("first", "first", id="a-name-that-is-no-stored-key"),
        pytest.param("second", "first", id="the-stored-key-beats-a-name"),
        pytest.param("third", "second", id="a-stored-key"),
    ],
)
def test_a_stored_key_beats_the_attribute_name_of_another_field(
    name: str, attribute: str
):
    assert attribute_of(Crossed, name) == attribute


@pytest.mark.parametrize(
    "path, stored",
    [
        pytest.param("label", "lbl", id="a-name"),
        pytest.param("lbl", "lbl", id="a-stored-key"),
        pytest.param("label.more.deeper", "lbl.more.deeper", id="a-long-path"),
        pytest.param("address.city", "address.city", id="a-nested-field"),
        pytest.param(
            "address.zip_code",
            "address.zip_code",
            id="a-nested-name-is-not-translated",
        ),
        pytest.param("nothing.x", "nothing.x", id="an-unknown-first-segment"),
        pytest.param("nothing", "nothing", id="an-unknown-name"),
        pytest.param("", "", id="the-empty-path"),
    ],
)
def test_the_first_segment_of_a_path_is_spelled_as_the_field_is_stored(
    path: str, stored: str
):
    assert stored_path(Parcel, path) == stored


@pytest.mark.parametrize(
    "path, stored",
    [("first", "second"), ("second", "second"), ("third", "third")],
)
def test_the_stored_spelling_gives_the_first_declared_field_the_shared_name(
    path: str, stored: str
):
    assert stored_path(Crossed, path) == stored


@pytest.mark.parametrize(
    "path, expected",
    [
        pytest.param("address.city", "Oslo", id="nested-by-name"),
        pytest.param("lbl", "x", id="by-stored-key"),
        pytest.param("label", "x", id="by-attribute-name"),
        pytest.param("address.zip", "0150", id="nested-by-stored-key"),
        pytest.param(
            "address.zip_code", "0150", id="nested-by-attribute-name"
        ),
        pytest.param("note", "", id="an-empty-text"),
        pytest.param("items", [], id="an-empty-list"),
    ],
)
def test_a_path_reads_through_models_by_stored_key_or_by_name(
    path: str, expected: Any
):
    assert get_path(a_parcel(), path) == expected


def test_a_whole_nested_model_is_read_as_it_is():
    assert get_path(a_parcel(), "address") == Address(city="Oslo", zip="0150")


def test_falsy_values_are_returned_as_they_are_and_not_as_none():
    parcel = a_parcel()

    assert get_path(parcel, "weight") == 0
    assert get_path(parcel, "weight") is not None
    assert get_path(parcel, "fragile") is False


def test_a_path_reads_through_dicts_and_through_models_inside_dicts():
    assert get_path({"depot": {"weight": 3}}, "depot.weight") == 3
    stop = {"depot": Address(city="Oslo", zip="0150")}
    assert get_path(stop, "depot.city") == "Oslo"


@pytest.mark.parametrize(
    "value, path",
    [
        pytest.param(a_parcel(), "nothing", id="an-unknown-field"),
        pytest.param(
            a_parcel(), "address.nothing", id="an-unknown-nested-field"
        ),
        pytest.param({"depot": 1}, "yard", id="an-unknown-key"),
        pytest.param({"depot": None}, "depot.weight", id="a-none-parent"),
        pytest.param(None, "depot", id="a-none-value"),
        pytest.param({"depot": 1}, "", id="the-empty-path-of-a-dict"),
        pytest.param({"depot": [10, 20]}, "depot.0", id="a-list-position"),
    ],
)
def test_a_path_that_leads_nowhere_gives_none(value: Any, path: str):
    assert get_path(value, path) is None


def test_a_number_in_a_path_is_a_dict_key_not_a_list_position():
    assert get_path({"depot": {"0": "zero"}}, "depot.0") == "zero"


def test_the_empty_path_is_one_empty_key():
    assert get_path({"": 5}, "") == 5


def test_the_first_declared_field_wins_a_name_that_two_fields_claim():
    crossed = Crossed(second=5, third=6)

    assert get_path(crossed, "second") == 5
    assert get_path(crossed, "third") == 6


def test_a_value_is_written_at_a_stored_key_and_at_a_name():
    parcel = a_parcel()

    assert set_path(parcel, "lbl", "N") is True
    assert parcel.label == "N"
    assert set_path(parcel, "label", "M") is True
    assert parcel.label == "M"


def test_a_value_is_written_into_a_nested_model():
    parcel = a_parcel()

    assert set_path(parcel, "address.city", "Rome") is True
    assert parcel.address.city == "Rome"


def test_a_falsy_value_is_written_like_any_other():
    parcel = Parcel(weight=5)

    assert set_path(parcel, "weight", 0) is True
    assert parcel.weight == 0


@pytest.mark.parametrize("path", ["nothing", "address.nothing"])
def test_an_unknown_name_on_a_model_is_not_created(path: str):
    parcel = a_parcel()
    before = parcel.model_dump()

    assert set_path(parcel, path, 1) is False
    assert parcel.model_dump() == before


def test_a_dict_gets_old_and_new_keys():
    depot = {"load": {"weight": 1}}

    assert set_path(depot, "load.height", 3) is True
    assert set_path(depot, "top", 1) is True
    assert depot == {"load": {"weight": 1, "height": 3}, "top": 1}


def test_a_missing_parent_is_never_created():
    depot: dict[str, Any] = {}

    assert set_path(depot, "load.weight", 1) is False
    assert depot == {}


def test_a_model_inside_a_dict_is_written_into():
    stop = Address(city="Oslo", zip="0150")
    depot = {"stop": stop}

    assert set_path(depot, "stop.city", "Rome") is True
    assert stop.city == "Rome"


@pytest.mark.parametrize(
    "parent",
    [
        pytest.param(None, id="none"),
        pytest.param([1, 2], id="a-list"),
        pytest.param(5, id="a-number"),
        pytest.param("text", id="a-text"),
        pytest.param((1, 2), id="a-tuple"),
    ],
)
def test_a_parent_that_is_no_model_and_no_dict_is_left_alone(parent: Any):
    depot = {"load": parent}

    assert set_path(depot, "load.weight", 1) is False
    assert depot == {"load": parent}


def test_a_frozen_field_raises_the_error_of_pydantic():
    with pytest.raises(ValidationError, match="Field is frozen"):
        set_path(Sealed(), "code", 2)


def test_a_value_that_fails_validation_on_assignment_raises_the_error_of_pydantic():
    with pytest.raises(ValidationError, match="valid integer"):
        set_path(Checked(), "amount", "many")


def test_an_extra_info_of_a_field_is_read_from_its_json_schema_extra():
    fields = Weighing.model_fields

    assert get_extra_field_info(fields["net"], "unit") == "kg"


@pytest.mark.parametrize(
    "field, parameter",
    [
        pytest.param("net", "nothing", id="a-key-with-none"),
        pytest.param("net", "missing", id="a-missing-key"),
        pytest.param("gross", "unit", id="no-extra"),
        pytest.param("tare", "unit", id="a-function-as-extra"),
    ],
)
def test_an_extra_info_that_is_not_there_is_none(field: str, parameter: str):
    assert (
        get_extra_field_info(Weighing.model_fields[field], parameter) is None
    )
