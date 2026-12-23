"""Error-text redaction and duplicate-key scrubbing for Sensitive fields.

A validation error on a Sensitive field never echoes the secret input in str,
repr, JSON, or errors(): it reports error kinds with input_value=[redacted]
and input_type=str across constructors, nested models, containers,
JSON input, strict mode, assignment, subclasses, and bad database rows.

A duplicate key error on a unique index of a Sensitive field scrubs the secret
value from the error text, details, __cause__, and formatted traceback while
keeping the collection name, index name, and duplicate-key error codes. A
duplicate key on a non-sensitive field keeps the driver error in __cause__."""

import json
import re
import traceback
from typing import Annotated, Any

import pymongo
import pytest
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
)
from pymongo.errors import BulkWriteError, DuplicateKeyError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import StoredDataError
from beanie.fields import Sensitive
from tests.support.database import init
from tests.support.process import REPOSITORY, run_python

pytestmark = pytest.mark.feature

SECRET = "secret-xyz-not-an-int"
SECRET_TOKEN = "secret-token-value"
DUP_SECRET = "secret-unique-code"
SENSITIVE_DOC_PAGE = REPOSITORY / "docs" / "odm" / "sensitive.md"


class PinEntry(BaseModel):
    pin: Sensitive[int]


class StrictPinEntry(BaseModel):
    model_config = ConfigDict(strict=True)
    pin: Sensitive[int]


class AssignedPinEntry(BaseModel):
    model_config = ConfigDict(validate_assignment=True)
    pin: Sensitive[int] = 1


class NestedPinGroup(BaseModel):
    inner: PinEntry
    pins: list[Sensitive[int]] = []
    named: dict[str, Sensitive[int]] = {}


class CompoundSecret(BaseModel):
    value: Sensitive[Any]
    several: Sensitive[list[int]] = Sensitive([1])


class StoredPinAccount(Document):
    pin: Sensitive[int]


class SecretToken(Sensitive[str]):
    """A subclass of a Sensitive type."""


class BaseCode(BaseModel):
    code: int


class ExtendedCode(BaseCode):
    extra: int = 0


class TokenHolder(BaseModel):
    token: SecretToken
    base: Sensitive[BaseCode]


def shift_pin(value: int, info: ValidationInfo) -> int:
    return value + info.context["shift"]


class ShiftedPinEntry(BaseModel):
    pin: Sensitive[Annotated[int, AfterValidator(shift_pin)]]


class SecretVault(Document):
    code: Sensitive[str]
    note: str = ""

    class Settings:
        name = "sensitive_dup_vault"
        indexes = [
            pymongo.IndexModel([("code", 1)], unique=True, name="code_u")
        ]


class PlainVault(Document):
    code: str

    class Settings:
        name = "sensitive_dup_plain"
        indexes = [
            pymongo.IndexModel([("code", 1)], unique=True, name="code_p")
        ]


class CardPart(BaseModel):
    number: Sensitive[str] = Field(alias="n")

    model_config = ConfigDict(populate_by_name=True)


class NestedCardVault(Document):
    card: CardPart
    cards: list[CardPart] = []

    class Settings:
        name = "sensitive dup nested"
        indexes = [
            pymongo.IndexModel([("card.n", 1)], unique=True, name="card_n"),
        ]


class ListedCardVault(Document):
    cards: list[CardPart] = []

    class Settings:
        name = "sensitive_dup_listed"
        indexes = [
            pymongo.IndexModel([("cards.n", 1)], unique=True, name="cards_n"),
        ]


class AliasedSecretVault(Document):
    code: Sensitive[str] = Field(alias="c")
    tenant: str = "primary"

    model_config = ConfigDict(populate_by_name=True)

    class Settings:
        name = "sensitive_dup_aliased"
        indexes = [
            pymongo.IndexModel(
                [("tenant", 1), ("c", 1)], unique=True, name="tenant_c"
            ),
        ]


class OddNameVault(Document):
    code: Sensitive[str]

    class Settings:
        name = "od index: x"
        indexes = [pymongo.IndexModel([("code", 1)], unique=True, name="oi")]


def assert_hidden(error: ValidationError) -> None:
    for text in (
        str(error),
        repr(error),
        error.json(),
        str(error.errors()),
        json.dumps(error.errors(include_url=False), default=str),
        str(error.errors(include_input=False)),
    ):
        assert SECRET not in text


def everything(error: BaseException) -> str:
    """All text reachable from an exception: str, repr, attrs, chain, traceback."""
    parts = []
    seen = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts += [str(current), repr(current), repr(vars(current))]
        parts += [repr(arg) for arg in current.args]
        current = current.__cause__ or current.__context__
    parts.append("".join(traceback.format_exception(error)))
    return "\n".join(parts)


