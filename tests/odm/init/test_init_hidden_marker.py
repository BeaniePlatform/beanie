"""docs/odm/init.md "Checks of your models" and docs/odm/best-practices.md
"The `hidden` marker": `json_schema_extra={"hidden": True}` does not hide
anything, so `init_beanie` refuses it and names `Field(exclude=True)`;
`ignore_hidden_marker=True` leaves the key alone as a plain schema extra."""

import pytest
from pydantic import Field

from beanie import Document, init_beanie
from beanie.exceptions import ModelError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Account(Document):
    token: str = Field("", json_schema_extra={"hidden": True})


@pytest.fixture
async def database():
    async with scratch_database("hidden") as database:
        yield database


async def test_the_marker_is_refused_with_the_field_that_hides_a_value(
    database,
):
    with pytest.raises(ModelError) as caught:
        await init_beanie(database=database, document_models=[Account])

    assert str(caught.value).startswith(
        "Account.token has json_schema_extra={'hidden': True}."
    )
    assert "ignore_hidden_marker=True" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Use Field(exclude=True) to keep the field out of a dump."
    )


async def test_ignoring_the_marker_keeps_it_as_a_plain_schema_key(database):
    await init_beanie(
        database=database,
        document_models=[Account],
        ignore_hidden_marker=True,
    )

    assert Account.model_json_schema()["properties"]["token"] == {
        "default": "",
        "hidden": True,
        "title": "Token",
        "type": "string",
    }
