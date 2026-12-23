"""docs/odm/init.md "Checks of your models": `init_beanie` checks `id`
annotations, `json_schema_extra={"hidden": True}`, `Link`/`BackLink` field
shapes, unresolved string links, duplicate class names in one call, and keeps
internal collection/database setters private on `Document`."""

from typing import Annotated, Any
from uuid import UUID, uuid4

import pytest
from pydantic import Field

from beanie import Document, init_beanie
from beanie.exceptions import BeanieError, InitError, ModelError
from beanie.fields import BackLink, Link
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Author(Document):
    full_name: str = ""


class Publisher(Document):
    title: str = ""


class ArticleWithDictLinks(Document):
    contributors: dict[str, Link[Author]]


class ArticleWithUnionLinks(Document):
    owner: Link[Author] | Link[Publisher]


class ArticleWithTupleLinks(Document):
    contributors: tuple[Link[Author], ...]


class ArticleWithNestedListLinks(Document):
    groups: list[list[Link[Author]]]


class ArticleWithSetLinks(Document):
    contributors: set[Link[Author]]


class ArticleWithUnionListLinks(Document):
    owners: list[Link[Author]] | list[Link[Publisher]]


class ArticleWithUnionBackLinks(Document):
    references: list[BackLink[Author]] | str


class ArticleWithSingleLink(Document):
    author: Link[Author]


class ArticleWithListLinks(Document):
    authors: list[Link[Author]]


class ArticleWithOptionalLink(Document):
    author: Link[Author] | None = None


class ArticleWithOptionalListLinks(Document):
    authors: list[Link[Author]] | None = None


class ArticleWithPlainFields(Document):
    edition: int = 0
    tags: list[str] = Field(default_factory=list)
    metrics: dict[str, int] | None = None


class UnlistedAuthor(Document):
    full_name: str = ""


class BookWithMissingLink(Document):
    author: Link["UnlistedAuthor"]


UNSUPPORTED_LINK_MODELS = [
    pytest.param(ArticleWithDictLinks, "contributors", id="dict-of-link"),
    pytest.param(ArticleWithUnionLinks, "owner", id="union-of-links"),
    pytest.param(ArticleWithTupleLinks, "contributors", id="tuple-of-link"),
    pytest.param(ArticleWithNestedListLinks, "groups", id="nested-list-link"),
    pytest.param(ArticleWithSetLinks, "contributors", id="set-of-link"),
    pytest.param(
        ArticleWithUnionListLinks, "owners", id="union-of-list-links"
    ),
    pytest.param(
        ArticleWithUnionBackLinks, "references", id="union-of-backlink-and-str"
    ),
]

SUPPORTED_LINK_MODELS = [
    pytest.param(ArticleWithSingleLink, id="single-link"),
    pytest.param(ArticleWithListLinks, id="list-of-link"),
    pytest.param(ArticleWithOptionalLink, id="optional-link"),
    pytest.param(ArticleWithOptionalListLinks, id="optional-list-of-link"),
    pytest.param(ArticleWithPlainFields, id="plain-fields"),
]


@pytest.fixture
async def database():
    async with scratch_database("model_checks") as database:
        yield database


# id annotation checks


async def test_an_id_with_two_types_is_refused(database):
    class TwoIds(Document):
        id: int | str

    with pytest.raises(ModelError) as caught:
        await init_beanie(database=database, document_models=[TwoIds])

    text = str(caught.value)
    assert "TwoIds" in text
    assert "id" in text
    assert "int" in text
    assert "str" in text
    assert isinstance(caught.value, BeanieError)
    assert caught.value.beanie_hint


async def test_an_optional_id_with_two_types_is_refused(database):
    class TwoOptionalIds(Document):
        id: int | str | None = None

    with pytest.raises(ModelError, match="TwoOptionalIds") as caught:
        await init_beanie(database=database, document_models=[TwoOptionalIds])

    assert caught.value.beanie_hint


async def test_an_int_id_is_fine(database):
    class IntIdRecord(Document):
        id: int

    await init_beanie(database=database, document_models=[IntIdRecord])
    saved = await IntIdRecord(id=7).insert()
    found = await IntIdRecord.get(7)
    assert found is not None
    assert found.id == saved.id == 7


async def test_a_uuid_id_is_fine(database):
    class UuidIdRecord(Document):
        id: UUID = Field(default_factory=uuid4)

    await init_beanie(database=database, document_models=[UuidIdRecord])
    saved = await UuidIdRecord().insert()
    found = await UuidIdRecord.get(saved.id)
    assert found is not None
    assert found.id == saved.id


async def test_an_annotated_id_is_fine(database):
    class AnnotatedIdRecord(Document):
        id: Annotated[int, Field(ge=0)]

    await init_beanie(database=database, document_models=[AnnotatedIdRecord])
    saved = await AnnotatedIdRecord(id=3).insert()
    assert saved.id == 3


async def test_an_optional_id_with_one_type_is_fine(database):
    class OptionalIdRecord(Document):
        id: int | None = None

    await init_beanie(database=database, document_models=[OptionalIdRecord])
    saved = await OptionalIdRecord(id=11).insert()
    assert saved.id == 11


async def test_a_dict_with_any_values_id_is_fine(database):
    class DictAnyIdRecord(Document):
        id: dict[str, Any]

    await init_beanie(database=database, document_models=[DictAnyIdRecord])
    assert DictAnyIdRecord.beanie_model.collection_name == "DictAnyIdRecord"


