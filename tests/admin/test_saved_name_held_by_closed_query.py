"""Feature tests: the panel refuses a saved name held by a closed query, and a query that writes."""

from __future__ import annotations

from collections.abc import Callable
from html import unescape
from typing import Any

import pytest
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.admin._common import open_names
from beanie.platform.explore._store import ALL_COLLECTIONS, QueryStore
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Parcel(Document):
    kind: str = Field(default="box")

    class Settings:
        name = "held_parcels"


class Vault(Document):
    tag: str

    class Settings:
        name = "held_vault"


NO_VAULT = AccessRole(
    name="no_vault",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    exclude=(Name("held_vault"),),
    rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT}),
)
HELD = {"collection": "held_vault", "pipeline": [{"$limit": 1}]}
PARCELS = {"collection": "held_parcels", "pipeline": [{"$limit": 1}]}
CANNOT_USE = "the name 'held' cannot be used"


@pytest.fixture
async def own_query_on_a_closed_collection(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    await init_on(scratch_db, Parcel, Vault)
    await scratch_db["held_parcels"].insert_one({"kind": "box"})
    await scratch_db["held_vault"].insert_one({"tag": "closed-row"})
    store = QueryStore(backing=ServiceBacking(scratch_db))
    await store.asave(
        "held",
        HELD,
        "kept before the collection was closed",
        user="ann",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    client: SessionClient = await make_embedded_client(
        models=[Parcel, Vault],
        person=Principal(name="ann", user_id="ann", roles=(NO_VAULT,)),
    )
    return client


async def _kept(db: AsyncDatabase[Any]) -> dict[str, Any]:
    store = QueryStore(backing=ServiceBacking(db))
    await store.refresh(0)
    return store.get("held", user="ann", on=ALL_COLLECTIONS)


async def test_the_query_page_does_not_replace_a_query_on_a_closed_collection(
    own_query_on_a_closed_collection: SessionClient,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = own_query_on_a_closed_collection
    answer = await client.post(
        "/c/held_parcels/query/save",
        data={
            "q": '{"collection": "held_parcels", "pipeline": []}',
            "name": "held",
            "description": "",
        },
        headers=EMBEDDED_TOKEN,
    )
    assert answer.status_code == 400
    assert CANNOT_USE in unescape(answer.text)
    assert (await _kept(scratch_db))["collection"] == "held_vault"


async def test_the_analysis_page_does_not_replace_a_query_on_a_closed_collection(
    own_query_on_a_closed_collection: SessionClient,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = own_query_on_a_closed_collection
    answer = await client.post(
        "/c/held_parcels/analysis/save",
        data={"name": "held", "s": ["filter|kind|is|box"]},
        headers=EMBEDDED_TOKEN,
    )
    assert answer.status_code == 400
    assert CANNOT_USE in unescape(answer.text)
    assert (await _kept(scratch_db))["collection"] == "held_vault"


@pytest.mark.parametrize(
    "stage",
    ['{"$out": "held_vault"}', '{"$merge": {"into": "held_vault"}}'],
    ids=["out", "merge"],
)
async def test_the_query_page_does_not_save_a_query_that_writes(
    own_query_on_a_closed_collection: SessionClient, stage: str
) -> None:
    client = own_query_on_a_closed_collection
    answer = await client.post(
        "/c/held_parcels/query/save",
        data={
            "q": '{"collection": "held_parcels", "pipeline": [' + stage + "]}",
            "name": "copy",
            "description": "",
        },
        headers=EMBEDDED_TOKEN,
    )
    assert answer.status_code == 400
    assert "queries only read" in unescape(answer.text)
    page = await client.get("/c/held_parcels/query")
    assert "copy" not in page.text


async def test_without_a_data_service_a_person_may_open_no_collection() -> (
    None
):
    assert await open_names(None) == set()


@pytest.mark.parametrize(
    "target", ["held_vault", "held_nothing"], ids=["closed", "absent"]
)
async def test_an_analysis_that_joins_a_collection_the_viewer_cannot_open_is_not_saved(
    own_query_on_a_closed_collection: SessionClient, target: str
) -> None:
    client = own_query_on_a_closed_collection
    answer = await client.post(
        "/c/held_parcels/analysis/save",
        data={"name": "joined", "s": [f"join|{target}|kind|tag|left"]},
        headers=EMBEDDED_TOKEN,
    )
    assert answer.status_code == 400
    page = await client.get("/c/held_parcels/query")
    assert "joined" not in unescape(page.text)


async def test_the_panel_hides_a_shared_query_that_writes_a_closed_collection(
    own_query_on_a_closed_collection: SessionClient,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = own_query_on_a_closed_collection
    await ServiceBacking(scratch_db).save(
        "copy",
        {
            "query": {
                "collection": "held_parcels",
                "pipeline": [{"$out": "held_vault"}],
            },
            "description": "copies parcels",
            "owner": None,
            "owner_name": None,
            "orphan": False,
        },
    )
    listed = await client.get("/c/held_parcels/query")
    home = await client.get("/")
    used = await client.get("/c/held_parcels/query?use=copy")
    deleted = await client.post(
        "/c/held_parcels/query/delete",
        data={"name": "copy"},
        headers=EMBEDDED_TOKEN,
    )
    assert "copy" not in unescape(listed.text)
    assert "copy" not in unescape(home.text)
    assert "no saved query 'copy'" in unescape(used.text)
    assert "$out" not in used.text
    assert deleted.status_code == 400
    assert "no saved query" in deleted.text
