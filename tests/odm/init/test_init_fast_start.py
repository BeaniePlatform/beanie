"""docs/odm/init.md "Fast start": `fast_start=True` registers the classes in
memory and makes no call to the server, so no index and no collection is made.
It cannot be combined with extra databases, which are read, and it does not
support views or time series."""

import pytest

from beanie import Document, View, init_beanie
from beanie.exceptions import InitError, NotSupportedError
from tests.support.database import (
    dsn_with_database,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Product(Document):
    sku: str = ""

    class Settings:
        indexes = ["sku"]


class CheapProduct(View):
    sku: str = ""

    class Settings:
        source = Product
        pipeline = [{"$match": {"sku": "cheap"}}]


@pytest.fixture
async def database():
    async with scratch_database("fast") as database:
        yield database


@pytest.fixture
async def extra():
    async with scratch_database("fast_extra") as extra:
        yield extra


async def test_a_fast_start_makes_no_call_to_the_server_and_no_index(database):
    result = await init_beanie(
        database=database, document_models=[Product], fast_start=True
    )

    assert result.document_models == [Product]
    assert await database.list_collection_names() == []
    await Product(sku="milk").insert()
    assert await Product.find_all().count() == 1
    indexes = await Product.get_pymongo_collection().index_information()
    assert list(indexes) == ["_id_"]


async def test_fast_start_with_databases_is_refused_and_does_nothing(
    database, extra
):
    with pytest.raises(InitError, match="fast_start") as caught:
        await init_beanie(
            database=database,
            document_models=[Product],
            fast_start=True,
            databases=[extra],
        )

    assert "the extra databases of databases=" in str(caught.value)
    assert "add_database()" in caught.value.beanie_hint
    assert await database.list_collection_names() == []
    assert await extra.list_collection_names() == []


async def test_fast_start_with_connection_strings_is_refused_and_does_nothing(
    database,
):
    with pytest.raises(InitError, match="fast_start") as caught:
        await init_beanie(
            database=database,
            document_models=[Product],
            fast_start=True,
            connection_strings=[
                dsn_with_database(unique_database_name("fast_extra"))
            ],
        )

    assert "the extra databases of connection_strings=" in str(caught.value)
    assert caught.value.beanie_hint
    assert await database.list_collection_names() == []


async def test_fast_start_does_not_support_a_view(database):
    with pytest.raises(NotSupportedError, match="fast_start"):
        await init_beanie(
            database=database,
            document_models=[Product, CheapProduct],
            fast_start=True,
        )
