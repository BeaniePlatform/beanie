"""Typed `beanie_config = DocumentConfig(...)` / `ViewConfig(...)` on
`Document` and `View`, plus deprecation warning for legacy inner
`class Settings:`."""

from datetime import timedelta
from decimal import Decimal
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError
from pymongo import IndexModel

from beanie import Document, DocumentConfig, View, ViewConfig, init_beanie
from beanie.documents import (
    DocumentConfig as DocumentsDocumentConfig,
)
from beanie.documents import (
    ViewConfig as DocumentsViewConfig,
)
from beanie.exceptions import ModelError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def database():
    async with scratch_database("beanie_config") as database:
        yield database


def test_public_exports_and_model_properties():
    assert DocumentConfig is DocumentsDocumentConfig
    assert ViewConfig is DocumentsViewConfig
    assert DocumentConfig.__module__ == "beanie.documents"
    assert ViewConfig.__module__ == "beanie.documents"

    cfg: Any = DocumentConfig(name="items")
    with pytest.raises(ValidationError):
        cfg.name = "other"

    with pytest.raises(ValidationError):
        DocumentConfig.model_validate({"use_state_managment": True})

    vcfg: Any = ViewConfig(
        source="items", pipeline=[{"$match": {"active": True}}]
    )
    with pytest.raises(ValidationError):
        vcfg.name = "other"

    with pytest.raises(ValidationError):
        ViewConfig.model_validate(
            {"source": "items", "pipeline": [], "bogus": 1}
        )


async def test_document_with_beanie_config(database):
    class Product(Document):
        sku: str
        price: Decimal
        note: str | None = None

        beanie_config = DocumentConfig(
            name="cfg_products",
            use_state_management=True,
            state_management_save_previous=True,
            validate_on_save=True,
            use_revision=True,
            use_soft_delete=True,
            keep_nulls=False,
            use_cache=True,
            cache_capacity=16,
            cache_expiration_time=timedelta(seconds=30),
            bson_encoders={Decimal: str},
            max_nesting_depth=5,
            max_nesting_depths_per_field={"related": 2},
            indexes=[IndexModel([("sku", 1)], unique=True, name="sku_unique")],
            manage_schema=False,
        )

    assert "beanie_config" not in Product.model_fields

    async with await init_beanie(database=database, document_models=[Product]):
        settings = Product.beanie_model.settings
        assert settings.name == "cfg_products"
        assert settings.use_state_management is True
        assert settings.state_management_save_previous is True
        assert settings.validate_on_save is True
        assert settings.use_revision is True
        assert settings.use_soft_delete is True
        assert settings.keep_nulls is False
        assert settings.use_cache is True
        assert settings.cache_capacity == 16
        assert settings.cache_expiration_time == timedelta(seconds=30)
        assert settings.max_nesting_depth == 5
        assert settings.max_nesting_depths_per_field == {"related": 2}
        assert settings.manage_schema is False
        assert "sku_unique" in await Product.index_names()

        item = Product(sku="A-1", price=Decimal("9.99"))
        assert "beanie_config" not in item.model_dump()
        await item.insert()

        raw = await database["cfg_products"].find_one({"_id": item.id})
        assert raw is not None
        assert "beanie_config" not in raw
        assert "note" not in raw
        assert raw["sku"] == "A-1"

        item.sku = "A-2"
        assert item.beanie_state.is_changed
        await item.save_changes()
        loaded = await Product.get(item.id)
        assert loaded is not None
        assert loaded.sku == "A-2"

        await loaded.delete()
        assert await Product.find_all().to_list() == []
        assert len(await Product.find_all(with_deleted=True).to_list()) == 1


async def test_view_with_beanie_config(database):
    class Item(Document):
        name: str
        price: float

        beanie_config = DocumentConfig(name="cfg_view_items")

    class CheapItem(View):
        name: str
        price: float

        beanie_config = ViewConfig(
            source=Item,
            name="cfg_cheap_items",
            pipeline=[{"$match": {"price": {"$lt": 10}}}],
        )

    assert "beanie_config" not in CheapItem.model_fields

    async with await init_beanie(
        database=database, document_models=[Item, CheapItem]
    ):
        await Item(name="Pen", price=2.5).insert()
        await Item(name="Desk", price=120.0).insert()

        found = await CheapItem.find_all().to_list()
        assert [row.name for row in found] == ["Pen"]
        assert "beanie_config" not in found[0].model_dump()


