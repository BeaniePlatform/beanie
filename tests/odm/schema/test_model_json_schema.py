"""Unit tests for Document.model_json_schema behavior with excluded fields,
aliases, inheritance, and schema metadata."""

import pytest
from pydantic import Field

from beanie import Document

pytestmark = pytest.mark.unit


class Article(Document):
    title: str
    visible_count: int = 1
    hidden_default: int = Field(default=2, exclude=True)
    hidden_required: int = Field(exclude=True)


class FeaturedArticle(Article):
    highlight: str = ""


class SecretOnlyRecord(Document):
    secret_code: int = Field(exclude=True)


class AliasedRecord(Document):
    shown_field: str = Field(alias="shown_alias", default="")
    gone_field: str = Field(alias="gone_alias", exclude=True, default="")


SCHEMA_MODES = ["validation", "serialization"]


@pytest.mark.parametrize("mode", SCHEMA_MODES)
def test_excluded_fields_are_omitted_from_properties(mode: str) -> None:
    properties = Article.model_json_schema(mode=mode)["properties"]
    assert "hidden_default" not in properties
    assert "hidden_required" not in properties
    assert "revision_id" not in properties


@pytest.mark.parametrize("mode", SCHEMA_MODES)
def test_excluded_required_field_is_not_in_required(mode: str) -> None:
    schema = Article.model_json_schema(mode=mode)
    assert "hidden_required" not in schema.get("required", [])


@pytest.mark.parametrize("mode", SCHEMA_MODES)
def test_non_excluded_fields_stay_in_properties_and_required(
    mode: str,
) -> None:
    schema = Article.model_json_schema(mode=mode)
    expected_id_key = "id" if mode == "validation" else "_id"
    assert {expected_id_key, "title", "visible_count"} <= set(
        schema["properties"]
    )
    assert "title" in schema["required"]


def test_empty_required_list_is_dropped() -> None:
    schema = SecretOnlyRecord.model_json_schema()
    assert "required" not in schema
    assert "secret_code" not in schema["properties"]


def test_id_field_uses_id_for_validation_and_underscore_id_for_serialization() -> (
    None
):
    validation_properties = Article.model_json_schema(mode="validation")[
        "properties"
    ]
    assert "id" in validation_properties
    assert "_id" not in validation_properties

    serialization_properties = Article.model_json_schema(mode="serialization")[
        "properties"
    ]
    assert "_id" in serialization_properties
    assert "id" not in serialization_properties


@pytest.mark.parametrize("mode", SCHEMA_MODES)
def test_aliased_fields_use_aliases_and_excluded_aliases_stay_out(
    mode: str,
) -> None:
    properties = AliasedRecord.model_json_schema(mode=mode)["properties"]
    assert "shown_alias" in properties
    assert "gone_alias" not in properties
    assert "gone_field" not in properties


@pytest.mark.parametrize("mode", SCHEMA_MODES)
def test_inherited_excluded_field_stays_out_of_child_schema(mode: str) -> None:
    schema = FeaturedArticle.model_json_schema(mode=mode)
    assert "hidden_required" not in schema["properties"]
    assert "hidden_required" not in schema.get("required", [])
    assert "highlight" in schema["properties"]


def test_schema_title_type_and_defs_remain_intact() -> None:
    schema = Article.model_json_schema()
    assert schema["title"] == "Article"
    assert schema["type"] == "object"
    assert "$defs" in schema
