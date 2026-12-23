"""docs/odm/names-of-a-model.md (BEANI-1880 slice 5): the four groups of
names on a model (`beanie_state`, `beanie_model`, `beanie_links`,
`beanie_family`) with the results that the page promises, and the table of
the 2.x names that still work and warn: every row of the one table of
deprecated members (`MEMBERS`) is on the page, with its old and its new name."""

import pytest

from beanie import Document, View
from beanie._deprecation import MEMBERS
from beanie.exceptions import InitError, UsageError
from beanie.fields import Link
from tests.support.process import REPOSITORY

PAGE_FILE = REPOSITORY / "docs" / "odm" / "names-of-a-model.md"


class NpOwner(Document):
    name: str = ""

    class Settings:
        name = "doc_names_owner"
        use_state_management = True
        state_management_save_previous = True


class NpPet(Document):
    name: str = ""
    owner: Link[NpOwner] | None = None

    class Settings:
        name = "doc_names_pet"


class NpVehicle(Document):
    class Settings:
        name = "doc_names_vehicle"
        is_root = True


class NpCar(NpVehicle):
    pass


class NpOwnerView(View):
    name: str

    class Settings:
        source = NpOwner
        pipeline = [{"$match": {"name": {"$ne": ""}}}]
        name = "doc_names_owner_view"


@pytest.fixture
async def models(fresh):
    await fresh(NpOwner, NpPet, NpVehicle, NpCar)


async def test_state_of_a_document(models):
    owner = await NpOwner(name="a").insert()
    assert owner.beanie_state.is_changed is False
    assert owner.beanie_state.has_pending_write is False
    owner.name = "b"
    assert owner.beanie_state.is_changed is True
    assert owner.beanie_state.has_pending_write is True
    assert owner.beanie_state.changes() == {"name": "b"}
    assert owner.beanie_state.saved_state["name"] == "a"
    owner.beanie_state.rollback()
    assert owner.name == "a"


async def test_the_previous_state_of_a_document(models):
    owner = await NpOwner(name="a").insert()
    owner.name = "b"
    await owner.save_changes()
    assert owner.beanie_state.has_changed is True
    assert owner.beanie_state.previous_changes() == {"name": "b"}
    assert owner.beanie_state.previous_saved_state["name"] == "a"


def test_model_group_of_a_class(models):
    assert NpOwner.beanie_model.collection_name == "doc_names_owner"
    assert NpOwner.beanie_model.settings.name == "doc_names_owner"
    assert NpOwner.beanie_model.use_state_management is True
    for name in ("bson_encoders", "model_type"):
        assert hasattr(NpOwner.beanie_model, name)
    for name in (
        "inspect_collection",
        "pymongo_database",
        "pymongo_collection",
    ):
        assert callable(getattr(NpOwner.beanie_model, name))


async def test_links_group_of_a_class(models):
    assert list(NpPet.beanie_links.fields) == ["owner"]
    owner = await NpOwner(name="a").insert()
    assert NpOwner.beanie_links.link_from_id(owner.id).ref.id == owner.id
    assert owner.beanie_links.to_ref().id == owner.id
    with pytest.raises(UsageError) as caught:
        NpOwner.beanie_links.to_ref()
    assert caught.value.beanie_hint


def test_family_group_of_a_class(models):
    assert NpVehicle.beanie_family.class_id == "NpVehicle"
    assert NpCar.beanie_family.class_id == "NpVehicle.NpCar"
    assert NpCar.beanie_family.root is NpVehicle
    assert NpCar.beanie_family.parent is NpVehicle
    assert dict(NpVehicle.beanie_family.children) == {"NpVehicle.NpCar": NpCar}


def test_every_member_of_the_family_group_is_on_the_page(models):
    page = PAGE_FILE.read_text(encoding="utf-8")
    section = page.split("## `beanie_family`")[1].split("\n## ")[0]
    members = [
        name for name in dir(NpCar.beanie_family) if not name.startswith("_")
    ]
    assert "class_key" in members
    assert [m for m in members if f"beanie_family.{m}" not in section] == []


async def test_a_view_has_no_family_group_and_a_smaller_model_group(fresh):
    await fresh(NpOwner, NpOwnerView)
    assert not hasattr(NpOwnerView, "beanie_family")
    for name in ("inspect_collection", "use_state_management"):
        assert not hasattr(NpOwnerView.beanie_model, name)
    for name in (
        "bson_encoders",
        "collection_name",
        "model_type",
        "pymongo_collection",
        "pymongo_database",
        "settings",
    ):
        assert hasattr(NpOwnerView.beanie_model, name)


def test_the_page_says_what_a_view_has_and_lacks():
    page = PAGE_FILE.read_text(encoding="utf-8")
    assert "A view has no `beanie_family`" in page


async def test_a_field_with_a_reserved_prefix_is_refused(fresh):
    class Bad(Document):
        beanie_extra: int = 0

        class Settings:
            name = "doc_names_bad"

    with pytest.raises(InitError) as caught:
        await fresh(Bad)
    assert "beanie_extra" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("old", sorted(MEMBERS))
def test_the_page_lists_every_deprecated_member(old):
    page = PAGE_FILE.read_text(encoding="utf-8")
    row = MEMBERS[old]
    assert f"`{row.old}`" in page
    assert f"`{row.new}`" in page
