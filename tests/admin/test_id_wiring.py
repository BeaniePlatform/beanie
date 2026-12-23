"""Feature tests for the id types of the models, jump lookup, reference labels, and strict id callers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from bson import Int64, ObjectId
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import InvalidIdError
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin import ActionContext, ModelAdmin
from beanie.platform.admin._common import fetch_document
from beanie.platform.admin._document_cards import label_for
from beanie.platform.admin._selection import picked_filter
from beanie.platform.admin._shell import find_by_id
from tests.support.admin import EMBEDDED_TOKEN
from tests.support.database import init_on

pytestmark = [pytest.mark.feature, pytest.mark.usefixtures("admin_models")]

HEX_ID = "507f1f77bcf86cd799439011"


class NumberedItem(Document):
    id: int
    name: str

    class Settings:
        name = "things"


class JObjsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "j_objs"


class JTextsRow(Document):
    id: str
    name: str = ""
    num: int = 0

    class Settings:
        name = "j_texts"


class LongThingsRow(Document):
    id: int
    name: str = ""

    class Settings:
        name = "long_things"


class TagsRow(Document):
    id: str
    name: str

    class Settings:
        name = "tags"


class LabelsRow(Document):
    name: str

    class Settings:
        name = "labels"


MODELS: tuple[type[Document], ...] = (
    NumberedItem,
    JObjsRow,
    JTextsRow,
    LongThingsRow,
    TagsRow,
    LabelsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


SERVICE_MODELS = {
    "j_objs": JObjsRow,
    "j_texts": JTextsRow,
    "things": NumberedItem,
    "long_things": LongThingsRow,
}


def _service(database: AsyncDatabase[Any]) -> DataService:
    return DataService(database, Policy(mode=Mode.FULL), models=SERVICE_MODELS)


async def test_the_jump_does_not_find_a_text_id_in_a_collection_of_object_ids(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["labels"].insert_one({"_id": HEX_ID, "name": "text"})
    client = await make_client()
    response = await client.get("/jump", params={"go": HEX_ID})
    assert response.status_code == 404


async def test_the_jump_finds_a_text_id_in_a_collection_whose_model_has_text_ids(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["tags"].insert_many(
        [{"_id": ObjectId(), "name": "oid"}, {"_id": HEX_ID, "name": "text"}]
    )
    client = await make_client()
    response = await client.get("/jump", params={"go": HEX_ID})
    assert response.status_code == 303
    assert response.headers["location"] == f"/c/tags/d/{HEX_ID}"


async def test_a_text_id_is_found_in_a_collection_with_text_ids(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["j_objs"].insert_one({"_id": ObjectId(), "num": 1})
    await scratch_db["j_texts"].insert_one({"_id": "tag-1", "num": 2})
    service = _service(scratch_db)
    assert await find_by_id(service, ["j_objs", "j_texts"], "tag-1") == (
        "j_texts",
        "tag-1",
    )


async def test_a_24_hex_text_id_is_found_in_a_collection_with_text_ids(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["j_objs"].insert_one({"_id": ObjectId(), "num": 1})
    await scratch_db["j_texts"].insert_one({"_id": HEX_ID, "num": 2})
    service = _service(scratch_db)
    assert await find_by_id(service, ["j_objs", "j_texts"], HEX_ID) == (
        "j_texts",
        HEX_ID,
    )


async def test_an_object_id_is_still_found_by_its_text(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["j_objs"].insert_one({"_id": ObjectId(HEX_ID), "num": 1})
    service = _service(scratch_db)
    assert await find_by_id(service, ["j_objs"], HEX_ID) == ("j_objs", HEX_ID)


async def test_a_text_that_is_no_id_anywhere_finds_nothing(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["j_objs"].insert_one({"_id": ObjectId(), "num": 1})
    service = _service(scratch_db)
    assert await find_by_id(service, ["j_objs"], "not an id") is None


async def test_a_label_is_read_for_a_reference_to_a_text_id(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["j_texts"].insert_one({"_id": "tag-1", "name": "Red"})
    service = _service(scratch_db)
    assert await label_for(service, "j_texts", "tag-1") == "Red"


async def test_a_label_is_read_for_a_reference_to_an_object_id(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["j_objs"].insert_one(
        {"_id": ObjectId(HEX_ID), "name": "Blue"}
    )
    service = _service(scratch_db)
    assert await label_for(service, "j_objs", HEX_ID) == "Blue"


async def test_a_label_for_text_that_is_no_id_is_none(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["j_objs"].insert_one(
        {"_id": ObjectId(HEX_ID), "name": "Blue"}
    )
    service = _service(scratch_db)
    assert await label_for(service, "j_objs", "nope") is None


async def test_the_id_lookup_of_a_page_reads_an_integer_id_strictly(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["things"].insert_one({"_id": 12, "name": "exact"})
    service = _service(scratch_db)
    found = await fetch_document(service, "things", "12")
    assert found is not None
    assert found["_id"] == 12
    for bad in (" 12", "+12"):
        with pytest.raises(InvalidIdError) as caught:
            await fetch_document(service, "things", bad)
        assert "is not a valid integer id" in str(caught.value)
        assert "digits" in caught.value.beanie_hint


async def test_the_ticked_ids_are_read_strictly(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["long_things"].insert_one({"_id": Int64(12), "name": "a"})
    service = _service(scratch_db)
    got = picked_filter(service, "long_things", ["12", " 12", "+12", "-3"])
    assert got == {"_id": {"$in": [12, " 12", "+12", -3]}}


async def test_the_ticked_ids_of_an_action_are_read_strictly(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, NumberedItem)
    await scratch_db["things"].insert_one({"_id": 12, "name": "exact"})
    seen: list[list[Any]] = []

    def note(context: ActionContext) -> None:
        seen.append(list(context.ids))

    class NumberedItemAdmin(ModelAdmin):
        actions = [note]

    client = await make_embedded_client(
        {}, models=[NumberedItem], registry={NumberedItem: NumberedItemAdmin}
    )
    for text, valid in (("12", True), (" 12", False), ("+12", False)):
        page = await client.post(
            "/c/things/action",
            data={"action": "note", "id": [text]},
            headers=EMBEDDED_TOKEN,
        )
        if valid:
            assert page.status_code == 200
            assert "1 document" in page.text
            done = await client.post(
                "/c/things/action/run",
                data={"action": "note", "id": [text]},
                headers=EMBEDDED_TOKEN,
            )
            assert done.status_code == 200
            assert seen == [[12]]
        else:
            assert page.status_code == 400
            assert "is not a valid integer id" in page.text
            assert "Tick at least" not in page.text
