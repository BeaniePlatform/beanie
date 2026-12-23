"""Setup-time argument validation for `beanie.fastapi` helpers and `id_type_of`.

Checks that invalid arguments to `by_id`, `beanie_lifespan`, and `pagination`
fail loudly with `FastAPISetupError` and a hint at setup time, rather than
surfacing later at app startup or on the first request.
"""

from typing import Any

import pytest
from fastapi import FastAPI

from beanie import Document
from beanie._odm.utils.id_type import id_type_of
from beanie.exceptions import FastAPISetupError, ModelError
from beanie.fastapi import (
    BeanieLifespan,
    Pagination,
    beanie_lifespan,
    by_id,
    pagination,
)
from beanie.fields import PydanticObjectId
from tests.ci.optional_imports import raised

pytestmark = pytest.mark.unit


class Product(Document):
    name: str
    price: float


class NumericRecord(Document):
    id: int
    label: str


class FlexibleRecord(Document):
    id: int | str
    label: str


class OptionalFlexibleRecord(Document):
    id: int | str | None = None
    label: str


# -- optional dependency guard ------------------------------------------------


@pytest.mark.parametrize(
    "missing_packages",
    [{"fastapi", "starlette"}, {"starlette"}],
)
def test_importing_beanie_fastapi_without_deps_names_fastapi_extra(
    missing_packages: set[str],
):
    found = raised(missing_packages, "import beanie.fastapi")
    assert found is not None
    assert found["kind"] == "MissingDependencyError"
    assert "beanie[fastapi]" in found["text"]
    assert "beanie[fastapi]" in found["hint"]
    assert "auth-starlette" not in found["text"]
    assert "auth-starlette" not in found["hint"]


# -- by_id setup validation ---------------------------------------------------


@pytest.mark.parametrize("param", ["product-id", "class", "", "1id", "a b"])
def test_by_id_rejects_non_identifier_param_with_hint(param: str):
    with pytest.raises(FastAPISetupError) as caught:
        by_id(Product, param=param)
    assert "param" in str(caught.value)
    assert caught.value.beanie_hint
    assert "product_id" in caught.value.beanie_hint


@pytest.mark.parametrize("model", [object, int, "Product"])
def test_by_id_rejects_non_document_model_with_hint(model: Any):
    with pytest.raises(FastAPISetupError) as caught:
        by_id(model)
    assert "Document" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("param", [123, None, ["id"]])
def test_by_id_rejects_non_string_param_with_hint(param: Any):
    with pytest.raises(FastAPISetupError, match="param") as caught:
        by_id(Product, param=param)
    assert caught.value.beanie_hint
    assert "product_id" in caught.value.beanie_hint


def test_by_id_accepts_valid_document_and_param():
    dependency = by_id(Product, param="product_id")
    assert callable(dependency)


# -- beanie_lifespan setup validation -----------------------------------------


def test_beanie_lifespan_requires_connection_string_for_database_name():
    with pytest.raises(FastAPISetupError, match="connection_string") as caught:
        beanie_lifespan(database="shop", document_models=[Product])
    assert caught.value.beanie_hint


def test_beanie_lifespan_requires_database_when_given_connection_string():
    with pytest.raises(FastAPISetupError, match="database") as caught:
        beanie_lifespan(
            connection_string="placeholder-dsn",
            document_models=[Product],
        )
    assert caught.value.beanie_hint


def test_beanie_lifespan_requires_database_or_connection_string():
    with pytest.raises(FastAPISetupError, match="needs a database") as caught:
        beanie_lifespan(document_models=[Product])
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "models", ["app.models.Product", b"app.models.Product"]
)
def test_beanie_lifespan_rejects_single_text_document_models(models: Any):
    with pytest.raises(FastAPISetupError, match="document_models") as caught:
        beanie_lifespan(
            connection_string="placeholder-dsn",
            database="shop",
            document_models=models,
        )
    assert caught.value.beanie_hint


@pytest.mark.parametrize("models", [Product, 123, None])
def test_beanie_lifespan_rejects_non_iterable_document_models(models: Any):
    with pytest.raises(FastAPISetupError, match="document_models") as caught:
        beanie_lifespan(
            connection_string="placeholder-dsn",
            database="shop",
            document_models=models,
        )
    assert caught.value.beanie_hint
    assert "list" in caught.value.beanie_hint.lower()


