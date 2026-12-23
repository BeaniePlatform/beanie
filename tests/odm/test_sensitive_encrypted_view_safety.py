"""Feature tests for Sensitive FastAPI validation (S4-010), Encrypted field
assignment wrapping (S4-019), View sensitivity propagation (S4-011), and
StoredDataError ValidationError cause scrubbing (S4-008)."""

import json
import traceback
from typing import Annotated, Any

import httpx2
import pytest
from bson import ObjectId
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from beanie import Document, View
from beanie._sensitive import SensitivityIndex, holds_sensitive
from beanie.exceptions import StoredDataError
from beanie.fields import (
    AesGcm256,
    AesGcmSiv,
    AesSiv,
    Encrypted,
    Keys,
    Link,
    Sensitive,
)
from beanie.queries import OnError
from tests.support.database import init

pytestmark = pytest.mark.feature

ROOT_KEY = b"BT209-ROOT-0123456789abcdefghijk"
ENCRYPTION_KEYS = Keys(root=Sensitive(ROOT_KEY))


# ---------------------------------------------------------------------------
# Models for S4-010 (Sensitive validation in FastAPI and Pydantic errors)
# ---------------------------------------------------------------------------


class PinRequest(BaseModel):
    pin: Sensitive[int]
    count: int = 1


class TokenRequest(BaseModel):
    token: Sensitive[str]


class EncryptedPinRequest(BaseModel):
    pin: Annotated[int, Encrypted(AesGcm256())]


class NestedPinRequest(BaseModel):
    pins: list[Sensitive[int]]


# ---------------------------------------------------------------------------
# Models for S4-019 (Encrypted field assignment wrapping)
# ---------------------------------------------------------------------------


class VaultAccount(Document):
    name: str
    password: Annotated[str, Encrypted(AesGcm256())]
    card: Annotated[str, Encrypted(AesSiv())]
    pin: Annotated[int, Encrypted(AesGcm256())] = 1001
    age: Annotated[int, Encrypted(AesGcmSiv())] | None = None


class TrackedVault(Document):
    name: str
    secret: Annotated[str, Encrypted(AesGcm256())]

    class Settings:
        use_state_management = True


# ---------------------------------------------------------------------------
# Models for S4-011 (View over sensitive / encrypted / linked sources)
# ---------------------------------------------------------------------------


class SensitiveCustomer(Document):
    name: str
    email: Sensitive[str]


class CustomerSummaryView(View):
    name: str

    class Settings:
        source = SensitiveCustomer
        pipeline: list[dict[str, Any]] = []


class ChainedCustomerView(View):
    name: str

    class Settings:
        source = CustomerSummaryView
        pipeline: list[dict[str, Any]] = []


class EncryptedCustomer(Document):
    name: str
    passport: Annotated[str, Encrypted(AesGcm256())]


class EncryptedSummaryView(View):
    name: str

    class Settings:
        source = EncryptedCustomer
        pipeline: list[dict[str, Any]] = []


class CustomerOrder(Document):
    reference: str
    customer: Link[SensitiveCustomer]


class OrderSummaryView(View):
    reference: str

    class Settings:
        source = CustomerOrder
        pipeline: list[dict[str, Any]] = []


class RawSourceView(View):
    name: str

    class Settings:
        source = "untracked_external_collection"
        pipeline: list[dict[str, Any]] = []


class PublicProduct(Document):
    title: str
    price: int


class PublicProductView(View):
    title: str

    class Settings:
        source = PublicProduct
        pipeline: list[dict[str, Any]] = []


class MaskedProductView(View):
    title: str
    internal_note: Sensitive[str]

    class Settings:
        source = PublicProduct
        pipeline: list[dict[str, Any]] = []


# ---------------------------------------------------------------------------
# S4-010: Sensitive[T] validation errors in FastAPI and Pydantic errors()
# ---------------------------------------------------------------------------


