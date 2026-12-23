"""The `Indexed` mark as it is READ from the annotation of a field
(`get_index_attributes`): in the metadata of an `Annotated`, inside an
optional, on the items of a list; a mark on the value of a dict is not read and
two marks on one field are refused."""

from typing import Annotated

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.utils.typing import get_index_attributes
from beanie.exceptions import ModelError
from beanie.fields import Indexed

pytestmark = pytest.mark.unit


class Gadget(Document):
    sku: Annotated[str, Indexed(unique=True)]
    code: Annotated[str, Indexed(index_type="text")]
    tag: Annotated[str | None, Indexed()] = None
    tags: list[Annotated[str, Indexed()]] = []
    note: Annotated[str, "note"] = ""
    plain: str = ""


class Crate(BaseModel):
    labels: dict[str, Annotated[str, Indexed()]]


class Doubled(BaseModel):
    sku: Annotated[str, Indexed(), Indexed(unique=True)]


def marks_of(name: str):
    return get_index_attributes(Gadget.model_fields[name], f"Gadget.{name}")


def test_the_mark_in_the_metadata_gives_the_type_and_the_options():
    assert marks_of("sku") == (1, {"unique": True})


def test_the_mark_with_a_named_index_type_gives_that_type():
    assert marks_of("code") == ("text", {})


def test_the_mark_is_read_inside_an_optional():
    assert marks_of("tag") == (1, {})


def test_the_mark_on_the_items_of_a_list_is_read():
    assert marks_of("tags") == (1, {})


@pytest.mark.parametrize("name", ["note", "plain"])
def test_a_field_without_a_mark_has_no_index_attributes(name: str):
    assert marks_of(name) is None


def test_a_mark_on_the_value_of_a_dict_is_not_read():
    labels = Crate.model_fields["labels"]

    assert get_index_attributes(labels, "Crate.labels") is None


def test_two_marks_on_one_field_are_refused_with_a_hint():
    with pytest.raises(ModelError) as caught:
        get_index_attributes(Doubled.model_fields["sku"], "Doubled.sku")

    assert str(caught.value) == "Doubled.sku has two Indexed marks"
    assert caught.value.beanie_hint == (
        "Use one Indexed(...) per field and put further indexes in "
        "Settings.indexes."
    )
    assert caught.value.beanie_code == "model"
