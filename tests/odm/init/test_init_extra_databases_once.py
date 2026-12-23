"""docs/odm/init.md "What init_beanie returns": `databases` is "every prepared
database, the main one first". A database that is given twice (the main one
again in `databases=`, or the same extra one twice) is one database: it is
listed once."""

import pytest

from beanie import Document, init_beanie
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Gadget(Document):
    title: str = ""


@pytest.fixture
async def database():
    async with scratch_database("once") as database:
        yield database


@pytest.fixture
async def extra():
    async with scratch_database("once_extra") as extra:
        yield extra


async def test_the_main_database_given_again_is_listed_once(database, extra):
    result = await init_beanie(
        database=database,
        databases=[database, extra],
        document_models=[Gadget],
    )

    names = [prepared.name for prepared in result.databases]
    if names != [database.name, extra.name]:
        pytest.fail(
            f"databases lists {names}, expected each prepared database "
            f"once: {[database.name, extra.name]}"
        )


async def test_an_extra_database_given_twice_is_listed_once(database, extra):
    result = await init_beanie(
        database=database,
        databases=[extra, extra],
        document_models=[Gadget],
    )

    names = [prepared.name for prepared in result.databases]
    if names != [database.name, extra.name]:
        pytest.fail(
            f"databases lists {names}, expected each prepared database "
            f"once: {[database.name, extra.name]}"
        )
