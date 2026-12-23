"""Inheritance hierarchy, custom_init ordering for unlisted parents, refusal of
multiple Document bases, subclasses declared after init, cross-module link
registry isolation, and same-class-name collisions on a second init call."""

from typing import Annotated

import pydantic
import pytest
from pydantic import ValidationError

from beanie import Document, init_beanie
from beanie.exceptions import BeanieError, InitError, NotSupportedError
from beanie.fields import Indexed
from tests.support.database import scratch_database
from tests.support.process_state import loaded_script

pytestmark = pytest.mark.feature


@pytest.fixture
async def database():
    async with scratch_database("hierarchy") as database:
        yield database


# --- Parent outside the document_models list (`custom_init` order) ---

CUSTOM_INIT_CALLS: list[str] = []


class BaseRecord(Document):
    class Settings:
        is_root = True

    @classmethod
    async def custom_init(cls) -> None:
        CUSTOM_INIT_CALLS.append(cls.__name__)


class ChildRecord(BaseRecord):
    @classmethod
    async def custom_init(cls) -> None:
        CUSTOM_INIT_CALLS.append(cls.__name__)


class LeafRecord(ChildRecord):
    pass


@pytest.fixture(autouse=True)
def clear_custom_init_calls():
    CUSTOM_INIT_CALLS.clear()


async def test_the_hook_of_a_parent_outside_the_list_is_awaited(database):
    await init_beanie(database=database, document_models=[ChildRecord])
    assert CUSTOM_INIT_CALLS == ["BaseRecord", "ChildRecord"]


async def test_the_whole_chain_runs_once_parents_first(database):
    await init_beanie(database=database, document_models=[LeafRecord])
    assert CUSTOM_INIT_CALLS == ["BaseRecord", "ChildRecord", "LeafRecord"]


async def test_a_parent_in_the_list_after_its_child_runs_once(database):
    await init_beanie(
        database=database, document_models=[ChildRecord, BaseRecord]
    )
    assert CUSTOM_INIT_CALLS == ["BaseRecord", "ChildRecord"]


async def test_a_parent_in_the_list_before_its_child_runs_once(database):
    await init_beanie(
        database=database, document_models=[BaseRecord, ChildRecord]
    )
    assert CUSTOM_INIT_CALLS == ["BaseRecord", "ChildRecord"]


# --- Two Document bases refusal ---


class FirstBase(Document):
    first: str | None = None

    class Settings:
        name = "two_bases_first"


class SecondBase(Document):
    second: str | None = None

    class Settings:
        name = "two_bases_second"


class CombinedDocument(FirstBase, SecondBase):
    title: str = ""


async def test_two_document_bases_raise_not_supported(database):
    with pytest.raises(NotSupportedError) as error:
        await init_beanie(
            database=database, document_models=[CombinedDocument]
        )

    message = str(error.value)
    assert "CombinedDocument" in message
    assert "FirstBase" in message
    assert "SecondBase" in message
    assert isinstance(error.value, BeanieError)
    assert "one Document class only" in error.value.beanie_hint


async def test_one_document_base_works_with_its_own_collection(database):
    class SingleChild(FirstBase):
        title: str = ""

        class Settings:
            name = "single_child"

    await init_beanie(database=database, document_models=[SingleChild])
    assert SingleChild.beanie_model.collection_name == "single_child"


# --- Subclass declared after init_beanie ---


class SharedNote(Document):
    title: str = "untitled"
    amount: int = 3
    code: Annotated[str, Indexed()] | None = None


async def test_a_subclass_made_after_a_sibling_init_keeps_the_defaults(
    database,
):
    class FirstSibling(SharedNote):
        pass

    await init_beanie(database=database, document_models=[FirstSibling])

    class SecondSibling(SharedNote):
        extra: str = "extra"

    assert SecondSibling.model_fields["title"].default == "untitled"
    assert SecondSibling.model_fields["amount"].default == 3
    assert SecondSibling.model_fields["id"].default is None

    await init_beanie(database=database, document_models=[SecondSibling])
    made = SecondSibling()
    assert (made.title, made.amount, made.extra) == ("untitled", 3, "extra")
    await made.insert()
    assert made.id is not None
    found = await SecondSibling.find_one(SecondSibling.title == "untitled")
    assert found is not None
    assert found.id == made.id


async def test_the_parent_still_builds_queries_after_a_subclass_is_made(
    database,
):
    class EarlyChild(SharedNote):
        pass

    await init_beanie(database=database, document_models=[EarlyChild])

    class LaterChild(SharedNote):
        pass

    assert str(SharedNote.title) == "title"
    assert str(EarlyChild.amount) == "amount"
    assert str(SharedNote.id) == "_id"
    assert LaterChild.model_fields["title"].default == "untitled"