def _build_sensitive_app() -> FastAPI:
    app = FastAPI()

    @app.post("/pin")
    async def submit_pin(body: PinRequest) -> dict[str, Any]:
        return {"count": body.count, "has_pin": body.pin.reveal() > 0}

    @app.post("/token")
    async def submit_token(body: TokenRequest) -> dict[str, str]:
        return {"length": str(len(body.token.reveal()))}

    @app.post("/encrypted-pin")
    async def submit_encrypted_pin(
        body: EncryptedPinRequest,
    ) -> dict[str, bool]:
        pin_val: Any = body.pin
        assert isinstance(pin_val, Sensitive)
        return {"ok": pin_val.reveal() > 0}

    return app


async def test_fastapi_returns_422_without_leaking_bad_sensitive_input() -> (
    None
):
    app = _build_sensitive_app()
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        # Controls: valid body returns 200; invalid plain field returns 422.
        ok = await client.post("/pin", json={"pin": 1234, "count": 2})
        assert ok.status_code == 200
        assert ok.json() == {"count": 2, "has_pin": True}

        plain_bad = await client.post(
            "/pin", json={"pin": 1234, "count": "bad"}
        )
        assert plain_bad.status_code == 422

        # Bad Sensitive[int] input must return 422 JSON, never 500, and redact input.
        secret_input = "SECRET-BAD-PIN-991"
        bad = await client.post("/pin", json={"pin": secret_input, "count": 2})
        assert bad.status_code == 422
        assert secret_input not in bad.text
        payload = bad.json()
        detail = payload["detail"]
        assert len(detail) == 1
        assert detail[0]["type"] == "sensitive_invalid"
        assert "int_parsing" in detail[0]["msg"]
        assert detail[0]["input"] == "[redacted]"


async def test_fastapi_returns_422_for_mask_text_and_encrypted_field() -> None:
    app = _build_sensitive_app()
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        mask_resp = await client.post("/token", json={"token": "[redacted]"})
        assert mask_resp.status_code == 422
        mask_detail = mask_resp.json()["detail"]
        assert len(mask_detail) == 1
        assert mask_detail[0]["type"] == "sensitive_mask"
        assert ".reveal()" in mask_detail[0]["msg"]
        assert mask_detail[0]["input"] == "[redacted]"

        secret_pin = "SECRET-ENC-PIN-777"
        enc_resp = await client.post(
            "/encrypted-pin", json={"pin": secret_pin}
        )
        assert enc_resp.status_code == 422
        assert secret_pin not in enc_resp.text
        enc_detail = enc_resp.json()["detail"]
        assert len(enc_detail) == 1
        assert enc_detail[0]["type"] == "sensitive_invalid"
        assert "int_parsing" in enc_detail[0]["msg"]
        assert enc_detail[0]["input"] == "[redacted]"


def test_validation_error_errors_input_is_redacted_string_and_json_serializable() -> (
    None
):
    secret_input = "SECRET-RAW-PIN-404"
    with pytest.raises(ValidationError) as caught:
        PinRequest.model_validate({"pin": secret_input})

    errors = caught.value.errors()
    assert len(errors) == 1
    entry = errors[0]
    assert entry["type"] == "sensitive_invalid"
    assert "int_parsing" in entry["msg"]
    assert entry["input"] == "[redacted]"
    assert type(entry["input"]) is str
    assert not hasattr(entry["input"], "value")

    serialized = json.dumps(errors)
    assert secret_input not in serialized
    assert secret_input not in str(caught.value)
    assert secret_input not in repr(caught.value)
    assert secret_input not in caught.value.json()


