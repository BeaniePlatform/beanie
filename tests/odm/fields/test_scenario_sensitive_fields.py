"""End-to-end public API story for docs/odm/sensitive.md.

Defines a Document with Sensitive[str] fields (including a unique index and a
nested model), verifies masking on repr/str/JSON dump and refusal of the mask
text, inserts and queries through MongoDB, reads back masked and reveals the
secret, confirms duplicate-key errors hide the secret value, and generates the
sensitive-fields audit report."""

import csv
import io
import json
import traceback
from typing import Annotated

import pytest
from pydantic import BaseModel, Field, ValidationError
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.fields import Indexed, Sensitive
from beanie.platform.introspection import (
    ReportFormat,
    render_report,
    sensitive_fields,
)
from tests.support.database import init

pytestmark = pytest.mark.scenario

SECRET_EMAIL = "ann.secret@example.com"
UPDATED_EMAIL = "ann.rotated@example.com"
SECRET_PIN = "9842"
SECRET_CARD = "4111-2222-3333-4444"


class CardPart(BaseModel):
    number: Sensitive[str]


class Customer(Document):
    name: str
    email: Annotated[Sensitive[str], Indexed(unique=True)]
    pin: Sensitive[str] = Field(title="PIN")
    card: CardPart


async def test_sensitive_fields_end_to_end_story():
    customer = Customer(
        name="Ann",
        email=SECRET_EMAIL,
        pin=SECRET_PIN,
        card=CardPart(number=SECRET_CARD),
    )

    assert str(customer.email) == "[redacted]"
    assert repr(customer.email) == "Sensitive('[redacted]')"
    dumped_json = customer.model_dump_json()
    assert SECRET_EMAIL not in dumped_json
    assert SECRET_PIN not in dumped_json
    assert SECRET_CARD not in dumped_json
    assert json.loads(dumped_json)["email"] == "[redacted]"

    with pytest.raises(ValidationError) as mask_caught:
        Customer.model_validate_json(dumped_json)
    assert "sensitive_mask" in str(mask_caught.value)

    async with init(Customer):
        await customer.insert()

        raw_row = await Customer.get_pymongo_collection().find_one(
            {"_id": customer.id}
        )
        assert raw_row is not None
        assert raw_row["email"] == SECRET_EMAIL
        assert raw_row["pin"] == SECRET_PIN
        assert raw_row["card"]["number"] == SECRET_CARD

        found_by_plain = await Customer.find(
            Customer.email == SECRET_EMAIL
        ).to_list()
        found_by_wrapped = await Customer.find(
            Customer.email == Sensitive[str](SECRET_EMAIL)
        ).to_list()
        assert len(found_by_plain) == 1
        assert len(found_by_wrapped) == 1

        loaded = await Customer.get(customer.id)
        assert loaded is not None
        assert str(loaded.email) == "[redacted]"
        assert loaded.email.reveal() == SECRET_EMAIL
        assert loaded.pin.reveal() == SECRET_PIN
        assert loaded.card.number.reveal() == SECRET_CARD

        with pytest.raises(DuplicateKeyError) as dup_caught:
            await Customer(
                name="Duplicate",
                email=SECRET_EMAIL,
                pin="1111",
                card=CardPart(number="5555"),
            ).insert()

        full_error = "".join(traceback.format_exception(dup_caught.value))
        assert SECRET_EMAIL not in str(dup_caught.value)
        assert SECRET_EMAIL not in repr(dup_caught.value)
        assert SECRET_EMAIL not in full_error

        await loaded.set({Customer.email: UPDATED_EMAIL})
        reloaded = await Customer.get(customer.id)
        assert reloaded is not None
        assert reloaded.email.reveal() == UPDATED_EMAIL

    report_rows = sensitive_fields([Customer])
    assert [
        (row.model, row.field, row.label, row.encrypted) for row in report_rows
    ] == [
        ("Customer", "email", "", False),
        ("Customer", "pin", "PIN", False),
        ("Customer", "card.number", "", False),
    ]
    csv_text = render_report(report_rows, ReportFormat.CSV)
    parsed = list(csv.reader(io.StringIO(csv_text)))
    assert parsed == [
        ["model", "field", "label", "encrypted"],
        ["Customer", "email", "", "no"],
        ["Customer", "pin", "PIN", "no"],
        ["Customer", "card.number", "", "no"],
    ]
    assert SECRET_EMAIL not in csv_text
    assert SECRET_PIN not in csv_text
    assert SECRET_CARD not in csv_text
