"""Scenario tests for core data types, Decimal128, datetimes, enums,
keep_nulls, and excluded fields (odm-core.md ODM-21, ODM-22, ODM-23, ODM-24,
ODM-25, ODM-34)."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Any
from uuid import UUID, uuid4

import pytest
from bson import Decimal128, ObjectId
from pydantic import BaseModel, Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Ledger(Document):
    id: UUID = Field(default_factory=uuid4)
    balance: Decimal

    class Settings:
        use_state_management = True


class Event(Document):
    label: str
    ts_utc: datetime
    ts_offset: datetime
    ts_naive: datetime


class JobStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    DONE = "done"


class JobPriority(IntEnum):
    LOW = 1
    HIGH = 5
    CRITICAL = 10


class PayloadPart(BaseModel):
    region: str
    retries: int


class Job(Document):
    correlation_id: UUID
    status: JobStatus
    priority: JobPriority
    tags: list[str]
    meta: dict[str, Any]
    payload: PayloadPart


class StepPart(BaseModel):
    note: str | None = None


class Profile(Document):
    nick: str | None = None
    step: StepPart

    class Settings:
        keep_nulls = False


class ProfileKept(Document):
    nick: str | None = None


class InvoiceRecord(Document):
    number: str
    internal_score: int = Field(default=0, exclude=True)


async def test_uuid_default_factory_and_high_precision_decimal_state_changes():
    initial_balance = Decimal("1234567890.123456789012345678")
    tiny_delta = Decimal("0.000000000000000001")
    expected_updated = initial_balance + tiny_delta

    async with init(Ledger):
        entry = await Ledger(balance=initial_balance).insert()
        assert isinstance(entry.id, UUID)

        raw_row = await Ledger.find_one(Ledger.id == entry.id).raw()
        assert raw_row is not None
        assert isinstance(raw_row["balance"], Decimal128)
        assert raw_row["balance"].to_decimal() == initial_balance

        matched = await Ledger.find(Ledger.balance > Decimal("1000")).to_list()
        assert [row.id for row in matched] == [entry.id]

        entry.balance = expected_updated
        assert entry.beanie_state.is_changed is True
        await entry.save_changes()

        reloaded = await Ledger.get(entry.id)
        assert reloaded is not None
        assert type(reloaded.id) is UUID
        assert reloaded.id == entry.id
        assert type(reloaded.balance) is Decimal
        assert reloaded.balance == expected_updated


async def test_datetime_tz_aware_offset_and_naive_round_trip_and_range_queries():
    tz_plus_two = timezone(timedelta(hours=2))
    ts_utc = datetime(2026, 7, 15, 10, 30, 45, 123000, tzinfo=UTC)
    ts_offset = datetime(2026, 7, 15, 12, 30, 45, 456000, tzinfo=tz_plus_two)
    ts_naive = datetime(2026, 7, 15, 8, 15, 0, 789000)

    async with init(Event):
        event = await Event(
            label="deploy",
            ts_utc=ts_utc,
            ts_offset=ts_offset,
            ts_naive=ts_naive,
        ).insert()

        loaded = await Event.get(event.id)
        assert loaded is not None

        loaded_utc = (
            loaded.ts_utc.replace(tzinfo=UTC)
            if loaded.ts_utc.tzinfo is None
            else loaded.ts_utc
        )
        loaded_offset = (
            loaded.ts_offset.replace(tzinfo=UTC)
            if loaded.ts_offset.tzinfo is None
            else loaded.ts_offset
        )
        assert loaded_utc == ts_utc
        assert loaded_offset == ts_offset.astimezone(UTC)
        assert loaded.ts_naive == ts_naive

        by_utc_range = await Event.find(
            Event.ts_utc >= ts_utc - timedelta(seconds=1),
            Event.ts_utc <= ts_utc + timedelta(seconds=1),
        ).to_list()
        assert [row.id for row in by_utc_range] == [event.id]

        by_naive_range = await Event.find(
            Event.ts_naive <= ts_naive + timedelta(seconds=1)
        ).to_list()
        assert [row.id for row in by_naive_range] == [event.id]


async def test_stdlib_uuid_enums_collections_and_nested_model_round_trip():
    correlation = uuid4()
    async with init(Job):
        job = await Job(
            correlation_id=correlation,
            status=JobStatus.ACTIVE,
            priority=JobPriority.CRITICAL,
            tags=["etl", "nightly"],
            meta={"attempt": 2, "source": "s3"},
            payload=PayloadPart(region="eu-west", retries=3),
        ).insert()

        by_uuid = await Job.find_one(Job.correlation_id == correlation)
        assert by_uuid is not None
        assert by_uuid.id == job.id

        by_enum = await Job.find(
            Job.status == JobStatus.ACTIVE,
            Job.priority >= JobPriority.HIGH,
            Job.payload.region == "eu-west",
        ).to_list()
        assert [row.id for row in by_enum] == [job.id]

        reloaded = await Job.get(job.id)
        assert reloaded is not None
        assert type(reloaded.correlation_id) is UUID
        assert reloaded.correlation_id == correlation
        assert type(reloaded.status) is JobStatus
        assert reloaded.status is JobStatus.ACTIVE
        assert type(reloaded.priority) is JobPriority
        assert reloaded.priority is JobPriority.CRITICAL
        assert reloaded.tags == ["etl", "nightly"]
        assert reloaded.meta == {"attempt": 2, "source": "s3"}
        assert type(reloaded.payload) is PayloadPart
        assert reloaded.payload == PayloadPart(region="eu-west", retries=3)


async def test_keep_nulls_false_omits_cleared_top_level_and_nested_fields():
    async with init(Profile):
        profile = await Profile(
            nick="alice", step=StepPart(note="started")
        ).insert()

        profile.nick = None
        profile.step.note = None
        await profile.save()

        raw_row = await Profile.find_one(Profile.id == profile.id).raw()
        assert raw_row is not None
        assert "nick" not in raw_row
        assert "note" not in raw_row["step"]

        reloaded = await Profile.get(profile.id)
        assert reloaded is not None
        assert reloaded.nick is None
        assert reloaded.step.note is None


async def test_keep_nulls_true_stores_null_and_loads_missing_optional_key():
    async with init(ProfileKept):
        profile = await ProfileKept(nick="ann").insert()
        profile.nick = None
        await profile.save()

        raw_row = await ProfileKept.find_one(
            ProfileKept.id == profile.id
        ).raw()
        assert raw_row is not None
        assert "nick" in raw_row
        assert raw_row["nick"] is None

        missing_key_id = ObjectId()
        await ProfileKept.get_pymongo_collection().insert_one(
            {"_id": missing_key_id}
        )
        loaded_missing = await ProfileKept.get(missing_key_id)
        assert loaded_missing is not None
        assert loaded_missing.nick is None


async def test_excluded_field_is_not_stored_or_dumped_and_reloads_default():
    async with init(InvoiceRecord):
        invoice = await InvoiceRecord(
            number="INV-1", internal_score=42
        ).insert()

        raw_row = await InvoiceRecord.find_one(
            InvoiceRecord.id == invoice.id
        ).raw()
        assert raw_row is not None
        assert "internal_score" not in raw_row
        assert raw_row["number"] == "INV-1"

        reloaded = await InvoiceRecord.get(invoice.id)
        assert reloaded is not None
        assert reloaded.number == "INV-1"
        assert reloaded.internal_score == 0
        assert "internal_score" not in reloaded.model_dump()