@pytest.mark.parametrize("database", ["", "   "])
def test_beanie_lifespan_rejects_empty_database_name(database: str):
    with pytest.raises(FastAPISetupError, match="database") as caught:
        beanie_lifespan(
            connection_string="placeholder-dsn",
            database=database,
            document_models=[Product],
        )
    assert caught.value.beanie_hint


@pytest.mark.parametrize("database", [123, object()])
def test_beanie_lifespan_rejects_non_database_object(database: Any):
    with pytest.raises(FastAPISetupError, match="database") as caught:
        beanie_lifespan(
            database=database,
            document_models=[Product],
        )
    assert caught.value.beanie_hint


@pytest.mark.parametrize("connection_string", ["", "   ", 123])
def test_beanie_lifespan_rejects_invalid_connection_string(
    connection_string: Any,
):
    with pytest.raises(FastAPISetupError, match="connection_string") as caught:
        beanie_lifespan(
            connection_string=connection_string,
            database="shop",
            document_models=[Product],
        )
    assert caught.value.beanie_hint


def test_beanie_lifespan_rejects_unknown_init_beanie_option():
    with pytest.raises(FastAPISetupError, match="skip_indexs") as caught:
        beanie_lifespan(
            connection_string="placeholder-dsn",
            database="shop",
            document_models=[Product],
            skip_indexs=True,
        )
    assert caught.value.beanie_hint


def test_beanie_lifespan_accepts_valid_init_beanie_option_and_returns_self():
    lifespan = beanie_lifespan(
        connection_string="placeholder-dsn",
        database="shop",
        document_models=[Product],
        skip_indexes=True,
    )
    assert isinstance(lifespan, BeanieLifespan)
    assert lifespan(FastAPI()) is lifespan


# -- pagination setup validation ----------------------------------------------


@pytest.mark.parametrize("max_limit", [0, -1])
def test_pagination_rejects_non_positive_max_limit(max_limit: int):
    with pytest.raises(FastAPISetupError, match="max_limit") as caught:
        pagination(max_limit=max_limit)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "default_limit, max_limit",
    [(50, 10), (0, 10), (-1, 10)],
)
def test_pagination_rejects_default_limit_outside_range(
    default_limit: int, max_limit: int
):
    with pytest.raises(FastAPISetupError, match="default_limit") as caught:
        pagination(default_limit=default_limit, max_limit=max_limit)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("max_limit", [True, False, "10", 1.5])
def test_pagination_rejects_bool_or_non_int_max_limit(max_limit: Any):
    with pytest.raises(
        FastAPISetupError, match=r"max_limit.*integer"
    ) as caught:
        pagination(max_limit=max_limit)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("default_limit", [True, False, "10", 1.5])
def test_pagination_rejects_bool_or_non_int_default_limit(default_limit: Any):
    with pytest.raises(
        FastAPISetupError, match=r"default_limit.*integer"
    ) as caught:
        pagination(default_limit=default_limit)
    assert caught.value.beanie_hint


def test_pagination_model_dumps_exact_paginate_kwargs():
    assert Pagination(limit=3).model_dump() == {
        "limit": 3,
        "skip": None,
        "cursor": None,
        "after": None,
    }


# -- id_type_of ---------------------------------------------------------------


def test_id_type_of_strips_none_from_default_objectid():
    assert id_type_of(Product) is PydanticObjectId


def test_id_type_of_returns_plain_annotation_as_is():
    assert id_type_of(NumericRecord) is int


ID_ANNOTATION_HINT = (
    "Annotate id with one plain type, for example id: PydanticObjectId, "
    "with or without None."
)


def test_id_type_of_refuses_multi_type_union():
    annotation = FlexibleRecord.model_fields["id"].annotation
    with pytest.raises(ModelError) as caught:
        id_type_of(FlexibleRecord)
    assert str(caught.value) == f"Unknown annotation {annotation!r}"
    assert caught.value.beanie_code == "model"
    assert caught.value.beanie_hint == ID_ANNOTATION_HINT


def test_id_type_of_refuses_optional_multi_member_union():
    annotation = OptionalFlexibleRecord.model_fields["id"].annotation
    with pytest.raises(ModelError) as caught:
        id_type_of(OptionalFlexibleRecord)
    assert str(caught.value) == f"Unknown annotation {annotation!r}"
    assert caught.value.beanie_code == "model"
    assert caught.value.beanie_hint == ID_ANNOTATION_HINT
