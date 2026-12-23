"""Feature tests for server-side $jsonSchema enforcement: aliases, links,
extra policies, inheritance families, flag enums, update/replace/bulk write
operators, pre-existing rows under moderate validation, computed fields,
converting validators, numeric type boundaries, and service keys."""

import enum
import pathlib
from collections.abc import Mapping, Sequence
from typing import Any, NewType

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    computed_field,
    field_validator,
)
from pymongo.errors import BulkWriteError, WriteError

from beanie import Document
from beanie._odm.utils.init.schema import collection_validator
from beanie.exceptions import BeanieError, StoredDataError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature

AccountId = NewType("AccountId", int)


class PermissionFlag(enum.IntFlag):
    READ = 1
    WRITE = 2


class WideFlag(enum.IntFlag):
    LOW = 1
    HIGH = 2**40


class RecursiveNodePart(BaseModel):
    child: "RecursiveNodePart | None" = None
    depth: int = 0


RecursiveNodePart.model_rebuild()


class AliasedMetric(Document):
    value: int = Field(alias="val")


class StrictRecord(Document):
    model_config = ConfigDict(extra="forbid")
    total: int = 0


class TargetRecord(Document):
    total: int = 0


class PointerRecord(Document):
    target: Link[TargetRecord]


class CounterRecord(Document):
    total: int = 0
    ratio: float = 0.0
    tag: str = "default"


class BaseAnimal(Document):
    species: str = "animal"

    class Settings:
        is_root = True


class DogAnimal(BaseAnimal):
    barks_count: int = 0


class FlaggedAccount(Document):
    permissions: PermissionFlag = PermissionFlag.READ


class WideFlaggedAccount(Document):
    permissions: WideFlag = WideFlag.LOW


class RequiredPair(Document):
    amount: int
    label: str = "default"


class ComputedRecord(Document):
    amount: int = 1

    @computed_field
    @property
    def doubled(self) -> int:
        return self.amount * 2


class ConvertingRecord(Document):
    total: int

    @field_validator("total", mode="before")
    @classmethod
    def coerce_int(cls, raw: Any) -> int:
        return int(raw)


class OpenExtraRecord(Document):
    model_config = ConfigDict(extra="allow")
    total: int = 0


class SoftTrackedRecord(Document):
    total: int = 0

    class Settings:
        use_revision = True
        use_soft_delete = True


class RecursiveTreeRecord(Document):
    tree: RecursiveNodePart


class SecretFieldRecord(Document):
    path_value: pathlib.Path = pathlib.Path("/a")
    url_value: HttpUrl = HttpUrl("https://example.com/x")
    account_id: AccountId = AccountId(3)
    mapping_value: Mapping[str, int] = {"key": 1}
    sequence_value: Sequence[int] = (1,)
    secret_value: SecretStr = SecretStr("hidden")


async def _write_error_code(coroutine: Any) -> int | None:
    try:
        await coroutine
    except WriteError as error:
        return error.code
    return None


async def _assert_validator_installed(
    database: Any, model: type[Document]
) -> None:
    listed = [
        entry
        async for entry in await database.list_collections(
            filter={"name": model.beanie_model.collection_name}
        )
    ]
    assert listed
    validator = listed[0].get("options", {}).get("validator")
    assert validator is not None
    assert "$jsonSchema" in validator


async def test_alias_is_stored_name_and_python_name_is_refused() -> None:
    async with init(AliasedMetric, manage_schema=True):
        await AliasedMetric(val=3).insert()
        collection = AliasedMetric.get_pymongo_collection()
        assert (
            await _write_error_code(collection.insert_one({"val": "x"})) == 121
        )
        assert (
            await _write_error_code(collection.insert_one({"value": 1})) == 121
        )


async def test_extra_forbid_is_not_enforced_by_schema() -> None:
    async with init(StrictRecord, manage_schema=True) as env:
        await _assert_validator_installed(env.database, StrictRecord)
        collection = StrictRecord.get_pymongo_collection()
        inserted = await collection.insert_one({"total": 1, "unexpected": 2})
        found = await StrictRecord.get(inserted.inserted_id)
        assert found is not None
        assert found.total == 1
        assert (
            await _write_error_code(collection.insert_one({"total": "wrong"}))
            == 121
        )


async def test_link_saves_and_fetches_under_schema() -> None:
    async with init(TargetRecord, PointerRecord, manage_schema=True) as env:
        await _assert_validator_installed(env.database, PointerRecord)
        target = await TargetRecord(total=1).insert()
        pointer = await PointerRecord(target=target).insert()
        found = await PointerRecord.get(pointer.id, fetch_links=True)
        assert found is not None
        assert isinstance(found.target, TargetRecord)
        assert found.target.total == 1
        assert (
            await _write_error_code(
                PointerRecord.get_pymongo_collection().insert_one(
                    {"target": "not-a-reference"}
                )
            )
            == 121
        )


