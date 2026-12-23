"""docs/odm/defining-a-document.md "Settings": `init_beanie` reads the inner
`Settings` class of each model (including inherited `Settings`, descriptors,
and dunder/private attribute filtering), populates `beanie_model.settings`,
and `read_setting` preserves falsy values under renamed setting keys."""

import warnings
from datetime import timedelta
from typing import Any

import pytest

from beanie import Document, init_beanie
from beanie._odm.settings.renamed import read_setting
from beanie.exceptions import ModelError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def database():
    async with scratch_database("settings_attributes") as database:
        yield database


@pytest.mark.parametrize("strict", [True, False])
async def test_document_settings_are_applied_on_init(database, strict):
    class CatalogItem(Document):
        title: str = ""

        class Settings:
            name = "catalog_items"
            use_cache = True
            _note = 1

    result = await init_beanie(
        database=database,
        document_models=[CatalogItem],
        strict_settings=strict,
    )
    try:
        settings = CatalogItem.beanie_model.settings
        assert settings.name == "catalog_items"
        assert settings.use_cache is True
        assert CatalogItem.beanie_model.collection_name == "catalog_items"
    finally:
        await result.close()


@pytest.mark.parametrize("strict", [True, False])
async def test_document_without_settings_uses_defaults(database, strict):
    class PlainArticle(Document):
        title: str = ""

    result = await init_beanie(
        database=database,
        document_models=[PlainArticle],
        strict_settings=strict,
    )
    try:
        settings = PlainArticle.beanie_model.settings
        assert settings.name == "PlainArticle"
        assert settings.use_cache is False
        assert settings.keep_nulls is True
    finally:
        await result.close()


async def test_document_with_empty_settings_uses_defaults(database):
    class EmptySettingsArticle(Document):
        title: str = ""

        class Settings:
            pass

    result = await init_beanie(
        database=database, document_models=[EmptySettingsArticle]
    )
    try:
        settings = EmptySettingsArticle.beanie_model.settings
        assert settings.name == "EmptySettingsArticle"
        assert settings.use_cache is False
    finally:
        await result.close()


@pytest.mark.parametrize("strict", [True, False])
async def test_subclass_without_own_settings_inherits_parent_settings(
    database, strict
):
    class BaseEntry(Document):
        title: str = ""

        class Settings:
            name = "entries"
            is_root = True
            use_cache = True

    class ChildEntry(BaseEntry):
        pass

    result = await init_beanie(
        database=database,
        document_models=[BaseEntry, ChildEntry],
        strict_settings=strict,
    )
    try:
        settings = ChildEntry.beanie_model.settings
        assert settings.name == "entries"
        assert settings.use_cache is True
    finally:
        await result.close()


@pytest.mark.parametrize("strict", [True, False])
async def test_inherited_settings_class_merges_and_overrides_parent(
    database, strict
):
    class BaseProduct(Document):
        title: str = ""

        class Settings:
            name = "base_products"
            use_cache = True
            _note = 1

    class DetailedProduct(BaseProduct):
        class Settings(BaseProduct.Settings):
            name = "detailed_products"

    result = await init_beanie(
        database=database,
        document_models=[DetailedProduct],
        strict_settings=strict,
    )
    try:
        settings = DetailedProduct.beanie_model.settings
        assert settings.name == "detailed_products"
        assert settings.use_cache is True
    finally:
        await result.close()


async def test_dunder_and_mangled_and_single_underscore_names_are_ignored(
    database,
):
    class DecoratedItem(Document):
        title: str = ""

        class Settings:
            name = "decorated_items"
            _private = 5
            __secret = 2

            def __init__(self) -> None:
                pass

            def __repr__(self) -> str:
                return "DecoratedItem.Settings"

    result = await init_beanie(
        database=database,
        document_models=[DecoratedItem],
        strict_settings=True,
    )
    try:
        assert DecoratedItem.beanie_model.settings.name == "decorated_items"
    finally:
        await result.close()


