"""Stored key clashes, invalid stored key names, service attribute names used
as model fields (`Collection`, `Settings`), and `beanie_*` reserved prefix
refusal at `init_beanie`."""

from datetime import UTC, datetime

import pytest
from pydantic import (
    AliasChoices,
    AliasPath,
    ConfigDict,
    Field,
    ValidationError,
)

from beanie import Document, init_beanie
from beanie.exceptions import InitError, ModelError
from beanie.platform.introspection._spec import _class_id, collection_name
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def database():
    async with scratch_database("stored_keys") as database:
        yield database


async def refused(database, *models, **options) -> str:
    with pytest.raises(InitError) as info:
        await init_beanie(
            database=database, document_models=list(models), **options
        )
    assert info.value.beanie_hint
    return f"{info.value.message} {info.value.beanie_hint}"


# --- Stored key clashes ---


async def test_an_alias_equal_to_the_deleted_key_is_refused(database):
    class SoftArticle(Document):
        title_mark: str = Field("", alias="_deleted_at")

        class Settings:
            use_soft_delete = True

    text = await refused(database, SoftArticle)
    assert "SoftArticle" in text
    assert "title_mark" in text
    assert "_deleted_at" in text
    assert "deleted_key" in text


async def test_a_serialization_alias_equal_to_the_revision_key_is_refused(
    database,
):
    class VersionedNote(Document):
        marker: str = Field("", serialization_alias="_revision_id")

        class Settings:
            use_revision = True

    text = await refused(database, VersionedNote)
    assert "marker" in text
    assert "_revision_id" in text


async def test_an_alias_generator_that_makes_the_key_is_refused(database):
    def make_alias(name: str) -> str:
        return "_deleted_at" if name == "gone" else name

    class GeneratedAliasNote(Document):
        model_config = ConfigDict(
            alias_generator=make_alias, populate_by_name=True
        )
        gone: str = ""

        class Settings:
            use_soft_delete = True

    text = await refused(database, GeneratedAliasNote)
    assert "gone" in text
    assert "_deleted_at" in text


async def test_a_custom_key_name_that_a_field_uses_is_refused(database):
    class CustomKeyNote(Document):
        removed: str = ""

        class Settings:
            use_soft_delete = True
            deleted_key = "removed"

    text = await refused(database, CustomKeyNote)
    assert "removed" in text


async def test_a_field_named_as_the_legacy_key_is_refused_in_v2_mode(database):
    class LegacySoftNote(Document):
        deleted_at: str = ""

        class Settings:
            use_soft_delete = True

    text = await refused(database, LegacySoftNote, v2_compatibility=True)
    assert "deleted_at" in text


async def test_a_class_key_equal_to_an_alias_is_refused(database):
    class ClashingRoot(Document):
        label: str = Field("default", alias="kind")

        class Settings:
            is_root = True
            class_key = "kind"

    text = await refused(database, ClashingRoot)
    assert "label" in text
    assert "kind" in text
    assert "class_key" in text


async def test_a_validation_alias_equal_to_a_key_is_refused(database):
    class AliasedSoftNote(Document):
        other: str = Field("", validation_alias="deleted_at")

        class Settings:
            use_soft_delete = True

    text = await refused(database, AliasedSoftNote, v2_compatibility=True)
    assert "other" in text
    assert "deleted_at" in text
    assert "validation_alias" in text


async def test_a_validation_alias_choice_equal_to_a_key_is_refused(database):
    class ChoiceNote(Document):
        other: str = Field(
            "", validation_alias=AliasChoices("fine", "_revision_id")
        )

        class Settings:
            use_revision = True

    text = await refused(database, ChoiceNote)
    assert "other" in text
    assert "_revision_id" in text


async def test_a_validation_alias_path_starting_at_a_key_is_refused(database):
    class PathNote(Document):
        other: str = Field(
            "", validation_alias=AliasPath("_deleted_at", "sub")
        )

        class Settings:
            use_soft_delete = True

    text = await refused(database, PathNote)
    assert "other" in text
    assert "_deleted_at" in text


async def test_the_refusal_has_a_hint_and_a_code(database):
    class CodedNote(Document):
        marker: str = Field("", alias="_deleted_at")

        class Settings:
            use_soft_delete = True

    with pytest.raises(InitError) as info:
        await init_beanie(database=database, document_models=[CodedNote])

    assert info.value.beanie_code == "stored_key_clash"
    assert info.value.beanie_hint
    assert "deleted_key" in info.value.beanie_hint


async def test_a_second_init_in_v2_mode_keeps_the_field_beanie_added(database):
    class RepeatedSoftNote(Document):
        title: str = ""

        class Settings:
            use_soft_delete = True

    await init_beanie(database=database, document_models=[RepeatedSoftNote])
    await init_beanie(
        database=database,
        document_models=[RepeatedSoftNote],
        v2_compatibility=True,
    )
    await init_beanie(
        database=database,
        document_models=[RepeatedSoftNote],
        v2_compatibility=True,
    )
    assert RepeatedSoftNote.beanie_model.settings.deleted_key == "deleted_at"


async def test_a_user_deleted_at_field_with_another_default_is_refused(
    database,
):
    class OwnDefaultNote(Document):
        deleted_at: datetime | None = datetime(2020, 1, 1, tzinfo=UTC)

        class Settings:
            use_soft_delete = True

    text = await refused(database, OwnDefaultNote, v2_compatibility=True)
    assert "deleted_at" in text


async def test_a_user_deleted_at_field_with_another_type_is_refused(database):
    class OwnTypeNote(Document):
        deleted_at: int | None = None

        class Settings:
            use_soft_delete = True

    text = await refused(database, OwnTypeNote, v2_compatibility=True)
    assert "deleted_at" in text


