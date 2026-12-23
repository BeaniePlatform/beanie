"""docs/odm/init.md "What init_beanie returns": `close()` also releases the
classes of its result, so a class used afterwards raises
`CollectionNotInitializedError` with the hint to call `init_beanie`. A class
that a later `init_beanie` set up again belongs to the later result."""

import pytest

from beanie import Document, View, init_beanie
from beanie.exceptions import (
    CollectionNotInitializedError,
    ViewNotInitializedError,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Cat(Document):
    name: str = ""


class Dog(Document):
    name: str = ""


class CatNameView(View):
    name: str

    class Settings:
        source = Cat
        pipeline = [{"$project": {"name": 1}}]


@pytest.fixture
async def database():
    async with scratch_database("close") as database:
        yield database


@pytest.fixture
async def other():
    async with scratch_database("close_other") as other:
        yield other


async def test_the_classes_of_a_result_are_released_by_close(database):
    result = await init_beanie(database=database, document_models=[Cat, Dog])
    await Cat(name="Tom").insert()
    assert await Cat.find().count() == 1

    await result.close()

    for model in (Cat, Dog):
        with pytest.raises(CollectionNotInitializedError) as caught:
            model.find()
        assert "init_beanie" in caught.value.beanie_hint


async def test_leaving_the_block_releases_the_classes(database):
    async with await init_beanie(database=database, document_models=[Cat]):
        await Cat(name="Tom").insert()

    with pytest.raises(CollectionNotInitializedError):
        await Cat.find_one()
    with pytest.raises(CollectionNotInitializedError):
        await Cat(name="Kit").insert()


async def test_a_view_is_released_too(database):
    result = await init_beanie(
        database=database, document_models=[Cat, CatNameView]
    )

    await result.close()

    with pytest.raises(ViewNotInitializedError):
        CatNameView.find()


async def test_the_client_of_the_caller_stays_usable(database):
    result = await init_beanie(database=database, document_models=[Cat])

    await result.close()

    assert await database.client.admin.command("ping")


async def test_a_second_close_leaves_a_new_init_alone(database):
    result = await init_beanie(database=database, document_models=[Cat])
    await result.close()
    again = await init_beanie(database=database, document_models=[Cat])

    await result.close()  # the old result: it does not release the new init

    await Cat(name="Tom").insert()
    assert await Cat.find().count() == 1
    await again.close()


async def test_a_class_set_up_again_by_a_later_init_is_not_released(
    database, other
):
    first = await init_beanie(database=database, document_models=[Cat])
    second = await init_beanie(database=other, document_models=[Cat])

    await first.close()  # the last init wins: Cat is bound to `other`

    await Cat(name="Tom").insert()
    assert (
        await other[Cat.beanie_model.collection_name].count_documents({}) == 1
    )
    await second.close()


async def test_a_class_outside_the_result_is_not_released(database):
    first = await init_beanie(database=database, document_models=[Cat])
    second = await init_beanie(database=database, document_models=[Dog])

    await first.close()

    await Dog(name="Rex").insert()  # Dog belongs to `second`
    with pytest.raises(CollectionNotInitializedError):
        Cat.find()
    await second.close()


async def test_closing_the_earlier_and_then_the_later_init_leaves_no_class_set_up(
    database, other
):
    first = await init_beanie(database=database, document_models=[Cat])
    second = await init_beanie(database=other, document_models=[Cat])

    await first.close()  # the class belongs to `second`: left alone
    await second.close()  # now nothing of either init is left

    with pytest.raises(CollectionNotInitializedError):
        Cat.find()


async def test_closing_the_later_init_first_puts_the_earlier_back(
    database, other
):
    first = await init_beanie(database=database, document_models=[Cat])
    second = await init_beanie(database=other, document_models=[Cat])

    await second.close()  # Cat is the class of `first` again

    await Cat(name="Tom").insert()
    assert (
        await database[Cat.beanie_model.collection_name].count_documents({})
        == 1
    )
    await first.close()
    with pytest.raises(CollectionNotInitializedError):
        Cat.find()
