"""docs/odm/init.md "Errors" (`MongoDBVersionError`) and "Fast start": init
reads the version of the server once per call and accepts MongoDB 6.0 or
newer; `fast_start=True` reads nothing."""

import pytest

from beanie import Document, init_beanie
from tests.support.commands import CommandLog
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Probe(Document):
    label: str = ""


@pytest.fixture
async def database():
    async with scratch_database("version") as database:
        yield database


async def test_the_real_server_is_accepted_and_its_version_is_in_the_result(
    database,
):
    info = await database.command({"buildInfo": 1})

    result = await init_beanie(database=database, document_models=[Probe])

    assert result.server_info.version == info["version"]
    assert result.server_info.database_major_version == int(
        info["version"].split(".")[0]
    )
    assert result.server_info.database_major_version >= 6


async def test_the_version_is_asked_once_for_all_the_classes_of_a_call():
    class Parcel(Document):
        weight: int = 0

    log = CommandLog()
    async with scratch_database("version", listeners=[log]) as database:
        await init_beanie(database=database, document_models=[Probe, Parcel])

    assert log.names.count("buildInfo") == 1


async def test_a_fast_start_does_not_read_the_version():
    log = CommandLog()
    async with scratch_database("version", listeners=[log]) as database:
        result = await init_beanie(
            database=database, document_models=[Probe], fast_start=True
        )

    assert "buildInfo" not in log.names
    assert result.server_info.version == ""
    assert result.server_info.database_major_version == -1
