"""A model that judges a document differently for stored data than for new
data: the panel checks the new document as stored data, and the write checks
it as new data. The panel must say what the model refused, not fail."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationInfo, field_validator
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._odm.fields.stored_context import is_stored_row
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class Gate(Document):
    code: str = ""

    class Settings:
        name = "gates"

    @field_validator("code")
    @classmethod
    def only_from_the_database(cls, value: str, info: ValidationInfo) -> str:
        if not is_stored_row(info.context):
            raise ValueError("a new code is made by the server")
        return value


async def test_a_new_document_that_only_the_stored_form_accepts_is_refused_by_name(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await init_on(scratch_db, Gate)
    await scratch_db["gates"].insert_one({"code": "seed"})
    client = await make_client(models=[Gate])
    response = await client.post(
        "/c/gates/new/save",
        data={"mode": "json", "document": '{"code": "abc"}'},
        headers=TOKEN,
    )
    assert response.status_code == 400, response.text[:300]
    assert "a new code is made by the server" in response.text
    assert await scratch_db["gates"].count_documents({}) == 1