async def test_inheritance_with_beanie_config(database):
    class Animal(Document):
        name: str

        beanie_config = DocumentConfig(
            is_root=True,
            name="cfg_animals",
            class_key="_kind",
            use_soft_delete=True,
        )

    class Cat(Animal):
        indoor: bool = True

    class Dog(Animal):
        breed: str

        beanie_config = DocumentConfig(class_value="dog")

    class HardDeletedBird(Animal):
        wingspan: int

        beanie_config = DocumentConfig(
            class_value="bird",
            use_soft_delete=False,
        )

    async with await init_beanie(
        database=database,
        document_models=[Animal, Cat, Dog, HardDeletedBird],
    ):
        assert Cat.beanie_model.collection_name == "cfg_animals"
        assert Cat.beanie_model.settings.class_key == "_kind"
        assert Cat.beanie_model.settings.use_soft_delete is True

        assert Dog.beanie_model.collection_name == "cfg_animals"
        assert Dog.beanie_model.settings.class_key == "_kind"
        assert Dog.beanie_model.settings.use_soft_delete is True

        assert HardDeletedBird.beanie_model.collection_name == "cfg_animals"
        assert HardDeletedBird.beanie_model.settings.use_soft_delete is False

        dog = await Dog(name="Rex", breed="shepherd").insert()
        cat = await Cat(name="Mittens").insert()
        raw_dog = await database["cfg_animals"].find_one({"_id": dog.id})
        assert raw_dog is not None
        assert raw_dog["_kind"] == "dog"

        all_animals = await Animal.find_all(with_children=True).to_list()
        assert {a.name for a in all_animals} == {"Rex", "Mittens"}
        await cat.delete()
        remaining = await Animal.find_all(with_children=True).to_list()
        assert [a.name for a in remaining] == ["Rex"]


async def test_mixed_parent_and_child_config_and_settings(database):
    class LegacyRoot(Document):
        name: str

        class Settings:
            is_root = True
            name = "cfg_mixed_legacy_root"
            use_soft_delete = True

    class ModernChild(LegacyRoot):
        tag: str

        beanie_config = DocumentConfig(class_value="modern")

    class ModernRoot(Document):
        name: str

        beanie_config = DocumentConfig(
            is_root=True,
            name="cfg_mixed_modern_root",
            use_soft_delete=True,
        )

    class LegacyChild(ModernRoot):
        tag: str

        class Settings:
            class_value = "legacy"

    async with await init_beanie(
        database=database,
        document_models=[LegacyRoot, ModernChild, ModernRoot, LegacyChild],
    ):
        assert ModernChild.beanie_model.collection_name == (
            "cfg_mixed_legacy_root"
        )
        assert ModernChild.beanie_model.settings.use_soft_delete is True
        assert LegacyChild.beanie_model.collection_name == (
            "cfg_mixed_modern_root"
        )
        assert LegacyChild.beanie_model.settings.use_soft_delete is True


async def test_both_beanie_config_and_settings_raises_model_error(database):
    class BothDoc(Document):
        name: str
        beanie_config = DocumentConfig(name="a")

        class Settings:
            name = "b"

    with pytest.raises(ModelError, match="both beanie_config") as exc_info:
        await init_beanie(database=database, document_models=[BothDoc])
    assert exc_info.value.beanie_hint

    class BothView(View):
        name: str
        beanie_config = ViewConfig(source="a", pipeline=[])

        class Settings:
            source = "b"
            pipeline = []

    with pytest.raises(ModelError, match="both beanie_config") as exc_info:
        await init_beanie(database=database, document_models=[BothView])
    assert exc_info.value.beanie_hint


async def test_wrong_config_type_raises_model_error(database):
    wrong_view_cfg: Any = ViewConfig(source="x", pipeline=[])

    class DocWithViewConfig(Document):
        name: str
        beanie_config: ClassVar[Any] = wrong_view_cfg

    with pytest.raises(ModelError, match="DocumentConfig") as exc_info:
        await init_beanie(
            database=database, document_models=[DocWithViewConfig]
        )
    assert exc_info.value.beanie_hint

    wrong_doc_cfg: Any = DocumentConfig(name="x")

    class ViewWithDocConfig(View):
        name: str
        beanie_config: ClassVar[Any] = wrong_doc_cfg

    with pytest.raises(ModelError, match="ViewConfig") as exc_info:
        await init_beanie(
            database=database, document_models=[ViewWithDocConfig]
        )
    assert exc_info.value.beanie_hint

    wrong_dict: Any = {"name": "x"}

    class DocWithRawDict(Document):
        name: str
        beanie_config: ClassVar[Any] = wrong_dict

    with pytest.raises(ModelError, match="DocumentConfig") as exc_info:
        await init_beanie(database=database, document_models=[DocWithRawDict])
    assert exc_info.value.beanie_hint


async def test_legacy_settings_emits_deprecation_warning(database):
    class LegacyDoc(Document):
        name: str

        class Settings:
            name = "cfg_legacy_doc"

    class LegacyView(View):
        name: str

        class Settings:
            source = "cfg_legacy_doc"
            pipeline = [{"$match": {}}]

    with pytest.warns(
        DeprecationWarning,
        match=r"LegacyDoc\.Settings is deprecated, use LegacyDoc\.beanie_config = DocumentConfig\(\.\.\.\)",
    ):
        async with await init_beanie(
            database=database, document_models=[LegacyDoc]
        ):
            assert LegacyDoc.beanie_model.collection_name == "cfg_legacy_doc"

    with pytest.warns(
        DeprecationWarning,
        match=r"LegacyView\.Settings is deprecated, use LegacyView\.beanie_config = ViewConfig\(\.\.\.\)",
    ):
        async with await init_beanie(
            database=database, document_models=[LegacyView]
        ):
            assert LegacyView.beanie_model.collection_name == "LegacyView"
