"""One source of truth for "this class has a cache": the registry of the
backends. A class that the registry does not know is read from the database,
whatever its settings say."""

import pytest

from beanie import Document
from beanie._odm.cache import clear_cache_registries
from tests.support.database import init

pytestmark = pytest.mark.feature


class Country(Document):
    code: str

    class Settings:
        use_cache = True


async def test_a_class_the_cache_registry_does_not_know_reads_the_database():
    async with init(Country):
        await Country(code="CR").insert()
        clear_cache_registries()

        found = await Country.find().to_list()

    assert [country.code for country in found] == ["CR"]