async def trigger_duplicate(
    model: type[Document], value: str
) -> DuplicateKeyError:
    await model(code=value).insert()
    with pytest.raises(DuplicateKeyError) as caught:
        await model(code=value).insert()
    return caught.value


def test_constructor_validation_error_hides_sensitive_value():
    with pytest.raises(ValidationError) as caught:
        PinEntry(pin=SECRET)

    assert_hidden(caught.value)
    assert "int_parsing" in str(caught.value)
    assert "input_value='[redacted]', input_type=str" in str(
        caught.value
    )


def test_validation_error_preserves_sensitive_invalid_kind_and_location():
    with pytest.raises(ValidationError) as caught:
        PinEntry(pin=SECRET)

    (entry,) = caught.value.errors()
    assert entry["loc"] == ("pin",)
    assert entry["type"] == "sensitive_invalid"


def test_nested_model_list_and_dict_hide_sensitive_value():
    with pytest.raises(ValidationError) as caught:
        NestedPinGroup(
            inner={"pin": SECRET},
            pins=[1, SECRET],
            named={"first": SECRET},
        )

    assert_hidden(caught.value)
    locations = [entry["loc"] for entry in caught.value.errors()]
    assert ("inner", "pin") in locations
    assert ("pins", 1) in locations
    assert ("named", "first") in locations


def test_json_input_validation_error_hides_sensitive_value():
    with pytest.raises(ValidationError) as caught:
        PinEntry.model_validate_json(json.dumps({"pin": SECRET}))

    assert_hidden(caught.value)


def test_strict_mode_validation_error_hides_sensitive_value():
    with pytest.raises(ValidationError) as caught:
        StrictPinEntry(pin=SECRET)

    assert_hidden(caught.value)
    with pytest.raises(ValidationError) as caught:
        PinEntry.model_validate({"pin": SECRET}, strict=True)
    assert_hidden(caught.value)


def test_assignment_validation_error_hides_sensitive_value():
    model = AssignedPinEntry()

    with pytest.raises(ValidationError) as caught:
        model.pin = SECRET

    assert_hidden(caught.value)


def test_compound_sensitive_value_error_hides_secret():
    with pytest.raises(ValidationError) as caught:
        CompoundSecret(value=1, several=[1, SECRET])

    assert_hidden(caught.value)


async def test_bad_database_row_raises_stored_data_error_without_secret():
    async with init(StoredPinAccount):
        await StoredPinAccount.get_pymongo_collection().insert_one(
            {"pin": SECRET}
        )

        with pytest.raises(StoredDataError) as caught:
            await StoredPinAccount.find_one()

    assert SECRET not in str(caught.value)
    assert caught.value.beanie_hint
    assert "pin" in str(caught.value)
    assert isinstance(caught.value.__cause__, ValidationError)
    assert "sensitive_invalid" in str(caught.value.__cause__)
    assert_hidden(caught.value.__cause__)


def test_sensitive_subclass_and_nested_model_error_hide_values():
    with pytest.raises(ValidationError) as caught:
        TokenHolder(token=SECRET_TOKEN, base={"code": SECRET})

    assert_hidden(caught.value)
    assert SECRET_TOKEN not in str(caught.value)
    locations = [entry["loc"] for entry in caught.value.errors()]
    assert ("base",) in locations


def test_wrong_value_for_sensitive_subclass_is_refused_without_secret():
    with pytest.raises(ValidationError) as caught:
        TokenHolder(token=[SECRET_TOKEN], base=ExtendedCode(code=1))

    assert SECRET_TOKEN not in str(caught.value)
    assert SECRET_TOKEN not in caught.value.json()


def test_valid_values_still_work_in_all_modes():
    assert PinEntry(pin="7").pin.reveal() == 7
    assert PinEntry.model_validate_json('{"pin": 7}').pin.reveal() == 7
    assert StrictPinEntry(pin=7).pin.reveal() == 7
    model = AssignedPinEntry()
    model.pin = 9
    assert model.pin.reveal() == 9
    assert CompoundSecret(value={"items": [1]}).value.reveal() == {
        "items": [1]
    }


def test_redacted_mask_is_refused_as_input():
    with pytest.raises(ValidationError) as caught:
        PinEntry(pin="[redacted]")

    assert "sensitive_mask" in str(caught.value)


def test_validation_context_reaches_inner_validator():
    seen = ShiftedPinEntry.model_validate({"pin": 1}, context={"shift": 10})

    assert seen.pin.reveal() == 11