async def test_unknown_public_attributes_fail_strict_and_pass_non_strict(
    database,
):
    class CustomAttributesItem(Document):
        title: str = ""

        class Settings:
            name = "custom_items"
            custom_flag = 1

            @property
            def lazy_prop(self) -> str:
                raise AssertionError("property must not be evaluated")

    with pytest.raises(ModelError, match="custom_flag") as caught:
        await init_beanie(
            database=database,
            document_models=[CustomAttributesItem],
            strict_settings=True,
        )
    assert "strict_settings=False" in caught.value.beanie_hint

    result = await init_beanie(
        database=database,
        document_models=[CustomAttributesItem],
        strict_settings=False,
    )
    try:
        assert (
            CustomAttributesItem.beanie_model.settings.name == "custom_items"
        )
    finally:
        await result.close()


async def test_failing_descriptor_on_settings_propagates_exact_error(database):
    exact_error = RuntimeError("descriptor failed")

    class BrokenDescriptor:
        def __get__(self, instance: Any, owner: Any) -> Any:
            raise exact_error

    class BrokenSettingsItem(Document):
        title: str = ""

        class Settings:
            name = BrokenDescriptor()

    with pytest.raises(RuntimeError) as caught:
        await init_beanie(
            database=database, document_models=[BrokenSettingsItem]
        )
    assert caught.value is exact_error


async def test_non_dunder_descriptor_value_is_used_by_init(database):
    class CollectionNameDescriptor:
        def __get__(self, instance: Any, owner: Any) -> str:
            return f"from_{owner.__name__.lower()}"

    class DescriptorItem(Document):
        title: str = ""

        class Settings:
            name = CollectionNameDescriptor()

    result = await init_beanie(
        database=database, document_models=[DescriptorItem]
    )
    try:
        assert DescriptorItem.beanie_model.settings.name == "from_settings"
    finally:
        await result.close()


async def test_documented_settings_options_are_honored_at_init(database):
    class ConfiguredOrder(Document):
        title: str = ""
        note: str | None = None

        class Settings:
            name = "configured_orders"
            keep_nulls = False
            projection = {"title": 1}
            use_cache = True
            cache_capacity = 16
            cache_expiration_time = timedelta(seconds=30)
            use_state_management = True
            validate_on_save = True
            use_revision = True
            max_nesting_depth = 5
            max_nesting_depths_per_field = {"customer": 2}
            max_linked_ids = 1000
            bson_encoders = {bytes: lambda raw: raw.hex()}

    result = await init_beanie(
        database=database, document_models=[ConfiguredOrder]
    )
    try:
        settings = ConfiguredOrder.beanie_model.settings
        assert settings.name == "configured_orders"
        assert settings.keep_nulls is False
        assert dict(settings.projection) == {"title": 1}
        assert settings.use_cache is True
        assert settings.cache_capacity == 16
        assert settings.cache_expiration_time == timedelta(seconds=30)
        assert settings.use_state_management is True
        assert settings.validate_on_save is True
        assert settings.use_revision is True
        assert settings.max_nesting_depth == 5
        assert dict(settings.max_nesting_depths_per_field) == {"customer": 2}
        assert settings.max_linked_ids == 1000
        assert bytes in settings.bson_encoders
    finally:
        await result.close()


def _reader(values: dict[str, Any]):
    return lambda name: values.get(name)


def test_read_setting_keeps_empty_string_under_new_name():
    class EmptyNewOwner:
        pass

    values = {"class_key": "", "class_id": "old"}
    assert read_setting(EmptyNewOwner, "class_key", _reader(values)) == ""


def test_read_setting_prefers_new_name_without_warning():
    class PreferredNewOwner:
        pass

    values = {"class_key": "new", "class_id": "old"}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert (
            read_setting(PreferredNewOwner, "class_key", _reader(values))
            == "new"
        )


def test_read_setting_reads_old_name_alone_and_warns():
    class OldNameOwner:
        pass

    values = {"class_id": "old"}
    with pytest.warns(DeprecationWarning, match="class_id"):
        assert (
            read_setting(OldNameOwner, "class_key", _reader(values)) == "old"
        )


def test_read_setting_keeps_empty_string_under_old_name_and_warns():
    class EmptyOldOwner:
        pass

    values = {"class_id": ""}
    with pytest.warns(DeprecationWarning, match="class_id"):
        assert read_setting(EmptyOldOwner, "class_key", _reader(values)) == ""


def test_read_setting_returns_none_when_unset():
    class UnsetOwner:
        pass

    assert read_setting(UnsetOwner, "class_key", _reader({})) is None
