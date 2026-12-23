"""The first step of a two-step write (`Selection.ids()`).

A write whose filter reaches a field of a linked document (or uses sort, skip
or limit) runs in two steps: the first reads the ids, the second writes by
those ids. A write of one document (`find_one`) limits the first step to one
id, a write of many documents reads all matching ids up to
`Settings.max_linked_ids`, exceeding that limit raises `QueryError`, and a
driver error during `Selection.ids()` attaches database and collection context.
"""

from typing import Any

import pymongo.errors
import pytest

from beanie import Document
from beanie._odm.queries.linked_write import Selection
from beanie.exceptions import BeanieError, QueryError
from beanie.fields import Link
from beanie.operators import Set
from tests.support.commands import CommandLog
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


class PetOwner(Document):
    name: str


class Pet(Document):
    name: str
    owner: Link[PetOwner]


class CappedPet(Document):
    name: str
    owner: Link[PetOwner]

    class Settings:
        max_linked_ids = 2


class TrackedItem(Document):
    code: str = "x"


def _first_step_limits(log: CommandLog, default_cap: int) -> list[Any]:
    """The `$limit` stages of aggregates that read ids, excluding the cap
    stage `$limit: max_linked_ids + 1` that stops oversized selections."""
    return [
        stage["$limit"]
        for name, command in zip(log.names, log.commands, strict=True)
        if name == "aggregate"
        for stage in command["pipeline"]
        if "$limit" in stage and stage["$limit"] != default_cap + 1
    ]


async def test_a_write_of_one_document_reads_one_id_in_the_first_step() -> (
    None
):
    log = CommandLog()
    async with scratch_database("linked_one", listeners=[log]) as database:
        await init_on(database, PetOwner, Pet)
        owner = await PetOwner(name="ann").insert()
        for name in ("rex", "tom", "kit"):
            await Pet(name=name, owner=owner).insert()
        log.clear()
        await Pet.find_one(Pet.owner.name == "ann", fetch_links=True).update(
            Set({Pet.name: "changed"})
        )
        default_cap = Pet.beanie_model.settings.max_linked_ids
        assert _first_step_limits(log, default_cap) == [1]
        assert await Pet.find(Pet.name == "changed").count() == 1


async def test_a_write_of_many_documents_reads_every_id_in_the_first_step() -> (
    None
):
    log = CommandLog()
    async with scratch_database("linked_many", listeners=[log]) as database:
        await init_on(database, PetOwner, Pet)
        owner = await PetOwner(name="ann").insert()
        for name in ("rex", "tom", "kit"):
            await Pet(name=name, owner=owner).insert()
        log.clear()
        await Pet.find(Pet.owner.name == "ann", fetch_links=True).update(
            Set({Pet.name: "changed"})
        )
        default_cap = Pet.beanie_model.settings.max_linked_ids
        assert _first_step_limits(log, default_cap) == []
        assert await Pet.find(Pet.name == "changed").count() == 3


async def test_linked_write_accepts_selection_at_exact_max_linked_ids_limit() -> (
    None
):
    async with init(PetOwner, CappedPet):
        owner = await PetOwner(name="ann").insert()
        for name in ("rex", "tom"):
            await CappedPet(name=name, owner=owner).insert()
        await CappedPet.find(
            CappedPet.owner.name == "ann", fetch_links=True
        ).update(Set({CappedPet.name: "updated_via_link"}))
        assert (
            await CappedPet.find(CappedPet.name == "updated_via_link").count()
            == 2
        )
        await (
            CappedPet.find_all()
            .sort(CappedPet.name)
            .update(Set({CappedPet.name: "updated_via_sort"}))
        )
        assert (
            await CappedPet.find(CappedPet.name == "updated_via_sort").count()
            == 2
        )


async def test_linked_write_refuses_selection_exceeding_max_linked_ids() -> (
    None
):
    async with init(PetOwner, CappedPet):
        owner = await PetOwner(name="ann").insert()
        for name in ("rex", "tom", "kit"):
            await CappedPet(name=name, owner=owner).insert()
        with pytest.raises(QueryError, match="max_linked_ids") as caught:
            await CappedPet.find(
                CappedPet.owner.name == "ann", fetch_links=True
            ).update(Set({CappedPet.name: "changed"}))
        assert "(3)" in str(caught.value)
        assert "(2)" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "max_linked_ids" in caught.value.beanie_hint
        assert await CappedPet.find(CappedPet.name == "changed").count() == 0


async def test_sorted_write_refuses_selection_exceeding_max_linked_ids() -> (
    None
):
    async with init(PetOwner, CappedPet):
        owner = await PetOwner(name="ann").insert()
        for name in ("rex", "tom", "kit"):
            await CappedPet(name=name, owner=owner).insert()
        with pytest.raises(QueryError, match="max_linked_ids") as caught:
            await (
                CappedPet.find_all()
                .sort(CappedPet.name)
                .update(Set({CappedPet.name: "changed"}))
            )
        assert "(3)" in str(caught.value)
        assert "(2)" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "max_linked_ids" in caught.value.beanie_hint
        assert await CappedPet.find(CappedPet.name == "changed").count() == 0


@pytest.mark.parametrize("through_links", [False, True])
async def test_selection_ids_driver_error_names_database_and_collection(
    through_links: bool,
) -> None:
    async with init(TrackedItem) as env:
        selection = Selection(TrackedItem.find({"$bogus": 1}), through_links)
        with pytest.raises(pymongo.errors.PyMongoError) as caught:
            await selection.ids()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert (error.database, error.collection) == (
            env.database.name,
            TrackedItem.get_pymongo_collection().name,
        )
        assert str(error) == "operation failed (code 2)"
        assert error.beanie_hint == (
            "The database or the driver refused the call. "
            "The error of the driver is in __cause__."
        )