def test_validation_error_for_mask_and_nested_list_has_redacted_string_input() -> (
    None
):
    with pytest.raises(ValidationError) as mask_caught:
        TokenRequest.model_validate({"token": "[redacted]"})

    mask_errors = mask_caught.value.errors()
    assert len(mask_errors) == 1
    assert mask_errors[0]["loc"] == ("token",)
    assert mask_errors[0]["type"] == "sensitive_mask"
    assert ".reveal()" in mask_errors[0]["msg"]
    assert mask_errors[0]["input"] == "[redacted]"
    assert type(mask_errors[0]["input"]) is str
    json.dumps(mask_errors)

    secret_item = "SECRET-LIST-PIN-808"
    with pytest.raises(ValidationError) as nested_caught:
        NestedPinRequest.model_validate({"pins": [10, secret_item]})

    nested_errors = nested_caught.value.errors()
    assert len(nested_errors) == 1
    assert nested_errors[0]["loc"] == ("pins", 1)
    assert nested_errors[0]["type"] == "sensitive_invalid"
    assert "int_parsing" in nested_errors[0]["msg"]
    assert nested_errors[0]["input"] == "[redacted]"
    assert type(nested_errors[0]["input"]) is str
    assert secret_item not in json.dumps(nested_errors)


# ---------------------------------------------------------------------------
# S4-019: Assigning to an Encrypted field wraps and validates like construction
# ---------------------------------------------------------------------------


@pytest.mark.crypto
async def test_encrypted_field_assignment_stays_masked_before_and_after_save() -> (
    None
):
    async with init(VaultAccount, keys=ENCRYPTION_KEYS):
        account = VaultAccount.model_validate(
            {
                "name": "ann",
                "password": "INITIAL-PASSWORD",
                "card": "4111-INITIAL",
                "age": 31,
            }
        )
        await account.insert()

        new_password: Any = "NEW-PLAIN-PASSWORD-99"
        account.password = new_password
        assert isinstance(account.password, Sensitive)
        assert account.password.reveal() == "NEW-PLAIN-PASSWORD-99"
        assert "NEW-PLAIN-PASSWORD-99" not in repr(account)
        assert "NEW-PLAIN-PASSWORD-99" not in account.model_dump_json()

        await account.save()
        assert isinstance(account.password, Sensitive)
        assert "NEW-PLAIN-PASSWORD-99" not in repr(account)
        assert "NEW-PLAIN-PASSWORD-99" not in account.model_dump_json()

        raw = await VaultAccount.beanie_model.pymongo_collection().find_one(
            {"_id": account.id}
        )
        assert raw is not None
        assert isinstance(raw["password"], bytes)
        assert "NEW-PLAIN-PASSWORD-99" not in repr(raw)

        reloaded = await VaultAccount.get(account.id)
        assert reloaded is not None
        assert isinstance(reloaded.password, Sensitive)
        assert reloaded.password.reveal() == "NEW-PLAIN-PASSWORD-99"


@pytest.mark.crypto
async def test_encrypted_field_assignment_is_masked_in_state_changes() -> None:
    async with init(TrackedVault, keys=ENCRYPTION_KEYS):
        record = TrackedVault.model_validate(
            {"name": "ann", "secret": "INITIAL-STATE-SECRET"}
        )
        await record.insert()

        updated_secret: Any = "UPDATED-STATE-SECRET-42"
        record.secret = updated_secret
        assert isinstance(record.secret, Sensitive)
        changes = record.beanie_state.changes()
        assert isinstance(changes["secret"], Sensitive)
        assert changes["secret"].reveal() == "UPDATED-STATE-SECRET-42"
        assert "UPDATED-STATE-SECRET-42" not in repr(changes)


