"""Feature tests: a write by object names a field the model does not declare,
unless the model keeps extra fields."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from pydantic import ConfigDict, Field

from beanie import Document
from beanie._modes import Mode
from beanie._odm.utils.declared_fields import undeclared_names
from beanie.exceptions import PolicyError
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Strict(Document):
    name: str = ""

    class Settings:
        name = "stricts"


class Loose(Document):
    model_config = ConfigDict(extra="allow")
    name: str = ""

    class Settings:
        name = "looses"


@pytest.fixture
async def service() -> AsyncIterator[DataService]:
    async with scratch_database("acc_undeclared") as db:
        await init_on(db, Strict, Loose)
        yield DataService(
            db,
            Policy(mode=Mode.NO_DELETE),
            models={"stricts": Strict, "looses": Loose},
        )


async def test_an_undeclared_field_is_refused_and_named(
    service: DataService,
) -> None:
    with pytest.raises(PolicyError) as refused:
        await service.insert("stricts", [{"name": "a", "colour": "red"}])
    assert "colour" in refused.value.message


async def test_a_model_that_keeps_extra_fields_takes_them(
    service: DataService,
) -> None:
    result = await service.insert("looses", [{"name": "a", "colour": "red"}])
    assert result.affected == 1
    stored = await service.database["looses"].find_one({"name": "a"})
    assert stored is not None
    assert stored["colour"] == "red"


class Named(Document):
    label: str = Field("", alias="lbl")

    class Settings:
        name = "nameds"


async def test_a_field_is_known_by_its_alias(service: DataService) -> None:
    await init_on(service.database, Named)
    service.models["nameds"] = Named
    result = await service.insert("nameds", [{"lbl": "x"}])
    assert result.affected == 1


def test_a_model_that_keeps_extra_fields_has_none_undeclared() -> None:
    assert undeclared_names(Loose, ["name", "colour"]) == []
    assert undeclared_names(Strict, ["name", "colour"]) == ["colour"]
