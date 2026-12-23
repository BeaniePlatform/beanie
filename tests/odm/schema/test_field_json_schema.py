from decimal import Decimal
from typing import Annotated

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, BeanieObjectId, Indexed, Link

pytestmark = pytest.mark.unit


class LedgerBalance(Document):
    subtotal: Decimal
    tax: Decimal = Decimal("0.00")


class BookChapter(Document):
    heading: str


class BookShelf(Document):
    chapters: list[Link[BookChapter]]


class ReviewAuthor(Document):
    name: str


class ReviewBoard(Document):
    authors: list[BackLink[ReviewAuthor]] = Field(
        json_schema_extra={"original_field": "board"}
    )


class IndexedReference(Document):
    external_id: Annotated[BeanieObjectId, Indexed()]


class DirectLinkOwner(Document):
    chapter: Link[BookChapter]


class OptionalLinkOwner(Document):
    chapter: Link[BookChapter] | None = None


class DirectBackLinkOwner(Document):
    author: BackLink[ReviewAuthor] = Field(
        json_schema_extra={"original_field": "owner"}
    )


def test_decimal_fields_json_schema_allows_number_and_string() -> None:
    schema = LedgerBalance.model_json_schema()

    for field_name in ("subtotal", "tax"):
        prop = schema["properties"][field_name]
        types = {entry.get("type") for entry in prop["anyOf"]}
        assert {"number", "string"}.issubset(types)


def test_link_list_json_schema_includes_dbref_reference_and_object() -> None:
    schema = BookShelf.model_json_schema()
    prop = schema["properties"]["chapters"]

    assert prop["type"] == "array"
    alternatives = prop["items"]["anyOf"]
    assert len(alternatives) == 3
    assert all(alt["type"] == "object" for alt in alternatives)

    property_sets = [set(alt.get("properties", {})) for alt in alternatives]
    assert {"$ref", "$id"} in property_sets
    assert {"id", "collection"} in property_sets
    assert set() in property_sets


def test_back_link_list_json_schema_uses_array_of_objects() -> None:
    schema = ReviewBoard.model_json_schema()
    prop = schema["properties"]["authors"]

    assert prop["type"] == "array"
    assert prop["items"]["type"] == "object"


@pytest.mark.parametrize(
    "model_cls",
    [
        LedgerBalance,
        IndexedReference,
        DirectLinkOwner,
        OptionalLinkOwner,
        BookShelf,
        DirectBackLinkOwner,
        ReviewBoard,
    ],
)
def test_serialization_json_schema_succeeds_for_field_types(
    model_cls: type[Document],
) -> None:
    schema = model_cls.model_json_schema(mode="serialization")

    assert isinstance(schema, dict)
    assert "properties" in schema
