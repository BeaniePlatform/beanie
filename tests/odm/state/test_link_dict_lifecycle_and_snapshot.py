"""A linked document built from a user dict is NEW/BUILT with no saved state,
while one built from a fetched stored row (`fetch_links=True`) is
STORED/LOADED with a saved-state baseline."""

import pytest
from bson import ObjectId
from pydantic import Field

from beanie import Document
from beanie.documents import Lifecycle, Origin
from beanie.exceptions import StateNotSavedError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Leaf(Document):
    label: str = ""

    class Settings:
        use_state_management = True


class Branch(Document):
    title: str = ""
    leaf: Link[Leaf] | None = None

    class Settings:
        use_state_management = True


class Tree(Document):
    title: str = ""
    leaves: list[BackLink["BoundLeaf"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "tree"}
    )

    class Settings:
        use_state_management = True


class BoundLeaf(Document):
    label: str = ""
    tree: Link[Tree] | None = None

    class Settings:
        use_state_management = True


Tree.model_rebuild()


@pytest.fixture
async def database():
    async with init(Leaf, Branch, Tree, BoundLeaf) as db:
        yield db


def test_link_built_from_user_dict_is_new_built_without_saved_state(database):
    branch = Branch(title="b", leaf={"id": ObjectId(), "label": "draft"})
    assert isinstance(branch.leaf, Leaf)
    assert branch.leaf.beanie_state.lifecycle is Lifecycle.NEW
    assert branch.leaf.beanie_state.origin is Origin.BUILT
    assert branch.leaf.beanie_state.saved_state is None


async def test_link_built_from_user_dict_refuses_save_changes(database):
    branch = Branch(title="b", leaf={"id": ObjectId(), "label": "draft"})
    assert isinstance(branch.leaf, Leaf)
    with pytest.raises(StateNotSavedError):
        await branch.leaf.save_changes()


async def test_link_fetched_from_database_is_stored_loaded_with_saved_state(
    database,
):
    leaf = await Leaf(label="orig").insert()
    branch = await Branch(title="b", leaf=leaf).insert()

    loaded = await Branch.find_one(Branch.id == branch.id, fetch_links=True)
    assert loaded is not None
    assert isinstance(loaded.leaf, Leaf)
    assert loaded.leaf.beanie_state.lifecycle is Lifecycle.STORED
    assert loaded.leaf.beanie_state.origin is Origin.LOADED
    assert loaded.leaf.beanie_state.saved_state is not None
    assert loaded.leaf.beanie_state.is_changed is False

    loaded.leaf.label = "edited"
    await loaded.leaf.save_changes()
    reloaded = await Leaf.get(leaf.id)
    assert reloaded is not None
    assert reloaded.label == "edited"


def test_back_link_built_from_user_dict_is_new_built_without_saved_state(
    database,
):
    tree = Tree(title="oak", leaves=[{"id": ObjectId(), "label": "draft"}])
    assert len(tree.leaves) == 1
    assert isinstance(tree.leaves[0], BoundLeaf)
    assert tree.leaves[0].beanie_state.lifecycle is Lifecycle.NEW
    assert tree.leaves[0].beanie_state.origin is Origin.BUILT
    assert tree.leaves[0].beanie_state.saved_state is None


def test_back_link_built_from_json_is_new_built_without_saved_state(database):
    raw = f'{{"title": "oak", "leaves": [{{"id": "{ObjectId()}", "label": "draft"}}]}}'
    tree = Tree.model_validate_json(raw)
    assert len(tree.leaves) == 1
    assert isinstance(tree.leaves[0], BoundLeaf)
    assert tree.leaves[0].beanie_state.lifecycle is Lifecycle.NEW
    assert tree.leaves[0].beanie_state.origin is Origin.BUILT
    assert tree.leaves[0].beanie_state.saved_state is None


async def test_back_link_fetched_from_database_is_stored_loaded_with_saved_state(
    database,
):
    tree = await Tree(title="oak").insert()
    leaf = await BoundLeaf(label="orig", tree=tree).insert()

    loaded = await Tree.find_one(Tree.id == tree.id, fetch_links=True)
    assert loaded is not None
    assert len(loaded.leaves) == 1
    assert isinstance(loaded.leaves[0], BoundLeaf)
    assert loaded.leaves[0].beanie_state.lifecycle is Lifecycle.STORED
    assert loaded.leaves[0].beanie_state.origin is Origin.LOADED
    assert loaded.leaves[0].beanie_state.saved_state is not None
    assert loaded.leaves[0].beanie_state.is_changed is False
    assert loaded.leaves[0].id == leaf.id