async def test_a_bare_any_id_is_refused(database):
    class UntypedIdRecord(Document):
        id: Any

    with pytest.raises(ModelError) as caught:
        await init_beanie(database=database, document_models=[UntypedIdRecord])

    text = str(caught.value)
    assert "UntypedIdRecord" in text
    assert "id" in text
    assert "Any" in text
    assert isinstance(caught.value, BeanieError)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "concrete" in hint
    for type_name in ("PydanticObjectId", "UUID", "int", "str"):
        assert type_name in hint


async def test_an_optional_any_id_is_refused(database):
    class OptionalAnyIdRecord(Document):
        id: Any | None = None

    with pytest.raises(ModelError) as caught:
        await init_beanie(
            database=database, document_models=[OptionalAnyIdRecord]
        )

    text = str(caught.value)
    assert "OptionalAnyIdRecord" in text
    assert "id" in text
    assert "Any" in text
    assert isinstance(caught.value, BeanieError)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "concrete" in hint
    for type_name in ("PydanticObjectId", "UUID", "int", "str"):
        assert type_name in hint


async def test_an_annotated_optional_any_id_is_refused(database):
    class AnnotatedOptionalAnyIdRecord(Document):
        id: Annotated[Any, Field(description="opaque")] | None = None

    with pytest.raises(ModelError) as caught:
        await init_beanie(
            database=database, document_models=[AnnotatedOptionalAnyIdRecord]
        )

    text = str(caught.value)
    assert "AnnotatedOptionalAnyIdRecord" in text
    assert "id" in text
    assert "Any" in text
    assert isinstance(caught.value, BeanieError)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "concrete" in hint
    for type_name in ("PydanticObjectId", "UUID", "int", "str"):
        assert type_name in hint


async def test_an_annotated_any_id_is_refused(database):
    class AnnotatedAnyIdRecord(Document):
        id: Annotated[Any, Field(description="opaque")]

    with pytest.raises(ModelError) as caught:
        await init_beanie(
            database=database, document_models=[AnnotatedAnyIdRecord]
        )

    text = str(caught.value)
    assert "AnnotatedAnyIdRecord" in text
    assert "id" in text
    assert "Any" in text
    assert isinstance(caught.value, BeanieError)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "concrete" in hint
    for type_name in ("PydanticObjectId", "UUID", "int", "str"):
        assert type_name in hint


# hidden marker additional checks (main refusal/schema tests live in test_init_hidden_marker.py)


async def test_ignore_hidden_marker_allows_insert_and_read(database):
    class HiddenRecord(Document):
        label: str = ""
        secret: str = Field("", json_schema_extra={"hidden": True})

    await init_beanie(
        database=database,
        document_models=[HiddenRecord],
        ignore_hidden_marker=True,
    )
    assert "secret" in HiddenRecord.model_json_schema()["properties"]
    saved = await HiddenRecord(secret="classified").insert()
    found = await HiddenRecord.get(saved.id)
    assert found is not None
    assert found.secret == "classified"


async def test_a_false_hidden_marker_and_other_extras_are_fine(database):
    class PlainExtrasRecord(Document):
        label: str = Field("", json_schema_extra={"hidden": False})
        summary: str = Field("", json_schema_extra={"note": "visible"})

    await init_beanie(database=database, document_models=[PlainExtrasRecord])
    saved = await PlainExtrasRecord(label="one", summary="two").insert()
    assert saved.label == "one"
    assert saved.summary == "two"


# Link and BackLink shape checks


@pytest.mark.parametrize("model,field_name", UNSUPPORTED_LINK_MODELS)
async def test_an_unsupported_link_shape_is_refused(
    database, model, field_name
):
    with pytest.raises(ModelError) as caught:
        await init_beanie(
            database=database, document_models=[Author, Publisher, model]
        )

    text = str(caught.value)
    assert model.__name__ in text
    assert field_name in text
    assert "list[Link[" in text
    assert "Optional" in text
    assert caught.value.beanie_hint


@pytest.mark.parametrize("model", SUPPORTED_LINK_MODELS)
async def test_the_supported_shapes_and_plain_fields_are_fine(database, model):
    await init_beanie(database=database, document_models=[Author, model])
    assert model.beanie_model.collection_name == model.__name__


# Unresolved string links and duplicate class names


async def test_a_string_link_to_a_class_that_is_not_listed_is_refused(
    database,
):
    with pytest.raises(InitError) as caught:
        await init_beanie(
            database=database, document_models=[BookWithMissingLink]
        )

    text = str(caught.value)
    assert "BookWithMissingLink" in text
    assert "UnlistedAuthor" in text
    assert __name__ in text
    assert "document_models" in text
    assert caught.value.beanie_hint


def _first_twin():
    class TwinRecord(Document):
        score: int = 0

        class Settings:
            name = "twin_first"

    return TwinRecord


def _second_twin():
    class TwinRecord(Document):
        score: int = 0

        class Settings:
            name = "twin_second"

    return TwinRecord


async def test_two_classes_with_one_name_are_refused(database):
    first = _first_twin()
    second = _second_twin()

    with pytest.raises(InitError) as caught:
        await init_beanie(database=database, document_models=[first, second])

    text = str(caught.value)
    assert text.count("TwinRecord") >= 2
    assert __name__ in text
    assert "Settings.name" in text
    assert caught.value.beanie_hint
    assert "twin_first" not in await database.list_collection_names()


async def test_the_same_class_listed_twice_is_not_a_clash(database):
    first = _first_twin()
    await init_beanie(database=database, document_models=[first, first])
    assert first.beanie_model.collection_name == "twin_first"


# Private collection and database setters on Document


@pytest.mark.parametrize(
    "name", ["set_collection", "set_database", "set_collection_name"]
)
def test_collection_and_database_setters_are_private_on_document(name):
    assert not hasattr(Document, name)
    assert callable(getattr(Document, f"_{name}"))
