"""The model class that a field annotation points to is the first pydantic
model it names, through Optional, unions, lists and dicts; a dataclass in the
annotation is not a model class and never hides one."""

import dataclasses

import pytest
from pydantic import BaseModel

from beanie._odm.utils.field_shapes import model_class_of

pytestmark = pytest.mark.unit


@dataclasses.dataclass
class Point:
    x: int


class Part(BaseModel):
    name: str


class Other(BaseModel):
    title: str


def test_a_model_is_found():
    assert model_class_of(Part) is Part


def test_a_model_is_found_in_an_optional_a_list_and_a_dict():
    assert model_class_of(Part | None) is Part
    assert model_class_of(list[Part]) is Part
    assert model_class_of(dict[str, Part]) is Part


def test_a_dataclass_alone_is_not_a_model_class():
    assert model_class_of(Point) is None
    assert model_class_of(list[Point]) is None


def test_a_model_after_a_dataclass_in_a_union_is_found():
    assert model_class_of(Point | Part) is Part


def test_a_model_after_a_dataclass_in_a_list_of_a_union_is_found():
    assert model_class_of(list[Point | Part]) is Part


def test_a_model_before_a_dataclass_in_a_union_is_found():
    assert model_class_of(Part | Point) is Part


def test_the_first_of_two_models_in_a_union_is_found():
    assert model_class_of(Part | Other) is Part
    assert model_class_of(Other | Part) is Other


def test_the_first_of_two_models_in_a_list_of_a_union_is_found():
    assert model_class_of(list[Part | Other]) is Part
    assert model_class_of(list[Other | Part]) is Other