@pytest.mark.crypto
def test_encrypted_field_assignment_validates_metadata_and_handles_none_and_wrapped() -> (
    None
):
    account = VaultAccount.model_validate(
        {
            "name": "ann",
            "password": "INITIAL-PASSWORD",
            "card": "4111-INITIAL",
            "pin": 2026,
            "age": 31,
        }
    )

    # Invalid type on a field whose Encrypted(...) marker sits in FieldInfo.metadata
    # must fail with sensitive_invalid and redact the raw secret input.
    bad_pin: Any = "SECRET-METADATA-PIN"
    with pytest.raises(ValidationError) as pin_caught:
        account.pin = bad_pin
    pin_errors = pin_caught.value.errors()
    assert len(pin_errors) == 1
    assert pin_errors[0]["type"] == "sensitive_invalid"
    assert "int_parsing" in pin_errors[0]["msg"]
    assert pin_errors[0]["input"] == "[redacted]"
    assert type(pin_errors[0]["input"]) is str
    assert "SECRET-METADATA-PIN" not in str(pin_caught.value)
    assert "SECRET-METADATA-PIN" not in json.dumps(pin_errors)
    assert isinstance(account.pin, Sensitive)
    assert account.pin.reveal() == 2026

    bad_password: Any = ["SECRET-METADATA-LIST"]
    with pytest.raises(ValidationError) as pw_caught:
        account.password = bad_password
    pw_errors = pw_caught.value.errors()
    assert len(pw_errors) == 1
    assert pw_errors[0]["type"] == "sensitive_invalid"
    assert "string_type" in pw_errors[0]["msg"]
    assert pw_errors[0]["input"] == "[redacted]"
    assert type(pw_errors[0]["input"]) is str
    assert "SECRET-METADATA-LIST" not in str(pw_caught.value)
    assert "SECRET-METADATA-LIST" not in json.dumps(pw_errors)
    assert isinstance(account.password, Sensitive)
    assert account.password.reveal() == "INITIAL-PASSWORD"

    # Valid assignment to Annotated[int, Encrypted(...)] wraps in Sensitive.
    valid_pin: Any = 9090
    account.pin = valid_pin
    assert isinstance(account.pin, Sensitive)
    assert account.pin.reveal() == 9090
    assert "9090" not in repr(account)

    # Wrong type on Optional Encrypted field fails without leaking input.
    bad_age: Any = "SECRET-NOT-AN-INT"
    with pytest.raises(ValidationError) as age_caught:
        account.age = bad_age
    age_errors = age_caught.value.errors()
    assert len(age_errors) == 1
    assert age_errors[0]["type"] == "sensitive_invalid"
    assert "int_parsing" in age_errors[0]["msg"]
    assert age_errors[0]["input"] == "[redacted]"
    assert type(age_errors[0]["input"]) is str
    assert "SECRET-NOT-AN-INT" not in str(age_caught.value)
    assert "SECRET-NOT-AN-INT" not in json.dumps(age_errors)
    assert isinstance(account.age, Sensitive)
    assert account.age.reveal() == 31

    # Mask text is refused on assignment.
    mask_value: Any = "[redacted]"
    with pytest.raises(ValidationError) as mask_caught:
        account.password = mask_value
    mask_errors = mask_caught.value.errors()
    assert len(mask_errors) == 1
    assert mask_errors[0]["type"] == "sensitive_mask"
    assert ".reveal()" in mask_errors[0]["msg"]
    assert mask_errors[0]["input"] == "[redacted]"
    assert type(mask_errors[0]["input"]) is str
    assert isinstance(account.password, Sensitive)
    assert account.password.reveal() == "INITIAL-PASSWORD"

    # Optional Encrypted field accepts None and re-wraps a plain value.
    account.age = None
    assert account.age is None
    plain_age: Any = 45
    account.age = plain_age
    assert isinstance(account.age, Sensitive)
    assert account.age.reveal() == 45

    # Already-wrapped Sensitive stays as-is.
    wrapped: Any = Sensitive[str]("ALREADY-WRAPPED-PW")
    account.password = wrapped
    assert account.password is wrapped


# ---------------------------------------------------------------------------
# S4-011: View over a sensitive collection counts as sensitive
# ---------------------------------------------------------------------------


