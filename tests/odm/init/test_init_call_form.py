"""docs/odm/init.md "Choose the database": `init_beanie` takes the two data by
position (the database and the models) and everything else by name, the
connection string too. The old forms of 2.x are refused at the call."""

import pytest

from beanie import Document, init_beanie
from beanie.exceptions import InitError
from tests.support.database import dsn_with_database, scratch_database

pytestmark = pytest.mark.feature


class Note(Document):
    title: str = ""


@pytest.fixture
async def database():
    async with scratch_database("call_form") as database:
        yield database


async def test_a_flag_by_position_is_a_type_error(database):
    with pytest.raises(TypeError, match="positional arguments"):
        await init_beanie(database, [Note], True)


async def test_the_form_of_2x_with_the_models_in_the_third_place_is_a_type_error(
    database,
):
    with pytest.raises(TypeError, match="positional arguments"):
        await init_beanie(database, None, [Note])


async def test_a_connection_string_in_the_second_place_is_a_type_error_with_the_models_third(
    database,
):
    with pytest.raises(TypeError, match="positional arguments"):
        await init_beanie(None, dsn_with_database(database.name), [Note])


async def test_a_connection_string_in_the_models_place_says_to_use_the_name(
    database,
):
    with pytest.raises(InitError) as caught:
        await init_beanie(database, dsn_with_database(database.name))

    assert (
        str(caught.value) == "document_models is a text, not a list of models"
    )
    hint = str(caught.value.beanie_hint)
    assert "connection_string=" in hint
    assert "second" in hint
