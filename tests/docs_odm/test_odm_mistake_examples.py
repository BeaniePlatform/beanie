"""The examples of the docs about the key `id`, a field named like a method
and a link that is not loaded."""

import ast

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import InitError, LinkNotLoadedError, QueryError
from beanie.fields import Link, WriteRules
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature


class Product(Document):
    name: str = ""


class Door(Document):
    height: int = 0


class House(Document):
    door: Link[Door]


class Counter(Document):
    total: int = Field(default=0, alias="count")


def example(page: str, after: str) -> str:
    """The first python block of `page` that follows the text `after`."""
    text = (REPOSITORY / "docs" / page).read_text(encoding="utf-8")
    block = text.split(after, 1)[1].split("```python\n", 1)[1]
    return block.split("```", 1)[0]


async def test_the_key_id_of_the_migration_guide_is_refused():
    async with init(Product):
        product = await Product(name="a").insert()
        code = example(
            "project/migrating-from-2x.md",
            "### The key `id` in a dict filter or update",
        )
        assert '{"id": product.id}' in code
        new = example("project/migrating-from-2x.md", "added a field named")
        assert new.strip().endswith("# raises QueryError")
        with pytest.raises(QueryError):
            await eval(
                new.split("await ", 1)[1].split("  #", 1)[0],
                {"Product": Product, "product": product},
            )


async def test_the_field_named_count_of_the_migration_guide_is_refused():
    code = example(
        "project/migrating-from-2x.md",
        "### A field with the name of a Document method",
    )
    namespace: dict = {"Document": Document, "__name__": __name__}
    with pytest.warns(UserWarning, match="shadows an attribute"):
        exec(code.split("await init_beanie", 1)[0], namespace)
    with pytest.raises(InitError, match=r"Counter\.count"):
        async with init(namespace["Counter"]):
            pass


async def test_the_alias_of_the_names_page_keeps_the_stored_name():
    code = example(
        "odm/names-of-a-model.md", "## A field cannot have the name"
    )
    assert 'total: int = Field(default=0, alias="count")' in code
    async with init(Counter):
        await Counter(count=2).insert()
        assert await Counter.find({"count": 2}).count() == 1


async def test_the_relations_page_example_raises():
    code = example("odm/relations.md", "A `Link` or a `BackLink` is not")
    assert "house.door.height  # raises LinkNotLoadedError" in code
    async with init(Door, House):
        stored = await House(door=Door(height=1)).insert(
            link_rule=WriteRules.WRITE
        )
        house = await House.get(stored.id)
        assert house is not None
        with pytest.raises(LinkNotLoadedError):
            house.door.height


class Item(Document):
    name: str = ""

    class Settings:
        is_root = True


class Numbered(Item):
    number: int = Field(default=0, alias="id")


async def run_clean_up(models: str, namespace: dict) -> None:
    """The clean-up of the migration guide, with `models` as its list."""
    code = example(
        "project/migrating-from-2x.md", "Rows that 2.x updates gave a stray"
    )
    assert "models = [Product]" in code
    code = code.replace("models = [Product]", f"models = {models}")
    compiled = compile(code, "guide", "exec", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    await eval(compiled, namespace)


async def test_the_clean_up_of_the_migration_guide_removes_stray_id_keys():
    async with init(Product):
        collection = Product.get_pymongo_collection()
        await collection.insert_one({"name": "a", "id": 1})
        await run_clean_up("[Product]", {"Product": Product})
        row = await collection.find_one()
        assert row is not None
        assert "id" not in row


async def test_the_clean_up_keeps_the_data_of_a_model_that_stores_id():
    async with init(Item, Numbered):
        await Numbered(id=5).insert()
        await run_clean_up(
            "[Product, Numbered]",
            {"Product": Item, "Numbered": Numbered},
        )
        row = await Item.get_pymongo_collection().find_one()
        assert row is not None
        assert row["id"] == 5
