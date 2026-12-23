import pytest
from pydantic import BaseModel, Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class InvoiceRecord(Document):
    number: str
    internal_score: int = Field(default=0, exclude=True)


class AddressPart(BaseModel):
    city: str
    postal_code: str


class CustomerProfile(Document):
    name: str
    tier: str
    address: AddressPart


async def test_excluded_field_is_omitted_from_model_dump_after_read() -> None:
    async with init(InvoiceRecord):
        record = await InvoiceRecord(
            number="INV-100", internal_score=42
        ).insert()
        stored = await InvoiceRecord.get(record.id)

    assert stored is not None
    dumped = stored.model_dump()
    assert dumped["number"] == "INV-100"
    assert "internal_score" not in dumped


def test_model_dump_exclude_supports_set_and_nested_mapping() -> None:
    profile = CustomerProfile(
        name="Ada",
        tier="gold",
        address=AddressPart(city="Oslo", postal_code="0150"),
    )

    top_dumped = profile.model_dump(exclude={"tier"})
    assert "tier" not in top_dumped
    assert top_dumped["name"] == "Ada"
    assert top_dumped["address"] == {"city": "Oslo", "postal_code": "0150"}

    nested_dumped = profile.model_dump(exclude={"address": {"postal_code"}})
    assert nested_dumped["name"] == "Ada"
    assert nested_dumped["tier"] == "gold"
    assert nested_dumped["address"] == {"city": "Oslo"}
    assert "postal_code" not in nested_dumped["address"]