async def test_view_over_sensitive_source_counts_as_sensitive() -> None:
    secret_email = "SECRET-ANN@example.com"
    async with init(SensitiveCustomer, CustomerSummaryView):
        await SensitiveCustomer.model_validate(
            {"name": "ann", "email": secret_email}
        ).insert()

        # Confirm the real MongoDB view exposes the underlying sensitive field.
        raw_view_row = await CustomerSummaryView.beanie_model.pymongo_collection().find_one(
            {}
        )
        assert raw_view_row is not None
        assert raw_view_row["email"] == secret_email

        assert holds_sensitive(SensitiveCustomer) is True
        assert holds_sensitive(CustomerSummaryView) is True

        index = SensitivityIndex.of([SensitiveCustomer, CustomerSummaryView])
        source_name = SensitiveCustomer.beanie_model.collection_name
        view_name = CustomerSummaryView.beanie_model.collection_name
        assert source_name is not None
        assert view_name is not None
        assert index.holds_sensitive(source_name) is True
        assert index.holds_sensitive(view_name) is True
        assert view_name not in index.non_sensitive()
        assert source_name not in index.non_sensitive()


def test_view_sensitivity_follows_encrypted_linked_chained_and_unknown_sources() -> (
    None
):
    assert holds_sensitive(EncryptedSummaryView) is True
    assert holds_sensitive(OrderSummaryView) is True
    assert holds_sensitive(ChainedCustomerView) is True
    assert holds_sensitive(RawSourceView) is True
    assert holds_sensitive(MaskedProductView) is True

    # Control: a View over a non-sensitive Document with no sensitive fields is non-sensitive.
    assert holds_sensitive(PublicProduct) is False
    assert holds_sensitive(PublicProductView) is False

    index = SensitivityIndex.of(
        [
            PublicProduct,
            PublicProductView,
            MaskedProductView,
            EncryptedCustomer,
            EncryptedSummaryView,
            CustomerOrder,
            OrderSummaryView,
            ChainedCustomerView,
            RawSourceView,
        ]
    )
    assert index.non_sensitive() == frozenset(
        {"PublicProduct", "PublicProductView"}
    )
    assert index.holds_sensitive("PublicProductView") is False
    assert index.holds_sensitive("MaskedProductView") is True
    assert index.holds_sensitive("EncryptedSummaryView") is True
    assert index.holds_sensitive("OrderSummaryView") is True
    assert index.holds_sensitive("ChainedCustomerView") is True
    assert index.holds_sensitive("RawSourceView") is True


# ---------------------------------------------------------------------------
# S4-008: StoredDataError.__cause__ scrubs raw row and secret inputs
# ---------------------------------------------------------------------------


class StoredSecretAccount(Document):
    name: str
    age: int = 0
    token: Sensitive[str]


class StrictMetaPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag: str = "default"


class CheckedSecretAccount(Document):
    name: str
    token: Sensitive[str]
    meta: StrictMetaPart = StrictMetaPart()

    @model_validator(mode="after")
    def _reject_blocked(self) -> "CheckedSecretAccount":
        if self.name == "blocked":
            raise ValueError("account is blocked")
        return self


class ProfileDetailPart(BaseModel):
    city: str
    zip_code: int


class ProfileSecretAccount(Document):
    name: str
    profile: ProfileDetailPart
    scores: list[int]
    token: Sensitive[str]


class PlainStoredAccount(Document):
    name: str
    age: int
    note: str


def _assert_validation_error_scrubbed(
    error: ValidationError, *forbidden: str
) -> None:
    errors = error.errors()
    assert errors
    for entry in errors:
        assert entry["input"] == "[redacted]"
        assert type(entry["input"]) is str
        assert entry["msg"]
    assert "input_value=" not in str(error)
    texts = (
        str(error),
        repr(error),
        str(errors),
        error.json(),
    )
    for item in forbidden:
        for text in texts:
            assert item not in text


