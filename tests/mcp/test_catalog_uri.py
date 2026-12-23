"""A collection resource address carries the name percent-encoded, and a raw slash is refused."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database
from tests.support.mcp import MODEL_NOTE

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
MCPError = pytest.importorskip("mcp.shared.exceptions").MCPError
server_module = pytest.importorskip("beanie.platform.mcp._server")

NAMES = ["orders", "my coll", "50%", "a/b", "заказы"]
ADDRESSES = {
    "orders": "beanie://collection/orders",
    "my coll": "beanie://collection/my%20coll",
    "50%": "beanie://collection/50%25",
    "a/b": "beanie://collection/a%2Fb",
    "заказы": "beanie://collection/%D0%B7%D0%B0%D0%BA%D0%B0%D0%B7%D1%8B",
}


class Orders(Document):
    label: str

    class Settings:
        name = "orders"


class Spaced(Document):
    label: str

    class Settings:
        name = "my coll"


class Percent(Document):
    label: str

    class Settings:
        name = "50%"


class Slashed(Document):
    label: str

    class Settings:
        name = "a/b"


class Cyrillic(Document):
    label: str

    class Settings:
        name = "заказы"


MODELS = {
    "orders": Orders,
    "my coll": Spaced,
    "50%": Percent,
    "a/b": Slashed,
    "заказы": Cyrillic,
}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_uri") as db:
        await init_on(db, *MODELS.values(), skip_indexes=True)
        for name in NAMES:
            await db[name].insert_one({"label": name})
        yield db


def _client(db: AsyncDatabase[Any], toolbox: Toolbox | None = None) -> Any:
    toolbox = toolbox or Toolbox(
        DataService(db, Policy(mode=Mode.READ_ONLY), models=MODELS)
    )
    return mcp.Client(
        server_module.build_server(toolbox, name="t", version="1")
    )


async def test_listed_addresses_encode_the_collection_name(
    shop: AsyncDatabase[Any],
) -> None:
    async with _client(shop) as client:
        listed = await client.list_resources()
    names = {r.uri: r.name for r in listed.resources}
    assert names["beanie://collection/my%20coll"] == "collection/my coll"
    addresses = {
        r.uri
        for r in listed.resources
        if r.uri.startswith("beanie://collection/")
    }
    assert addresses == set(ADDRESSES.values())


@pytest.mark.parametrize("name", NAMES)
async def test_listed_address_reads_back_its_collection(
    shop: AsyncDatabase[Any], name: str
) -> None:
    async with _client(shop) as client:
        result = await client.read_resource(ADDRESSES[name])
    body = json.loads(result.contents[0].text)
    assert body["ok"] is True
    assert body["collection"] == name


async def test_unencoded_trailing_slash_is_refused_with_a_hint(
    shop: AsyncDatabase[Any],
) -> None:
    async with _client(shop) as client:
        with pytest.raises(MCPError) as caught:
            await client.read_resource("beanie://collection/orders/")
    assert str(caught.value) == (
        "there is no collection 'orders/'; did you mean 'orders'? "
        "Collections: 50%, a/b, my coll, orders, заказы" + MODEL_NOTE
    )


async def test_saved_query_address_is_decoded_when_read(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox = Toolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS)
    )
    toolbox.store.save(
        "big_one",
        {"collection": "orders", "pipeline": [{"$match": {}}]},
        "all of them",
    )
    async with _client(shop, toolbox) as client:
        listed = await client.list_resources()
        result = await client.read_resource("beanie://saved/big%5Fone")
    assert "beanie://saved/big_one" in {r.uri for r in listed.resources}
    assert json.loads(result.contents[0].text)["ok"] is True


async def test_recipe_name_is_decoded_when_read(
    shop: AsyncDatabase[Any],
) -> None:
    async with _client(shop) as client:
        result = await client.read_resource("beanie://recipe/top%5Fvalues")
    assert json.loads(result.contents[0].text)["ok"] is True
