"""docs/odm/init.md "Choose the models": `document_models` names the classes to
set up. An empty list names none, so the call refuses it with the hint of
`add_database` instead of setting up nothing and failing at the first use."""

import pytest

from beanie import init_beanie
from beanie.exceptions import InitError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


async def test_an_empty_list_of_models_is_refused_with_a_hint():
    async with scratch_database("empty") as database:
        with pytest.raises(InitError) as caught:
            await init_beanie(database=database, document_models=[])

    assert str(caught.value) == "document_models must name at least one class"
    assert caught.value.beanie_hint == (
        "Pass the classes the database is for: "
        "init_beanie(db, document_models=[Product, Order])."
    )