async def test_beanie_update_operator_with_wrong_type_is_refused() -> None:
    async with init(CounterRecord, manage_schema=True):
        await CounterRecord(total=1).insert()
        with pytest.raises(BeanieError) as caught:
            await CounterRecord.find_one().update({"$set": {"total": "wrong"}})
        assert "121" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "__cause__" in caught.value.beanie_hint
        assert isinstance(caught.value.__cause__, WriteError)
        assert caught.value.__cause__.code == 121
        found = await CounterRecord.find_one()
        assert found is not None
        assert found.total == 1


async def test_inc_and_upsert_pass_the_schema() -> None:
    async with init(CounterRecord, manage_schema=True):
        await CounterRecord(total=1).insert()
        await CounterRecord.find_one().update({"$inc": {"total": 2}})
        updated = await CounterRecord.find_one()
        assert updated is not None
        assert updated.total == 3

        await CounterRecord.find_one(CounterRecord.tag == "new").upsert(
            {"$set": {"total": 7}},
            on_insert=CounterRecord(total=7, tag="new"),
        )
        upserted = await CounterRecord.find_one(CounterRecord.tag == "new")
        assert upserted is not None
        assert upserted.total == 7


async def test_inheritance_family_enforces_any_of_schemas() -> None:
    async with init(BaseAnimal, DogAnimal, manage_schema=True):
        await DogAnimal(barks_count=2).insert()
        await BaseAnimal().insert()
        assert await BaseAnimal.find_all(with_children=True).count() == 2

        code = await _write_error_code(
            BaseAnimal.get_pymongo_collection().insert_one(
                {"_class_id": "DogAnimal", "barks_count": "loud", "species": 5}
            )
        )
        assert code == 121


async def test_flag_enum_saves_combination_and_refuses_string() -> None:
    async with init(FlaggedAccount, manage_schema=True):
        await FlaggedAccount(
            permissions=PermissionFlag.READ | PermissionFlag.WRITE
        ).insert()
        found = await FlaggedAccount.find_one()
        assert found is not None
        assert found.permissions == PermissionFlag.READ | PermissionFlag.WRITE

        code = await _write_error_code(
            FlaggedAccount.get_pymongo_collection().insert_one(
                {"permissions": "read"}
            )
        )
        assert code == 121


async def test_wide_flag_enum_over_32_bits_saves_and_reads_back() -> None:
    async with init(WideFlaggedAccount, manage_schema=True) as env:
        await _assert_validator_installed(env.database, WideFlaggedAccount)
        saved = await WideFlaggedAccount(
            permissions=WideFlag.LOW | WideFlag.HIGH
        ).insert()
        found = await WideFlaggedAccount.get(saved.id)
        assert found is not None
        assert found.permissions == WideFlag.LOW | WideFlag.HIGH
        assert (
            await _write_error_code(
                WideFlaggedAccount.get_pymongo_collection().insert_one(
                    {"permissions": "not-a-number"}
                )
            )
            == 121
        )


@pytest.mark.parametrize(
    "model",
    [RecursiveTreeRecord, SecretFieldRecord],
    ids=["recursive", "SecretStr"],
)
async def test_untranslatable_models_get_no_validator_and_insert_freely(
    model: type[Document],
) -> None:
    async with init(model, manage_schema=True) as env:
        listed = [
            entry
            async for entry in await env.database.list_collections(
                filter={"name": model.beanie_model.collection_name}
            )
        ]
        assert not (listed and listed[0].get("options", {}).get("validator"))
        if model is RecursiveTreeRecord:
            await RecursiveTreeRecord(
                tree=RecursiveNodePart(child=RecursiveNodePart(depth=1))
            ).insert()
        else:
            await SecretFieldRecord().insert()
        assert await model.get_pymongo_collection().count_documents({}) == 1


async def test_update_operators_writing_wrong_type_are_refused() -> None:
    async with init(CounterRecord, manage_schema=True):
        collection = CounterRecord.get_pymongo_collection()
        row = await collection.insert_one({"total": 5})
        ident = {"_id": row.inserted_id}

        assert (
            await _write_error_code(
                collection.update_one(
                    {"total": -1},
                    {"$setOnInsert": {"total": "wrong"}},
                    upsert=True,
                )
            )
            == 121
        )
        assert (
            await _write_error_code(
                collection.update_one(ident, [{"$set": {"total": "wrong"}}])
            )
            == 121
        )
        assert (
            await _write_error_code(
                collection.update_many({}, {"$set": {"ratio": "wrong"}})
            )
            == 121
        )
        assert (
            await _write_error_code(
                collection.update_one(ident, {"$inc": {"total": 0.5}})
            )
            == 121
        )
        assert (
            await _write_error_code(
                collection.update_one(ident, {"$set": {"total": None}})
            )
            == 121
        )


