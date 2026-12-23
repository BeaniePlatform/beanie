"""The panel shows only the collections that have a model; the statistics page
of a modeled collection still reads a random sample of its documents."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.admin import AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Mug(Document):
    colour: str

    class Settings:
        name = "uma_mugs"


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await init_on(scratch_db, Mug, skip_indexes=True)
    await scratch_db["uma_mugs"].insert_many(
        [{"colour": f"c{i % 3}"} for i in range(30)]
    )
    await scratch_db["uma_tmp_import"].insert_one({"colour": "red"})
    return await make_client(models=[Mug])


async def test_the_overview_lists_the_modeled_collection_only(
    client: AdminClient,
) -> None:
    page = (await client.get("/")).text
    assert "uma_mugs" in page
    assert "uma_tmp_import" not in page


async def test_an_unmodeled_collection_has_no_page(
    client: AdminClient,
) -> None:
    for path in ("/c/uma_tmp_import", "/c/uma_tmp_import/schema"):
        answer = await client.get(path)
        assert answer.status_code in (403, 404), path
        assert "red" not in answer.text


async def test_an_unmodeled_and_a_missing_name_get_the_same_hinted_page(
    client: AdminClient,
) -> None:
    unmodeled = await client.get("/c/uma_tmp_import")
    missing = await client.get("/c/uma_missing")
    assert unmodeled.status_code == missing.status_code == 404
    assert "--models" in unmodeled.text
    assert "beanie generate models" in unmodeled.text
    assert unmodeled.text.replace(
        "uma_tmp_import", "X"
    ) == missing.text.replace("uma_missing", "X")


async def test_the_schema_page_has_no_sample_controls(
    client: AdminClient,
) -> None:
    page = (await client.get("/c/uma_mugs/schema")).text
    assert "colour" in page
    assert "from-data" not in page
    assert 'name="strategy"' not in page


async def test_the_field_statistics_page_still_reads_a_sample(
    client: AdminClient,
) -> None:
    page = (await client.get("/c/uma_mugs/stats?field=colour")).text
    assert "30 of 30 documents have it" in page
    assert "c1" in page
