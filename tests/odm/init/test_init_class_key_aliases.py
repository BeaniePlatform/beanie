"""Deprecated class key and value aliases (`class_id`, `class_id_value`),
deprecated `Collection` inner class on ancestors, and `UnknownClassValueError`
when unpacking a stored row whose class value has no registered class."""

import pytest

from beanie import Document, init_beanie
from beanie._odm.settings.renamed import (
    RENAMED_SETTINGS,
    old_name_of,
    read_setting,
    warn_old_names,
)
from beanie._odm.utils.init.class_setup import _own_class_id_value
from beanie._odm.utils.parsing import parse_obj
from beanie.exceptions import (
    BeanieError,
    ModelError,
    UnknownClassValueError,
)
from beanie.platform.introspection._spec import _class_id, class_id_key
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def database():
    async with scratch_database("class_key_aliases") as database:
        yield database


def make_old_family():
    class Root(Document):
        class Settings:
            is_root = True
            class_id = "kind"

    class Child(Root):
        class Settings:
            class_id_value = "kid"

    return Root, Child


def test_the_renamed_table_has_the_two_old_names():
    assert RENAMED_SETTINGS == {
        "class_id": "class_key",
        "class_id_value": "class_value",
    }
    assert old_name_of("class_key") == "class_id"
    assert old_name_of("class_value") == "class_id_value"
    assert old_name_of("name") is None


def test_introspection_reads_the_old_key_name_and_warns():
    root, _ = make_old_family()
    with pytest.warns(
        DeprecationWarning,
        match="Settings.class_id is deprecated, use .*class_key",
    ):
        assert class_id_key(root) == "kind"


def test_introspection_reads_the_old_value_name_and_warns():
    root, child = make_old_family()
    with pytest.warns(
        DeprecationWarning,
        match="Settings.class_id_value is deprecated, use .*class_value",
    ):
        assert _class_id(child, root) == "kid"


def test_the_setup_reads_the_old_value_name_and_warns():
    _, child = make_old_family()
    with pytest.warns(DeprecationWarning, match="class_value"):
        assert _own_class_id_value(child) == "kid"


def test_the_new_names_do_not_warn(recwarn):
    class Root(Document):
        class Settings:
            is_root = True
            class_key = "kind"
            class_value = "root_kind"

    assert class_id_key(Root) == "kind"
    assert _own_class_id_value(Root) == "root_kind"
    assert not recwarn.list


def test_the_new_name_wins_over_the_old_one(recwarn):
    class BothNames(Document):
        class Settings:
            is_root = True
            class_key = "new_key"
            class_id = "old_key"

    assert class_id_key(BothNames) == "new_key"
    assert not recwarn.list


def test_a_class_warns_only_once():
    root, _ = make_old_family()
    with pytest.warns(DeprecationWarning, match="class_key"):
        class_id_key(root)
    assert class_id_key(root) == "kind"


def test_read_setting_without_an_old_name_is_plain():
    assert read_setting(object, "name", lambda name: "collection") == (
        "collection"
    )
    assert read_setting(object, "name", lambda name: None) is None


def test_warn_old_names_ignores_names_that_are_not_old():
    class Plain:
        pass

    warn_old_names(Plain, ["something"])
    warn_old_names(Plain, [])


async def test_init_with_deprecated_class_id_and_class_id_value_warns_and_works(
    database,
):
    root, child = make_old_family()
    with pytest.warns(DeprecationWarning, match="class_id"):
        await init_beanie(database=database, document_models=[root, child])

    saved = await child().insert()
    raw = await root.beanie_model.pymongo_collection().find_one(
        {"_id": saved.id}
    )
    assert raw["kind"] == "kid"
    assert str(child.beanie_family.class_key) == "kind"
    assert child.beanie_family.class_id == "kid"


async def test_an_unlisted_ancestor_with_deprecated_collection_is_named(
    database,
):
    class LegacyBase(Document):
        class Collection:
            name = "legacy_base"

    class ModernChild(LegacyBase):
        pass

    with pytest.raises(ModelError) as caught:
        await init_beanie(database=database, document_models=[ModernChild])

    assert str(caught.value).startswith("LegacyBase:")
    assert "Collection" in str(caught.value)
    assert "Settings" in caught.value.beanie_hint


async def test_a_listed_ancestor_with_deprecated_collection_is_named(database):
    class LegacyBase(Document):
        class Collection:
            name = "legacy_base"

    class ModernChild(LegacyBase):
        pass

    with pytest.raises(ModelError) as caught:
        await init_beanie(
            database=database, document_models=[ModernChild, LegacyBase]
        )

    assert str(caught.value).startswith("LegacyBase:")
    assert "Collection" in str(caught.value)
    assert "Settings" in caught.value.beanie_hint


class Animal(Document):
    name: str = ""

    class Settings:
        is_root = True


class Dog(Animal):
    pass


class SharedRoot(Document):
    class Settings:
        name = "shared_items"
        class_key = "kind_code"
        is_root = True


class FirstSharedItem(SharedRoot):
    quantity: int = 0

    class Settings:
        class_value = "first_item"


@pytest.fixture
async def animals(database):
    await init_beanie(database=database, document_models=[Animal, Dog])
    return Animal.beanie_model.pymongo_collection()


def test_a_row_with_an_unknown_class_value_raises_when_unpacked(animals):
    with pytest.raises(UnknownClassValueError) as caught:
        parse_obj(Animal, {"name": "ghost", "_class_id": "Animal.Ghost"})

    text = str(caught.value)
    assert "Animal.Ghost" in text
    assert "Animal" in text
    assert "migrate" in text
    assert "document_models" in caught.value.beanie_hint
    assert isinstance(caught.value, BeanieError)


async def test_a_find_does_not_reach_a_row_of_an_unknown_class(animals):
    await Dog(name="rex").insert()
    await animals.insert_one({"name": "ghost", "_class_id": "Animal.Ghost"})
    await animals.insert_one({"name": "stranger", "_class_id": "Stranger"})

    assert await Animal.find({"_class_id": "Stranger"}).to_list() == []
    assert await Animal.find_one({"_class_id": "Stranger"}) is None
    rows = await Animal.find(
        {"_class_id": {"$exists": True}}, with_children=True
    ).to_list()
    assert [row.name for row in rows] == ["rex"]


async def test_rows_of_the_root_and_of_a_child_still_read(animals):
    await Animal(name="plain").insert()
    await Dog(name="rex").insert()

    rows = (
        await Animal.find({"_class_id": {"$exists": True}}, with_children=True)
        .sort("name")
        .to_list()
    )
    assert [type(row) for row in rows] == [Animal, Dog]


def test_a_row_without_a_class_value_is_unpacked_as_the_root(animals):
    row = parse_obj(Animal, {"name": "legacy"})
    assert type(row) is Animal


async def test_a_row_of_a_shared_collection_with_an_unknown_value_raises(
    database,
):
    await init_beanie(
        database=database, document_models=[SharedRoot, FirstSharedItem]
    )

    with pytest.raises(UnknownClassValueError) as caught:
        parse_obj(SharedRoot, {"kind_code": "Ghost", "quantity": 1})

    text = str(caught.value)
    assert "Ghost" in text
    assert "SharedRoot" in text
    assert "shared_items" in text
    assert "document_models" in caught.value.beanie_hint


def test_a_class_of_the_family_outside_the_queried_branch_is_known(animals):
    row = parse_obj(Dog, {"name": "plain", "_class_id": "Animal"})
    assert type(row) is Dog
    assert row.name == "plain"
