"""docs/odm/init.md "Errors" (`MongoDBVersionError`): a server older than
MongoDB 6.0 is refused with its version in the message, the client that
`init_beanie` made from `connection_string` is closed, and `add_database()`
refuses the same server. The test needs MONGODB_DSN to point at a mongod 5.0
or older (for example `docker run --network host mongo:5.0 mongod --port
27641`); on a newer server it is skipped."""

import pytest

from beanie import Document, init_beanie
from beanie.database import add_database
from beanie.exceptions import MongoDBVersionError
from tests.support.database import (
    dsn_with_database,
    require_server_below,
    scratch_database,
    unique_database_name,
    wait_for_no_connections,
)

pytestmark = [pytest.mark.feature, pytest.mark.mongo_version]


class Parcel(Document):
    weight: int = 0


async def test_an_old_server_is_refused_with_its_version_and_the_owned_client_is_closed(
    cli,
):
    await require_server_below(cli, (6, 0))
    found = (await cli.admin.command("buildInfo"))["version"]
    app_name = unique_database_name("app")

    with pytest.raises(MongoDBVersionError) as caught:
        await init_beanie(
            connection_string=dsn_with_database(
                unique_database_name("old"), appName=app_name
            ),
            document_models=[Parcel],
        )

    assert str(caught.value) == (
        f"Beanie 3 needs MongoDB 6.0 or newer, the server is {found}"
    )
    assert caught.value.beanie_hint == "Use MongoDB 6 or newer."
    await wait_for_no_connections(cli, app_name)
    async with scratch_database("old") as database:
        with pytest.raises(MongoDBVersionError, match=found):
            await add_database(database, document_models=[Parcel])