def _assert_stored_cause_scrubbed(
    err: StoredDataError,
    *,
    model_name: str,
    collection_name: str,
    doc_id: Any,
    field: str,
    error_kind: str,
    secrets: tuple[str, ...],
    cause_forbidden: tuple[str, ...] = (),
) -> ValidationError:
    assert err.beanie_code == "stored_data_invalid"
    assert err.beanie_hint
    assert "values are left out" in err.beanie_hint
    err_text = str(err)
    assert model_name in err_text
    assert collection_name in err_text
    assert str(doc_id) in err_text
    assert field in err_text
    assert error_kind in err_text

    assert isinstance(err.__cause__, ValidationError)
    assert err.__context__ is None
    cause = err.__cause__
    _assert_validation_error_scrubbed(
        cause, *secrets, *cause_forbidden, str(doc_id)
    )
    formatted = "".join(traceback.format_exception(err))
    for secret in secrets:
        assert secret not in err_text
        assert secret not in repr(err)
        assert secret not in err.beanie_hint
        assert secret not in formatted
    return cause


async def test_stored_data_error_cause_scrubs_secrets_across_find_one_to_list_and_get() -> (
    None
):
    secret_token = "SUPER-SECRET-TOKEN-999"
    secret_plain_age = "SECRET-PLAIN-AGE-888"
    valid_secret = "VALID-SECRET-111"

    async with init(StoredSecretAccount):
        collection = StoredSecretAccount.beanie_model.pymongo_collection()
        collection_name = StoredSecretAccount.beanie_model.collection_name
        assert collection_name is not None
        valid_id = ObjectId()
        missing_name_id = ObjectId()
        bad_age_id = ObjectId()
        multi_error_id = ObjectId()

        await collection.insert_many(
            [
                {
                    "_id": valid_id,
                    "name": "ok",
                    "age": 30,
                    "token": valid_secret,
                },
                {"_id": missing_name_id, "token": secret_token},
                {
                    "_id": bad_age_id,
                    "name": "ann",
                    "age": secret_plain_age,
                    "token": secret_token,
                },
                {
                    "_id": multi_error_id,
                    "age": secret_plain_age,
                    "token": secret_token,
                },
            ]
        )

        # Control: valid row still loads cleanly.
        loaded = await StoredSecretAccount.get(valid_id)
        assert loaded is not None
        assert loaded.token.reveal() == valid_secret

        # Missing required field: pydantic would otherwise attach the whole row dict as input_value.
        for call in (
            lambda: StoredSecretAccount.find_one({"_id": missing_name_id}),
            lambda: StoredSecretAccount.find(
                {"_id": missing_name_id}
            ).to_list(),
            lambda: StoredSecretAccount.get(missing_name_id),
        ):
            with pytest.raises(StoredDataError) as caught:
                await call()
            cause = _assert_stored_cause_scrubbed(
                caught.value,
                model_name="StoredSecretAccount",
                collection_name=collection_name,
                doc_id=missing_name_id,
                field="name",
                error_kind="missing",
                secrets=(secret_token,),
            )
            errors = cause.errors()
            assert len(errors) == 1
            assert errors[0]["loc"] == ("name",)
            assert errors[0]["type"] == "missing"
            assert errors[0]["msg"] == "Field required"

        # Invalid sibling plain field: raw stored field value and sibling values must not leak.
        with pytest.raises(StoredDataError) as bad_age_caught:
            await StoredSecretAccount.find_one({"_id": bad_age_id})
        age_cause = _assert_stored_cause_scrubbed(
            bad_age_caught.value,
            model_name="StoredSecretAccount",
            collection_name=collection_name,
            doc_id=bad_age_id,
            field="age",
            error_kind="int_parsing",
            secrets=(secret_token, secret_plain_age),
            cause_forbidden=("ann",),
        )
        age_errors = age_cause.errors()
        assert len(age_errors) == 1
        assert age_errors[0]["loc"] == ("age",)
        assert age_errors[0]["type"] == "int_parsing"
        assert "valid integer" in age_errors[0]["msg"]

        # Multiple validation errors on one row: all errors preserved, all inputs scrubbed.
        with pytest.raises(StoredDataError) as multi_caught:
            await StoredSecretAccount.find_one({"_id": multi_error_id})
        multi_cause = _assert_stored_cause_scrubbed(
            multi_caught.value,
            model_name="StoredSecretAccount",
            collection_name=collection_name,
            doc_id=multi_error_id,
            field="name",
            error_kind="missing",
            secrets=(secret_token, secret_plain_age),
        )
        multi_errors = multi_cause.errors()
        assert len(multi_errors) == 2
        assert {(e["loc"], e["type"]) for e in multi_errors} == {
            (("name",), "missing"),
            (("age",), "int_parsing"),
        }