# --- Invalid stored key names ---


def make_key_model(setting: str, value: object) -> type[Document]:
    if setting == "class_key":

        class ModelWithClassKey(Document):
            quantity: int = 0

            class Settings:
                use_revision = True
                use_soft_delete = True
                class_key = value

        return ModelWithClassKey

    if setting == "revision_key":

        class ModelWithRevisionKey(Document):
            quantity: int = 0

            class Settings:
                use_revision = True
                use_soft_delete = True
                revision_key = value

        return ModelWithRevisionKey

    class ModelWithDeletedKey(Document):
        quantity: int = 0

        class Settings:
            use_revision = True
            use_soft_delete = True
            deleted_key = value

    return ModelWithDeletedKey


@pytest.mark.parametrize(
    "setting", ["class_key", "revision_key", "deleted_key"]
)
@pytest.mark.parametrize("value", ["a.b", "", "$x", ".x", "x."])
async def test_a_bad_stored_key_name_is_refused_at_init(
    database, setting, value
):
    model = make_key_model(setting, value)
    with pytest.raises(ValidationError) as caught:
        await init_beanie(database=database, document_models=[model])
    assert setting in str(caught.value)


@pytest.mark.parametrize(
    "setting", ["class_key", "revision_key", "deleted_key"]
)
async def test_a_stored_key_name_that_is_not_text_is_refused(
    database, setting
):
    model = make_key_model(setting, 5)
    with pytest.raises(ValidationError) as caught:
        await init_beanie(database=database, document_models=[model])
    assert setting in str(caught.value)


@pytest.mark.parametrize(
    "setting", ["class_key", "revision_key", "deleted_key"]
)
@pytest.mark.parametrize("value", ["_kind", "kind", "a_b-c", "k$"])
async def test_an_ordinary_stored_key_name_is_accepted(
    database, setting, value
):
    model = make_key_model(setting, value)
    await init_beanie(database=database, document_models=[model])
    assert getattr(model.beanie_model.settings, setting) == value


# --- Service attribute names used as fields ---


async def test_a_field_named_collection_passes_every_init(database):
    class Shelf(Document):
        Collection: str = "books"

    for _ in range(3):
        await init_beanie(database=database, document_models=[Shelf])

    saved = await Shelf().insert()
    assert (await Shelf.get(saved.id)).Collection == "books"


async def test_a_field_named_settings_passes_every_init(database):
    class Preference(Document):
        Settings: str = "compact"

    for _ in range(3):
        await init_beanie(database=database, document_models=[Preference])

    saved = await Preference().insert()
    assert (await Preference.get(saved.id)).Settings == "compact"


async def test_an_inner_class_collection_names_the_class(database):
    class LegacyModel(Document):
        class Collection:
            name = "legacy"

    with pytest.raises(ModelError, match="LegacyModel") as caught:
        await init_beanie(database=database, document_models=[LegacyModel])
    assert "Collection" in str(caught.value)
    assert "Settings" in caught.value.beanie_hint


class ShownPreference(Document):
    Settings: str = "compact"


async def test_introspection_ignores_a_field_named_settings(database):
    await init_beanie(database=database, document_models=[ShownPreference])

    name = collection_name(ShownPreference)
    assert type(name) is str
    assert name == "ShownPreference"


async def test_introspection_reads_no_class_value_from_a_field_named_settings(
    database,
):
    for _ in range(2):
        await init_beanie(database=database, document_models=[ShownPreference])

    value = _class_id(ShownPreference, ShownPreference)

    assert type(value) is str
    assert value == "ShownPreference"


# --- beanie_* reserved prefix refusal ---


async def test_a_field_starting_with_beanie_prefix_is_refused(database):
    class ReservedFieldModel(Document):
        beanie_custom: str = ""

    text = await refused(database, ReservedFieldModel)
    assert "ReservedFieldModel.beanie_custom" in text
    assert "'beanie_'" in text
    assert "reserved" in text


async def test_a_field_alias_starting_with_beanie_prefix_is_refused(database):
    class ReservedAliasModel(Document):
        tag: str = Field("", alias="beanie_tag")

    text = await refused(database, ReservedAliasModel)
    assert "ReservedAliasModel.tag" in text
    assert "'beanie_tag'" in text
    assert "'beanie_'" in text


async def test_a_serialization_alias_starting_with_beanie_prefix_is_refused(
    database,
):
    class ReservedOutputAliasModel(Document):
        tag: str = Field("", serialization_alias="beanie_out")

    text = await refused(database, ReservedOutputAliasModel)
    assert "ReservedOutputAliasModel.tag" in text
    assert "'beanie_out'" in text


async def test_a_validation_alias_starting_with_beanie_prefix_is_refused(
    database,
):
    class ReservedInputAliasModel(Document):
        tag: str = Field(
            "", validation_alias=AliasChoices("plain_tag", "beanie_in")
        )

    text = await refused(database, ReservedInputAliasModel)
    assert "ReservedInputAliasModel.tag" in text
    assert "'beanie_in'" in text


async def test_beanie_hidden_fields_pass_repeated_init(database):
    class TrackedNote(Document):
        title: str = ""

        class Settings:
            use_soft_delete = True
            use_revision = True

    await init_beanie(database=database, document_models=[TrackedNote])
    await init_beanie(database=database, document_models=[TrackedNote])
    assert "beanie_deleted_at" in TrackedNote.model_fields
    assert "beanie_revision_id" in TrackedNote.model_fields