def test_sensitive_docs_page_documents_error_texts_section():
    text = SENSITIVE_DOC_PAGE.read_text(encoding="utf-8")

    assert "## Error texts" in text
    assert "### The driver error in `__cause__`" in text
    assert "hide_input_in_errors" not in text


def test_sensitive_docs_error_texts_example_runs_as_documented():
    text = SENSITIVE_DOC_PAGE.read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    (example,) = [block for block in blocks if "class PinForm" in block]

    completed = run_python(example, cwd=REPOSITORY, isolated=False)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.split() == ["sensitive_invalid", "False"]


async def test_duplicate_key_error_hides_sensitive_value_everywhere():
    async with init(SecretVault):
        error = await trigger_duplicate(SecretVault, DUP_SECRET)

    assert DUP_SECRET not in everything(error)


async def test_duplicate_key_error_names_collection_and_index():
    async with init(SecretVault):
        error = await trigger_duplicate(SecretVault, DUP_SECRET)

    assert error.beanie_hint
    text = f"{error}\n{error.beanie_hint}"
    assert "sensitive_dup_vault" in text
    assert "code_u" in text


async def test_duplicate_key_error_preserves_codes():
    async with init(SecretVault):
        error = await trigger_duplicate(SecretVault, DUP_SECRET)

    assert error.code == 11000
    assert error.beanie_code == "duplicate_key"


async def test_duplicate_key_on_plain_field_keeps_driver_cause():
    async with init(PlainVault):
        error = await trigger_duplicate(PlainVault, "open-value")

    assert isinstance(error.__cause__, DuplicateKeyError)
    assert "open-value" in str(error.__cause__)


async def test_duplicate_key_from_save_is_scrubbed():
    async with init(SecretVault):
        first = await SecretVault(code="first-code").insert()
        await SecretVault(code=DUP_SECRET).insert()
        first.code = DUP_SECRET
        with pytest.raises(DuplicateKeyError) as caught:
            await first.save()

    assert DUP_SECRET not in everything(caught.value)


async def test_duplicate_key_from_bulk_writer_is_scrubbed():
    async with init(SecretVault):
        await SecretVault(code=DUP_SECRET).insert()
        with pytest.raises(BulkWriteError) as caught:
            async with BulkWriter() as writer:
                await SecretVault.insert_one(
                    SecretVault(code=DUP_SECRET), bulk_writer=writer
                )

    assert caught.value.beanie_code == "bulk_write_failed"
    assert DUP_SECRET not in everything(caught.value)


async def test_duplicate_key_from_insert_many_is_scrubbed():
    async with init(SecretVault):
        with pytest.raises(BulkWriteError) as caught:
            await SecretVault.insert_many(
                [SecretVault(code=DUP_SECRET), SecretVault(code=DUP_SECRET)]
            )

    assert caught.value.beanie_code == "bulk_write_failed"
    assert DUP_SECRET not in everything(caught.value)


async def test_duplicate_key_on_aliased_nested_path_in_spaced_collection():
    async with init(NestedCardVault):
        await NestedCardVault(card=CardPart(n=DUP_SECRET)).insert()
        with pytest.raises(DuplicateKeyError) as caught:
            await NestedCardVault(card=CardPart(n=DUP_SECRET)).insert()

    assert DUP_SECRET not in everything(caught.value)


async def test_duplicate_key_on_sensitive_field_in_list_of_models():
    async with init(ListedCardVault):
        await ListedCardVault(cards=[CardPart(n=DUP_SECRET)]).insert()
        with pytest.raises(DuplicateKeyError) as caught:
            await ListedCardVault(cards=[CardPart(n=DUP_SECRET)]).insert()

    assert DUP_SECRET not in everything(caught.value)


async def test_duplicate_key_on_compound_aliased_index_in_bulk_update():
    async with init(AliasedSecretVault):
        await AliasedSecretVault(c=DUP_SECRET).insert()
        other = await AliasedSecretVault(c="other-code").insert()
        with pytest.raises(BulkWriteError) as caught:
            async with BulkWriter() as writer:
                await AliasedSecretVault.find_one(
                    AliasedSecretVault.id == other.id
                ).update({"$set": {"c": DUP_SECRET}}, bulk_writer=writer)

    assert caught.value.beanie_code == "bulk_write_failed"
    assert DUP_SECRET not in everything(caught.value)


async def test_duplicate_key_in_collection_name_containing_index_word():
    async with init(OddNameVault):
        await OddNameVault(code=DUP_SECRET).insert()
        with pytest.raises(DuplicateKeyError) as caught:
            await OddNameVault(code=DUP_SECRET).insert()

    assert DUP_SECRET not in everything(caught.value)
    assert "od index: x" in str(caught.value)
