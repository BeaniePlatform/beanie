"""The ids an action is given are read through the id type the model declares, for every kind of id."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID, uuid4

import pytest
from bson import Binary, ObjectId
from pydantic import Field, GetCoreSchemaHandler, ValidationError
from pydantic_core import core_schema
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._codec.ids import id_adapter
from beanie.exceptions import InvalidIdError
from beanie.fields import PydanticObjectId
from beanie.platform.admin import ActionContext, ModelAdmin
from beanie.platform.admin._action_pages import hydrate_ids
from tests.support.admin import EMBEDDED_TOKEN
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Serial(str):
    """An id type of its own: a text that the model hands back as `Serial`."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(
            cls, core_schema.str_schema()
        )


class ByUuid(Document):
    id: UUID = Field(default_factory=uuid4)
    name: str
    marked: bool = False

    class Settings:
        name = "by_uuid"


class ByObjectId(Document):
    id: PydanticObjectId = Field(default_factory=PydanticObjectId)
    name: str
    marked: bool = False

    class Settings:
        name = "by_object_id"


class ByInt(Document):
    id: int
    name: str
    marked: bool = False

    class Settings:
        name = "by_int"


class ByText(Document):
    id: str
    name: str
    marked: bool = False

    class Settings:
        name = "by_text"


class ByDecimal(Document):
    id: Decimal
    name: str
    marked: bool = False

    class Settings:
        name = "by_decimal"


class BySerial(Document):
    id: Serial
    name: str
    marked: bool = False

    class Settings:
        name = "by_serial"


class ByPositive(Document):
    id: Annotated[int, Field(gt=0)]
    name: str
    marked: bool = False

    class Settings:
        name = "by_positive"


FIRST: dict[type[Document], Any] = {
    ByUuid: UUID("0a0b0c0d-0000-4000-8000-000000000001"),
    ByObjectId: ObjectId("507f1f77bcf86cd799439011"),
    ByInt: 12,
    ByText: "alpha",
    ByDecimal: Decimal("1.5"),
    BySerial: Serial("SN-1"),
}
SECOND: dict[type[Document], Any] = {
    ByUuid: UUID("0a0b0c0d-0000-4000-8000-000000000002"),
    ByObjectId: ObjectId("507f1f77bcf86cd799439012"),
    ByInt: 13,
    ByText: "beta",
    ByDecimal: Decimal("2.5"),
    BySerial: Serial("SN-2"),
}


def _collection(model: type[Document]) -> str:
    name = model.beanie_model.collection_name
    assert name is not None
    return name


@pytest.mark.parametrize("model", list(FIRST), ids=lambda m: m.__name__)
async def test_an_action_gets_the_ids_in_the_type_the_model_declares(
    model: type[Document],
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, model, skip_indexes=True)
    await model.model_validate({"id": FIRST[model], "name": "one"}).insert()
    await model.model_validate({"id": SECOND[model], "name": "two"}).insert()
    seen: list[list[Any]] = []

    async def mark(context: ActionContext) -> None:
        seen.append(list(context.ids))
        await context.model.find({"_id": {"$in": context.ids}}).update(
            {"$set": {"marked": True}}
        )

    class Admin(ModelAdmin):
        actions = [mark]

    client = await make_embedded_client(
        {}, models=[model], registry={model: Admin}
    )
    collection = _collection(model)
    page = await client.post(
        f"/c/{collection}/action/run",
        data={"action": "mark", "id": [str(FIRST[model])]},
        headers=EMBEDDED_TOKEN,
    )
    assert page.status_code == 200, page.text[:300]
    assert seen == [[FIRST[model]]]
    assert isinstance(seen[0][0], type(FIRST[model]))
    marked = {
        row["name"]: row["marked"]
        async for row in scratch_db[collection].find({})
    }
    assert marked == {"one": True, "two": False}


async def test_a_stored_id_the_declared_type_refuses_stops_the_action(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, ByPositive, skip_indexes=True)
    await scratch_db["by_positive"].insert_one(
        {"_id": -5, "name": "bad", "marked": False}
    )
    ran: list[Any] = []

    def mark(context: ActionContext) -> None:
        ran.append(context.ids)

    class Admin(ModelAdmin):
        actions = [mark]

    client = await make_embedded_client(
        {}, models=[ByPositive], registry={ByPositive: Admin}
    )
    page = await client.post(
        "/c/by_positive/action/run",
        data={"action": "mark", "id": ["-5"]},
        headers=EMBEDDED_TOKEN,
    )
    assert page.status_code == 400
    assert "The selection cannot be used" in page.text
    assert "-5 is not a valid ByPositive id" in page.text
    assert "greater than 0" in page.text
    assert ran == []


@pytest.mark.parametrize(
    "model", [ByUuid, ByDecimal, ByObjectId], ids=lambda m: m.__name__
)
async def test_the_guarded_service_takes_the_typed_ids_back(
    model: type[Document],
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, model, skip_indexes=True)
    await model.model_validate({"id": FIRST[model], "name": "one"}).insert()
    await model.model_validate({"id": SECOND[model], "name": "two"}).insert()

    async def mark(context: ActionContext) -> str:
        result = await context.service.update(
            context.collection,
            {"_id": {"$in": context.ids}},
            {"$set": {"marked": True}},
            many=True,
        )
        return f"{result.affected} marked"

    class Admin(ModelAdmin):
        actions = [mark]

    client = await make_embedded_client(
        {}, models=[model], registry={model: Admin}
    )
    collection = _collection(model)
    page = await client.post(
        f"/c/{collection}/action/run",
        data={"action": "mark", "id": [str(FIRST[model])]},
        headers=EMBEDDED_TOKEN,
    )
    assert page.status_code == 200, page.text[:300]
    assert "1 marked" in page.text
    marked = {
        row["name"]: row["marked"]
        async for row in scratch_db[collection].find({})
    }
    assert marked == {"one": True, "two": False}


class ByOptionalUuid(Document):
    id: UUID | None = None
    name: str = ""

    class Settings:
        name = "by_optional_uuid"


def test_a_refused_stored_id_keeps_the_pydantic_error_as_its_cause() -> None:
    with pytest.raises(InvalidIdError) as caught:
        hydrate_ids(ByPositive, [-5])
    assert isinstance(caught.value.__cause__, ValidationError)
    assert "greater than 0" in str(caught.value.beanie_hint)


def test_an_optional_id_reads_the_stored_value_in_its_type() -> None:
    stored = UUID("0a0b0c0d-0000-4000-8000-000000000003")
    assert hydrate_ids(ByOptionalUuid, [Binary.from_uuid(stored)]) == [stored]


def test_the_id_adapter_is_built_once_per_model() -> None:
    assert id_adapter(ByInt) is id_adapter(ByInt)
    assert id_adapter(ByInt) is not id_adapter(ByText)