async def test_operators_removing_required_field_are_refused() -> None:
    async with init(RequiredPair, manage_schema=True):
        row = await RequiredPair(amount=1).insert()
        collection = RequiredPair.get_pymongo_collection()
        ident = {"_id": row.id}

        assert (
            await _write_error_code(
                collection.update_one(ident, {"$unset": {"amount": ""}})
            )
            == 121
        )
        assert (
            await _write_error_code(
                collection.update_one(ident, {"$rename": {"amount": "other"}})
            )
            == 121
        )
        assert (
            await _write_error_code(
                collection.replace_one(ident, {"label": "replaced"})
            )
            == 121
        )


@pytest.mark.parametrize("ordered", [True, False])
async def test_bulk_insert_stops_or_continues_at_invalid_row(
    ordered: bool,
) -> None:
    async with init(CounterRecord, manage_schema=True):
        collection = CounterRecord.get_pymongo_collection()
        with pytest.raises(BulkWriteError) as caught:
            await collection.insert_many(
                [{"total": 1}, {"total": "wrong"}, {"total": 3}],
                ordered=ordered,
            )
        write_errors = caught.value.details.get("writeErrors", [])
        assert len(write_errors) == 1
        assert write_errors[0]["code"] == 121
        expected_count = 1 if ordered else 2
        assert await collection.count_documents({}) == expected_count


async def test_preexisting_invalid_row_is_left_alone_under_moderate_level() -> (
    None
):
    async with init(RequiredPair, manage_schema=True) as env:
        collection = RequiredPair.get_pymongo_collection()
        collection_name = RequiredPair.beanie_model.collection_name
        await env.database.command(
            {"collMod": collection_name, "validator": {}}
        )
        old_row = await collection.insert_one({"label": "legacy"})
        await env.database.command(
            {
                "collMod": collection_name,
                "validator": collection_validator([RequiredPair]),
                "validationLevel": "moderate",
                "validationAction": "error",
            }
        )
        await collection.update_one(
            {"_id": old_row.inserted_id}, {"$set": {"label": "updated"}}
        )
        with pytest.raises(StoredDataError) as caught:
            await RequiredPair.get(old_row.inserted_id)
        message = str(caught.value)
        assert "RequiredPair" in message
        assert "amount" in message
        assert caught.value.beanie_hint is not None
        assert "migrate" in caught.value.beanie_hint

        assert (
            await _write_error_code(collection.insert_one({"label": "new"}))
            == 121
        )


async def test_computed_field_is_not_stored_and_passes_schema() -> None:
    async with init(ComputedRecord, manage_schema=True) as env:
        await _assert_validator_installed(env.database, ComputedRecord)
        row = await ComputedRecord(amount=3).insert()
        collection = ComputedRecord.get_pymongo_collection()
        raw = await collection.find_one({"_id": row.id})
        assert raw is not None
        assert "doubled" not in raw
        assert (
            await _write_error_code(collection.insert_one({"amount": "wrong"}))
            == 121
        )


async def test_converting_validator_runs_only_in_model_not_database() -> None:
    async with init(ConvertingRecord, manage_schema=True):
        await ConvertingRecord.model_validate({"total": "5"}).insert()
        collection = ConvertingRecord.get_pymongo_collection()
        assert (
            await _write_error_code(collection.insert_one({"total": "5"}))
            == 121
        )


async def test_extra_allow_accepts_unknown_keys_both_ways() -> None:
    async with init(OpenExtraRecord, manage_schema=True) as env:
        await _assert_validator_installed(env.database, OpenExtraRecord)
        await OpenExtraRecord(total=1, bonus=[1]).insert()
        collection = OpenExtraRecord.get_pymongo_collection()
        assert (
            await _write_error_code(
                collection.insert_one({"total": 1, "bonus": "extra"})
            )
            is None
        )
        assert (
            await _write_error_code(collection.insert_one({"total": "wrong"}))
            == 121
        )


async def test_double_for_int_is_refused_and_int_for_float_is_accepted() -> (
    None
):
    async with init(CounterRecord, manage_schema=True):
        collection = CounterRecord.get_pymongo_collection()
        assert (
            await _write_error_code(collection.insert_one({"total": 5.0}))
            == 121
        )
        assert (
            await _write_error_code(collection.insert_one({"ratio": 1}))
            is None
        )


async def test_revision_and_soft_delete_service_keys_pass_schema() -> None:
    async with init(SoftTrackedRecord, manage_schema=True) as env:
        await _assert_validator_installed(env.database, SoftTrackedRecord)
        row = await SoftTrackedRecord(total=1).insert()
        row.total = 2
        await row.save()
        await row.delete()
        collection = SoftTrackedRecord.get_pymongo_collection()
        assert await collection.count_documents({}) == 1
        assert (
            await _write_error_code(collection.insert_one({"total": "wrong"}))
            == 121
        )