async def test_a_field_declared_again_without_a_default_stays_required(
    database,
):
    class InitialChild(SharedNote):
        pass

    await init_beanie(database=database, document_models=[InitialChild])

    with pytest.warns(UserWarning, match="shadows"):

        class StrictChild(SharedNote):
            title: str

    assert StrictChild.model_fields["title"].is_required()
    with pytest.raises(ValidationError):
        StrictChild()
    assert StrictChild(title="named").title == "named"


async def test_a_class_with_a_metaclass_of_its_own_works_after_init(database):
    class OwnMeta(type(SharedNote)):
        pass

    class InitialChild(SharedNote):
        pass

    await init_beanie(database=database, document_models=[InitialChild])

    class LaterMetaChild(SharedNote, metaclass=OwnMeta):
        pass

    assert LaterMetaChild().title == "untitled"
    assert LaterMetaChild.model_fields["id"].default is None


# --- Registry collision across two modules with the same class name ---


@pytest.mark.skipif(
    tuple(int(x) for x in pydantic.VERSION.split(".")[:2]) < (2, 10),
    reason="before pydantic 2.10 a forward reference inside Link[...] is "
    "resolved by name, the last registered class wins",
)
async def test_links_resolve_in_the_module_of_the_model(database, tmp_path):
    source_template = (
        "from beanie import Document\n"
        "from beanie.fields import Link\n\n"
        "class Holder(Document):\n"
        "    item: Link['Item']\n\n"
        "    class Settings:\n"
        "        name = 'collision_holder_{tag}'\n\n"
        "class Item(Document):\n"
        "    label: str = '{tag}'\n\n"
        "    class Settings:\n"
        "        name = 'collision_item_{tag}'\n"
    )
    first_path = tmp_path / "collision_alpha.py"
    second_path = tmp_path / "collision_beta.py"
    first_path.write_text(source_template.format(tag="alpha"))
    second_path.write_text(source_template.format(tag="beta"))

    with (
        loaded_script(
            f"collision_alpha_{id(tmp_path)}", first_path
        ) as mod_alpha,
        loaded_script(
            f"collision_beta_{id(tmp_path)}", second_path
        ) as mod_beta,
    ):
        await init_beanie(
            database=database,
            document_models=[mod_alpha.Item, mod_alpha.Holder],
        )
        await init_beanie(
            database=database,
            document_models=[mod_beta.Item, mod_beta.Holder],
        )

        item_alpha = await mod_alpha.Item().insert()
        holder_alpha = await mod_alpha.Holder(item=item_alpha).insert()
        fetched_alpha = await mod_alpha.Holder.get(
            holder_alpha.id, fetch_links=True
        )
        assert type(fetched_alpha.item) is mod_alpha.Item
        assert fetched_alpha.item.label == "alpha"

        item_beta = await mod_beta.Item().insert()
        holder_beta = await mod_beta.Holder(item=item_beta).insert()
        fetched_beta = await mod_beta.Holder.get(
            holder_beta.id, fetch_links=True
        )
        assert type(fetched_beta.item) is mod_beta.Item
        assert fetched_beta.item.label == "beta"


# --- Same class name on a second init_beanie call ---


def make_animal_family():
    class Animal(Document):
        name: str = ""

        class Settings:
            is_root = True

    return Animal, make_cat_below(Animal)


def make_cat_below(animal: type[Document]) -> type[Document]:
    class Cat(animal):
        lives: int = 9

    return Cat


def make_another_cat(animal: type[Document]) -> type[Document]:
    class Cat(animal):
        claws: str = "sharp"

    return Cat


async def test_another_class_of_the_same_name_is_refused_in_a_second_call(
    database,
):
    animal, cat = make_animal_family()
    await init_beanie(database=database, document_models=[animal, cat])
    await cat(lives=3).insert()

    with pytest.raises(InitError, match="Cat") as caught:
        await init_beanie(
            database=database, document_models=[make_another_cat(animal)]
        )

    assert "make_another_cat" in str(caught.value)
    assert "Settings.class_value" in caught.value.beanie_hint
    row = await animal.find_one(with_children=True)
    assert type(row) is cat
    assert row.lives == 3


async def test_the_same_class_defined_again_replaces_the_earlier_one(database):
    animal, first = make_animal_family()
    await init_beanie(database=database, document_models=[animal, first])
    second = make_cat_below(animal)
    assert second is not first

    await init_beanie(database=database, document_models=[second])
    await second(lives=4).insert()
    row = await animal.find_one(with_children=True)
    assert type(row) is second


async def test_the_same_class_again_passes(database):
    animal, cat = make_animal_family()
    await init_beanie(database=database, document_models=[animal, cat])
    await init_beanie(database=database, document_models=[cat])
    await cat(lives=1).insert()
    assert type(await animal.find_one(with_children=True)) is cat