async def test_stored_data_error_cause_scrubs_secrets_on_model_validator_and_extra_forbid() -> (
    None
):
    valid_secret = "VALID-CHECKED-SECRET-111"
    validator_secret = "SUPER-SECRET-VALIDATOR-777"
    extra_secret = "SUPER-SECRET-EXTRA-666"
    extra_field_val = "SECRET-EXTRA-VAL-555"

    async with init(CheckedSecretAccount):
        collection = CheckedSecretAccount.beanie_model.pymongo_collection()
        collection_name = CheckedSecretAccount.beanie_model.collection_name
        assert collection_name is not None
        valid_id = ObjectId()
        validator_id = ObjectId()
        extra_id = ObjectId()
        await collection.insert_many(
            [
                {
                    "_id": valid_id,
                    "name": "ok",
                    "token": valid_secret,
                },
                {
                    "_id": validator_id,
                    "name": "blocked",
                    "token": validator_secret,
                },
                {
                    "_id": extra_id,
                    "name": "ann",
                    "token": extra_secret,
                    "meta": {"tag": "ok", "unexpected": extra_field_val},
                },
            ]
        )

        # Control: valid CheckedSecretAccount loads cleanly.
        valid_doc = await CheckedSecretAccount.get(valid_id)
        assert valid_doc is not None
        assert valid_doc.name == "ok"
        assert valid_doc.token.reveal() == valid_secret

        with pytest.raises(StoredDataError) as val_caught:
            await CheckedSecretAccount.find_one({"_id": validator_id})
        val_cause = _assert_stored_cause_scrubbed(
            val_caught.value,
            model_name="CheckedSecretAccount",
            collection_name=collection_name,
            doc_id=validator_id,
            field="the row",
            error_kind="value_error",
            secrets=(validator_secret,),
        )
        val_errors = val_cause.errors()
        assert len(val_errors) == 1
        assert val_errors[0]["loc"] == ()
        assert val_errors[0]["type"] == "value_error"
        assert "account is blocked" in val_errors[0]["msg"]

        with pytest.raises(StoredDataError) as extra_caught:
            await CheckedSecretAccount.find_one({"_id": extra_id})
        extra_cause = _assert_stored_cause_scrubbed(
            extra_caught.value,
            model_name="CheckedSecretAccount",
            collection_name=collection_name,
            doc_id=extra_id,
            field="meta.unexpected",
            error_kind="extra_forbidden",
            secrets=(extra_secret, extra_field_val),
            cause_forbidden=("ann",),
        )
        extra_errors = extra_cause.errors()
        assert len(extra_errors) == 1
        assert extra_errors[0]["loc"] == ("meta", "unexpected")
        assert extra_errors[0]["type"] == "extra_forbidden"
        assert "Extra inputs are not permitted" in extra_errors[0]["msg"]


