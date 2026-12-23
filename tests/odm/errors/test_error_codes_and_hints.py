"""Unit tests for code_of(), beanie_code uniqueness, with_hint() formatting,
helper hints, and CollectionNotInitializedError / ViewNotInitializedError text."""

import pytest

from beanie import Document, View
from beanie._odm.database_context import resolve_database
from beanie._odm.utils.core_loader import (
    CORE_REQUIRES,
    _pip_spec,
    check_core_version,
)
from beanie._odm.utils.error_text import with_hint
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    ContainerError,
    CursorError,
    InitError,
    MissingDependencyError,
    ModelError,
    NotebookBusyError,
    NotebookError,
    NotSupportedError,
    OAuthError,
    QueryError,
    ViewNotInitializedError,
)
from beanie.exceptions._error_code import MissingErrorCodeError, code_of
from beanie.fields import Link
from beanie.platform.access import describe_error
from tests.ci.optional_imports import raised
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit


# --- local domain models ----------------------------------------------------


class CatalogItem(Document):
    name: str
    category: str


class Vehicle(Document):
    class Settings:
        is_root = True


class Sedan(Vehicle):
    class Settings:
        class_value = "shared_vehicle"


class Coupe(Vehicle):
    class Settings:
        class_value = "shared_vehicle"


class StandaloneOrder(Document):
    class Settings:
        name = "shared_orders"


class DuplicateOrder(Document):
    class Settings:
        name = "shared_orders"


class TargetNode(Document):
    label: str = ""


class NestedLinksDocument(Document):
    links: dict[str, list[Link[TargetNode]]] = {}


class UnknownOptionDocument(Document):
    class Settings:
        no_such_setting = 1


class UnboundDocument(Document):
    title: str = ""


class UnboundSummaryView(View):
    title: str = ""

    class Settings:
        source = UnboundDocument
        pipeline = [{"$project": {"title": 1}}]


# --- code_of() and single beanie_code field ---------------------------------


@pytest.mark.parametrize(
    "error, expected_code",
    [
        (NotebookError("text", "busy"), "busy"),
        (NotebookError("text"), "error"),
        (ContainerError("text", "exists"), "exists"),
        (OAuthError("cancelled"), "cancelled"),
        (BeanieError("text", code="a_code"), "a_code"),
    ],
)
def test_code_of_reads_beanie_code(error, expected_code):
    assert code_of(error) == expected_code


def test_code_of_raises_missing_error_code_for_error_without_code():
    class NoCodeError(BeanieError):
        pass

    with pytest.raises(MissingErrorCodeError) as caught:
        code_of(NoCodeError("text"))
    error = caught.value
    assert isinstance(error, BeanieError)
    assert "NoCodeError" in str(error)
    assert "has no beanie_code" in str(error)
    assert error.beanie_code == "error_without_code"
    assert error.beanie_hint is not None
    assert "Every error of Beanie has a beanie_code" in error.beanie_hint
    assert "NoCodeError" in error.beanie_hint


def test_code_of_refuses_bare_beanie_error_without_code():
    with pytest.raises(MissingErrorCodeError):
        code_of(BeanieError("text"))


ONE_CODE_CASES = [
    ("notebook", lambda: NotebookError("text", "busy"), "busy"),
    ("notebook default", lambda: NotebookError("text"), "error"),
    ("busy", lambda: NotebookBusyError("text", "busy"), "busy"),
    ("container", lambda: ContainerError("text", "exists"), "exists"),
    ("container default", lambda: ContainerError("text"), "error"),
    ("oauth", lambda: OAuthError("cancelled", "why"), "cancelled"),
    ("oauth no reason", lambda: OAuthError("access_denied"), "access_denied"),
]


@pytest.mark.parametrize(
    "make, expected_code",
    [case[1:] for case in ONE_CODE_CASES],
    ids=[case[0] for case in ONE_CODE_CASES],
)
def test_case_is_stored_in_beanie_code_with_no_duplicate_code_field(
    make, expected_code
):
    error = make()
    assert isinstance(error, BeanieError)
    assert error.beanie_code == expected_code
    assert not hasattr(error, "code")
    assert "code" not in vars(error)


def test_container_error_hint_is_a_field_and_shown_once_by_panel_message():
    error = ContainerError("no such image", "image", hint="build it first")
    assert error.beanie_hint == "build it first"
    assert str(error) == "no such image"
    assert error.message == "no such image"

    shown = describe_error(error)
    assert shown == "no such image. build it first"
    assert shown.count("build it first") == 1

    plain = ContainerError("no such image", "image")
    assert describe_error(plain) == "no such image"


def test_errors_docs_document_single_beanie_code_field():
    text = " ".join(
        (REPOSITORY / "docs" / "odm" / "errors.md")
        .read_text(encoding="utf-8")
        .split()
    )
    assert (
        "`OAuthError`, `NotebookError` and `ContainerError` name their case "
        "in `beanie_code`"
    ) in text
    assert "they have no second field `code`" in text


# --- with_hint() formatting -------------------------------------------------


