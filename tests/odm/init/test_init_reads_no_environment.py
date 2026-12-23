"""docs/odm/init.md "Choose the database": a library call does not read the
environment. A `BEANIE_*` variable does not give `init_beanie` a database."""

import pytest

from beanie import Document, init_beanie
from beanie.exceptions import InitError

pytestmark = pytest.mark.contract


class Note(Document):
    title: str = ""


async def test_the_environment_does_not_give_a_database(monkeypatch):
    monkeypatch.setenv("BEANIE_DB", "from_the_environment")
    monkeypatch.setenv("BEANIE_URI", "from_the_environment_uri")

    with pytest.raises(
        InitError, match="give either database or connection_string"
    ) as caught:
        await init_beanie(database=None, document_models=[Note])

    assert "from_the_environment" not in str(caught.value)