async def test_stored_data_error_cause_scrubs_nested_model_and_container_errors() -> (
    None
):
    nested_secret = "SUPER-SECRET-NESTED-555"
    bad_score = "RAW-BAD-SCORE-444"

    async with init(ProfileSecretAccount):
        collection = ProfileSecretAccount.beanie_model.pymongo_collection()
        collection_name = ProfileSecretAccount.beanie_model.collection_name
        assert collection_name is not None
        bad_nested_id = ObjectId()
        await collection.insert_one(
            {
                "_id": bad_nested_id,
                "name": "sibling-bob",
                "profile": {"zip_code": 10001},
                "scores": [10, bad_score],
                "token": nested_secret,
            }
        )

        with pytest.raises(StoredDataError) as caught:
            await ProfileSecretAccount.find_one({"_id": bad_nested_id})
        cause = _assert_stored_cause_scrubbed(
            caught.value,
            model_name="ProfileSecretAccount",
            collection_name=collection_name,
            doc_id=bad_nested_id,
            field="profile.city",
            error_kind="missing",
            secrets=(nested_secret, bad_score),
            cause_forbidden=("sibling-bob", "10001"),
        )
        errors = cause.errors()
        assert len(errors) == 2
        assert {(e["loc"], e["type"]) for e in errors} == {
            (("profile", "city"), "missing"),
            (("scores", 1), "int_parsing"),
        }


async def test_stored_data_error_cause_scrubs_plain_document_and_async_for_cursor() -> (
    None
):
    plain_note = "PLAIN-ROW-NOTE-444"
    bad_age = "RAW-BAD-AGE-333"

    async with init(PlainStoredAccount):
        collection = PlainStoredAccount.beanie_model.pymongo_collection()
        collection_name = PlainStoredAccount.beanie_model.collection_name
        assert collection_name is not None
        bad_plain_id = ObjectId()
        await collection.insert_one(
            {
                "_id": bad_plain_id,
                "age": bad_age,
                "note": plain_note,
            }
        )

        with pytest.raises(StoredDataError) as find_one_caught:
            await PlainStoredAccount.find_one({"_id": bad_plain_id})
        find_cause = _assert_stored_cause_scrubbed(
            find_one_caught.value,
            model_name="PlainStoredAccount",
            collection_name=collection_name,
            doc_id=bad_plain_id,
            field="name",
            error_kind="missing",
            secrets=(plain_note, bad_age),
        )
        assert len(find_cause.errors()) == 2

        with pytest.raises(StoredDataError) as iter_caught:
            async for _ in PlainStoredAccount.find({"_id": bad_plain_id}):
                pass
        iter_cause = _assert_stored_cause_scrubbed(
            iter_caught.value,
            model_name="PlainStoredAccount",
            collection_name=collection_name,
            doc_id=bad_plain_id,
            field="name",
            error_kind="missing",
            secrets=(plain_note, bad_age),
        )
        iter_errors = iter_cause.errors()
        assert len(iter_errors) == 2
        assert {(e["loc"], e["type"]) for e in iter_errors} == {
            (("name",), "missing"),
            (("age",), "int_parsing"),
        }


async def test_on_error_collect_row_error_scrubs_stored_row_secrets() -> None:
    bad_secret = "SUPER-SECRET-COLLECT-999"
    valid_secret = "VALID-COLLECT-SECRET-111"

    async with init(StoredSecretAccount):
        collection = StoredSecretAccount.beanie_model.pymongo_collection()
        valid_id = ObjectId()
        bad_id = ObjectId()
        await collection.insert_many(
            [
                {"_id": valid_id, "name": "ok", "token": valid_secret},
                {"_id": bad_id, "token": bad_secret},
            ]
        )

        result = await StoredSecretAccount.find(
            on_error=OnError.COLLECT
        ).to_list()
        assert len(result.documents) == 1
        assert result.documents[0].id == valid_id
        assert len(result.errors) == 1

        row_error = result.errors[0]
        assert row_error.id == bad_id
        assert row_error.hint
        assert ".raw()" in row_error.hint
        assert str(bad_id) in row_error.hint
        assert bad_secret not in row_error.hint
        assert isinstance(row_error.error, ValidationError)
        _assert_validation_error_scrubbed(
            row_error.error, bad_secret, str(bad_id)
        )
        assert bad_secret not in repr(row_error)
        errors = row_error.error.errors()
        assert len(errors) == 1
        assert errors[0]["loc"] == ("name",)
        assert errors[0]["type"] == "missing"
        assert errors[0]["msg"] == "Field required"