@pytest.mark.parametrize(
    "text, hint, expected",
    [
        ("bad input", "pass a string", "bad input. pass a string"),
        ("bad input.", "pass a string", "bad input. pass a string"),
        ("bad input!", "pass a string", "bad input! pass a string"),
        ("bad input?", "pass a string", "bad input? pass a string"),
        ("bad input:", "pass a string", "bad input: pass a string"),
        ("bad input", None, "bad input"),
    ],
)
def test_with_hint_formats_message_and_hint_without_doubling_punctuation(
    text, hint, expected
):
    error = BeanieError(text, hint=hint)
    assert with_hint(error) == expected


# --- helper hints -----------------------------------------------------------


async def test_invalid_paginate_cursor_carries_hint():
    async with init(CatalogItem):
        with pytest.raises(CursorError) as caught:
            await (
                CatalogItem.find()
                .sort("name")
                .paginate(limit=2, cursor="junk!!")
            )
    assert "this is not a cursor of paginate()" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Pass the cursor that the previous page gave, unchanged."
    )


async def test_pivot_with_clashing_columns_carries_hint():
    async with init(CatalogItem):
        await CatalogItem(name="Ham", category="meat").insert()
        await CatalogItem(name="category", category="dairy").insert()
        with pytest.raises(QueryError) as caught:
            await (
                CatalogItem.find()
                .frame()
                .pivot(index="category", on="name")
                .to_list()
            )
    assert "pivot: the values of `on` must give different" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Rename the index column or filter the clashing value out of `on`."
    )


def test_wrong_core_version_carries_upgrade_hint():
    with pytest.raises(MissingDependencyError) as caught:
        check_core_version("0.1.0", (0, 9, 0))
    assert "is installed but this Beanie needs" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Run: pip install -U 'beanie-core>=0.9.0,<0.10'."
    )


def test_core_without_version_carries_update_hint():
    found = raised(
        set(),
        """
        import sys, types
        from beanie._odm.utils.core_loader import load_core
        sys.modules["beanie_core"] = types.ModuleType("beanie_core")
        load_core()
        """,
    )
    assert found is not None
    assert found["kind"] == "MissingDependencyError"
    assert "reports no version" in found["text"]
    spec = _pip_spec(CORE_REQUIRES)
    assert found["hint"] == f"Update it: pip install -U 'beanie-core{spec}'."


async def test_duplicate_family_class_value_carries_hint():
    with pytest.raises(NotSupportedError) as caught:
        async with init(Vehicle, Sedan, Coupe):
            pass
    assert "have the same class id 'shared_vehicle'" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Give one of the two classes another Settings.class_value."
    )


async def test_two_independent_models_on_one_collection_carry_hint():
    with pytest.raises(InitError) as caught:
        async with init(StandaloneOrder, DuplicateOrder):
            pass
    assert "are independent classes" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Add an empty root class with Settings.is_root = True and let "
        "each of the classes inherit it."
    )


async def test_unsupported_link_shape_carries_hint():
    with pytest.raises(ModelError) as caught:
        async with init(TargetNode, NestedLinksDocument):
            pass
    assert "supported in these shapes only" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Use a supported shape, or keep the ids in a plain field."
    )


async def test_unknown_settings_attribute_carries_hint():
    with pytest.raises(ModelError) as caught:
        async with init(UnknownOptionDocument):
            pass
    assert "has attributes Beanie does not know" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Rename or remove the attribute, or call "
        "init_beanie(..., strict_settings=False)."
    )


# --- CollectionNotInitializedError & ViewNotInitializedError text -----------


def _assert_not_initialized(
    error: CollectionNotInitializedError, model_name: str
) -> None:
    assert model_name in str(error)
    assert "init_beanie" in str(error.beanie_hint)
    assert error.beanie_code == "collection_not_initialized"


def test_uninitialized_document_collection_names_class_and_init_beanie():
    with pytest.raises(CollectionNotInitializedError) as caught:
        UnboundDocument.get_pymongo_collection()
    _assert_not_initialized(caught.value, "UnboundDocument")


def test_uninitialized_document_resolve_database_names_class_and_init_beanie():
    with pytest.raises(CollectionNotInitializedError) as caught:
        resolve_database(UnboundDocument)
    _assert_not_initialized(caught.value, "UnboundDocument")


def test_uninitialized_document_link_from_id_names_class_and_init_beanie():
    with pytest.raises(CollectionNotInitializedError) as caught:
        UnboundDocument.link_from_id(1)
    _assert_not_initialized(caught.value, "UnboundDocument")


def test_uninitialized_document_is_same_database_names_class_and_init_beanie():
    with pytest.raises(CollectionNotInitializedError) as caught:
        UnboundDocument().is_same_database(UnboundDocument())
    _assert_not_initialized(caught.value, "UnboundDocument")


def test_uninitialized_view_names_class_and_init_beanie():
    with pytest.raises(ViewNotInitializedError) as caught:
        UnboundSummaryView.get_pymongo_collection()
    error = caught.value
    assert "UnboundSummaryView" in str(error)
    assert "init_beanie" in str(error.beanie_hint)
    assert error.beanie_code == "view_not_initialized"
