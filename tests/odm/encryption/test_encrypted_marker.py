"""Unit tests for the Encrypted marker, algorithms, QueryRange, Sensitive
values, and JSON schema generation."""

import copy
import dataclasses
import json
import pickle
from datetime import UTC, datetime
from typing import Annotated

import pytest
from pydantic import BaseModel, SecretStr, ValidationError

import beanie._encryption._rows as rows
from beanie import Document
from beanie._odm.fields.sensitive import Mark, sensitive_fields
from beanie.exceptions import UsageError
from beanie.fields import (
    AesGcm256,
    AesGcmSiv,
    AesSiv,
    ChaCha20Poly1305,
    Encrypted,
    MongoQueryable,
    QueryRange,
    Search,
    Sensitive,
)
from beanie.platform.introspection import (
    sensitive_fields as report_sensitive_fields,
)
from beanie.platform.introspection._description import describe_models

pytestmark = pytest.mark.unit

ALGORITHMS = [AesGcm256, ChaCha20Poly1305, AesGcmSiv, AesSiv]
SECRET = "plain-secret-value"


class Account(BaseModel):
    password: Annotated[str, Encrypted(AesGcm256())]
    card: Annotated[str, Encrypted(AesSiv())]
    token: Annotated[str, Encrypted(ChaCha20Poly1305(), key="tokens")]


class Person(Document):
    name: str
    password: Annotated[str, Encrypted(AesGcm256())]
    card: Annotated[str, Encrypted(AesSiv())]
    token: Annotated[str, Encrypted(ChaCha20Poly1305(), key="tokens")]
    age: Annotated[int, Encrypted(AesGcmSiv())] | None = None


class PaymentCard(BaseModel):
    pan: Annotated[str, Encrypted(AesSiv())]
    age: Annotated[int, Encrypted(AesGcm256())]
    plain: Sensitive[str]


def make_account() -> Account:
    return Account(password="p4ss", card="4111", token="tok")


def test_the_value_is_a_sensitive_and_shows_the_mask_only():
    account = make_account()
    assert isinstance(account.password, Sensitive)
    assert account.password.reveal() == "p4ss"
    for shown in (
        repr(account.password),
        str(account.password),
        f"{account.password}",
    ):
        assert "p4ss" not in shown
    assert str(account.password) == "[redacted]"
    assert "p4ss" not in repr(account)


def test_the_json_dumps_give_the_mask_while_python_dump_keeps_sensitive():
    account = make_account()
    assert json.loads(account.model_dump_json()) == {
        "password": "[redacted]",
        "card": "[redacted]",
        "token": "[redacted]",
    }
    assert account.model_dump(mode="json")["password"] == "[redacted]"
    assert "p4ss" not in account.model_dump_json()
    assert account.model_dump()["password"].reveal() == "p4ss"


def test_the_inner_type_is_checked_and_the_mask_text_refused():
    class Member(BaseModel):
        age: Annotated[int, Encrypted(AesGcmSiv())]

    assert Member(age="7").age.reveal() == 7
    with pytest.raises(ValidationError) as caught:
        Member(age=SECRET)
    assert SECRET not in str(caught.value)
    with pytest.raises(ValidationError):
        Member.model_validate_json('{"age": "[redacted]"}')
    with pytest.raises(ValidationError):
        Account(password="[redacted]", card="1", token="t")


def test_the_value_copies_and_pickles_without_a_marker():
    value = make_account().password
    assert value == "p4ss"
    for again in (
        copy.copy(value),
        copy.deepcopy(value),
        pickle.loads(pickle.dumps(value)),
    ):
        assert type(again) is Sensitive
        assert again.reveal() == "p4ss"
        assert again == value


def test_encrypted_without_an_algorithm_is_the_default_algorithm():
    assert Encrypted().algorithm == AesGcm256()


def test_the_marker_is_frozen_data_with_repr():
    marker = Encrypted(AesSiv(), key="cards")
    assert marker.algorithm == AesSiv()
    assert marker.key == "cards"
    assert Encrypted(AesSiv(), key="cards") == marker
    assert hash(Encrypted(AesSiv(), key="cards")) == hash(marker)
    assert Encrypted().key is None
    assert repr(AesSiv()) == "AesSiv()"
    assert repr(Encrypted(AesGcm256())).startswith(
        "Encrypted(algorithm=AesGcm256()"
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        marker.key = "other"


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_each_algorithm_is_a_frozen_value_with_a_name(algorithm):
    assert algorithm() == algorithm()
    assert hash(algorithm()) == hash(algorithm())
    assert algorithm() not in [
        other() for other in ALGORITHMS if other is not algorithm
    ]
    assert algorithm().name == algorithm.__name__


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_each_algorithm_marker_is_in_the_mark_and_not_on_the_value(algorithm):
    class SecretHolder(BaseModel):
        value: Annotated[str, Encrypted(algorithm())]

    found = SecretHolder(value=SECRET)
    assert type(found.value) is Sensitive
    assert not hasattr(found.value, "marker")
    assert sensitive_fields(SecretHolder) == {
        "value": Mark(inner=str, marker=Encrypted(algorithm()))
    }


def test_the_marker_refuses_what_is_not_an_algorithm():
    with pytest.raises(UsageError) as caught:
        Encrypted("chacha20")
    assert "algorithm of Encrypted" in str(caught.value)
    assert "Encrypted(AesGcm256())" in (caught.value.beanie_hint or "")
    with pytest.raises(UsageError) as caught:
        Encrypted(AesGcm256, key="k")
    assert "algorithm of Encrypted" in str(caught.value)
    assert "not the class itself" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("key", ["", " ", "a" * 256, 5, b"k"])
def test_a_key_name_is_a_short_text(key):
    with pytest.raises(UsageError) as caught:
        Encrypted(key=key)
    assert "short printable text" in str(caught.value)
    assert 'key="tokens"' in (caught.value.beanie_hint or "")


def test_the_name_of_a_key_allows_dots_and_refuses_control_characters():
    assert Encrypted(key="app.tokens").key == "app.tokens"
    with pytest.raises(UsageError) as caught:
        Encrypted(key="bad\nname")
    assert "short printable text" in str(caught.value)
    assert 'key="tokens"' in (caught.value.beanie_hint or "")


def test_the_public_key_mode_is_reserved():
    with pytest.raises(UsageError) as caught:
        Encrypted(public_key=b"x" * 32)
    assert "not supported yet" in str(caught.value)
    assert "Encrypted(AesGcm256())" in (caught.value.beanie_hint or "")


def test_query_range_accepts_ordered_ints_and_datetimes():
    int_range = QueryRange(0, 150)
    assert int_range.min == 0
    assert int_range.max == 150
    assert int_range == QueryRange(0, 150)
    assert hash(int_range) == hash(QueryRange(0, 150))
    assert repr(int_range) == "QueryRange(min=0, max=150)"

    start = datetime(2020, 1, 1)
    end = datetime(2025, 1, 1)
    date_range = QueryRange(start, end)
    assert date_range.min == start
    assert date_range.max == end
    assert date_range != int_range


def test_query_range_accepts_full_bson_int64_bounds():
    low_only = QueryRange(-(2**63), 0)
    assert low_only.min == -(2**63)
    assert low_only.max == 0

    full = QueryRange(-(2**63), 2**63 - 1)
    assert full.min == -(2**63)
    assert full.max == 2**63 - 1

    with pytest.raises(UsageError) as caught_high:
        QueryRange(-(2**63), 2**63)
    assert "64-bit ints" in str(caught_high.value)
    assert "-2**63 and 2**63" in (caught_high.value.beanie_hint or "")

    with pytest.raises(UsageError) as caught_low:
        QueryRange(-(2**63) - 1, 2**63 - 1)
    assert "64-bit ints" in str(caught_low.value)
    assert "-2**63 and 2**63" in (caught_low.value.beanie_hint or "")


@pytest.mark.parametrize(
    "low, high, expected_text, expected_hint",
    [
        (10, 10, "below its high bound", "low < high"),
        (20, 10, "below its high bound", "low < high"),
        (
            datetime(2025, 1, 1),
            datetime(2025, 1, 1),
            "below its high bound",
            "low < high",
        ),
        (
            datetime(2026, 1, 1),
            datetime(2025, 1, 1),
            "below its high bound",
            "low < high",
        ),
        (True, 10, "two ints or two datetimes", "QueryRange(0, 150)"),
        (0, False, "two ints or two datetimes", "QueryRange(0, 150)"),
        (0.0, 10.0, "two ints or two datetimes", "QueryRange(0, 150)"),
        ("a", "z", "two ints or two datetimes", "QueryRange(0, 150)"),
        (
            0,
            datetime(2025, 1, 1),
            "two ints or two datetimes",
            "QueryRange(0, 150)",
        ),
        (0, 2**63, "64-bit ints", "-2**63 and 2**63"),
        (-(2**63) - 1, 0, "64-bit ints", "-2**63 and 2**63"),
    ],
)
def test_query_range_refuses_invalid_bounds(
    low, high, expected_text, expected_hint
):
    with pytest.raises(UsageError) as caught:
        QueryRange(low, high)
    assert expected_text in str(caught.value)
    assert expected_hint in (caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "low, high",
    [
        (datetime(2020, 1, 1), datetime(2021, 1, 1, tzinfo=UTC)),
        (datetime(2020, 1, 1, tzinfo=UTC), datetime(2021, 1, 1)),
    ],
)
def test_query_range_refuses_mixed_naive_and_aware_datetimes(low, high):
    with pytest.raises(UsageError) as caught:
        QueryRange(low, high)
    text = str(caught.value).lower()
    assert "naive" in text or "timezone" in text
    assert "Use either two naive or two timezone-aware datetimes." in (
        caught.value.beanie_hint or ""
    )


def test_mongo_queryable_accepts_search_or_query_range_and_refuses_others():
    eq = MongoQueryable(Search.EQUALITY)
    rng = MongoQueryable(QueryRange(0, 100))
    assert eq == MongoQueryable(Search.EQUALITY)
    assert hash(eq) == hash(MongoQueryable(Search.EQUALITY))
    assert eq != rng
    assert "Search.EQUALITY" in repr(eq)
    with pytest.raises(UsageError) as caught:
        MongoQueryable("equality")
    assert "kind of search" in str(caught.value)
    assert "Search.EQUALITY" in (caught.value.beanie_hint or "")


def test_two_fields_of_one_type_keep_their_own_markers():
    class CredentialPair(BaseModel):
        password: Annotated[str, Encrypted(AesGcm256())]
        card: Annotated[str, Encrypted(AesSiv())]
        backup_card: Annotated[str, Encrypted(AesSiv(), key="cards")]
        pin: Annotated[int, Encrypted(AesGcm256())]

    marks = sensitive_fields(CredentialPair)
    assert marks["password"].marker.algorithm == AesGcm256()
    assert marks["card"].marker.algorithm == AesSiv()
    assert marks["backup_card"].marker.key == "cards"
    pair = CredentialPair(
        password="one", card="two", backup_card="three", pin="3"
    )
    assert (
        type(pair.password)
        is type(pair.card)
        is type(pair.backup_card)
        is type(pair.pin)
        is Sensitive
    )
    assert pair.pin.reveal() == 3


def test_a_plain_and_an_encrypted_field_of_one_type_differ_in_the_mark_only():
    class MixedRecord(BaseModel):
        plain: Sensitive[str]
        sealed: Annotated[str, Encrypted()]

    marks = sensitive_fields(MixedRecord)
    assert marks["plain"].marker is None
    assert marks["sealed"].marker == Encrypted()
    assert marks["plain"].inner is marks["sealed"].inner is str


def test_the_plan_comes_from_the_annotation_of_a_model_class():
    plan = rows.plan_of(Person)
    algorithms = {place.field: place.marker.algorithm for place in plan.places}
    assert algorithms == {
        "password": AesGcm256(),
        "card": AesSiv(),
        "token": ChaCha20Poly1305(),
        "age": AesGcmSiv(),
    }
    keys = {place.field: place.marker.key for place in plan.places}
    assert keys["token"] == "tokens"
    assert keys["password"] is None


def test_encrypted_in_optional_list_and_unhashable_metadata_shapes():
    class OptionalShapes(BaseModel):
        note: Annotated[str, Encrypted()] | None = None
        tags: list[Annotated[str, Encrypted(AesSiv())]] = []
        count: Annotated[
            Annotated[int, {"unhashable": "metadata"}], Encrypted()
        ] = 0

    found = OptionalShapes(note="alpha", tags=["beta"], count=5)
    assert found.note.reveal() == "alpha"
    assert found.tags[0].reveal() == "beta"
    assert type(found.count) is Sensitive
    assert found.count.reveal() == 5
    assert OptionalShapes().note is None
    assert set(sensitive_fields(OptionalShapes)) >= {"note", "count"}


def test_introspection_describes_and_reports_encrypted_fields_as_sensitive():
    entry = next(
        model
        for model in describe_models([Person]).data["models"]
        if model["class"] == "Person"
    )
    fields = {field["name"]: field for field in entry["fields"]}
    for name in ("password", "card", "token", "age"):
        assert fields[name]["sensitive"] is True
    assert fields["name"]["sensitive"] is False

    reported = {row.field: row for row in report_sensitive_fields([Person])}
    assert {"password", "card", "token", "age"} <= set(reported)


def test_a_secret_str_field_next_to_an_encrypted_one_stays_plain():
    class ExternalSecret(BaseModel):
        api_key: SecretStr
        sealed: Annotated[str, Encrypted()]

    assert set(sensitive_fields(ExternalSecret)) == {"sealed"}
    assert isinstance(
        ExternalSecret(api_key="k", sealed="s").api_key, SecretStr
    )


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_the_schema_of_an_encrypted_field_is_the_one_of_a_sensitive_field(
    mode,
):
    properties = PaymentCard.model_json_schema(mode=mode)["properties"]
    assert properties["pan"] == properties["plain"] | {
        k: v for k, v in properties["pan"].items() if k == "title"
    }
    assert properties["pan"]["writeOnly"] is True


def test_the_input_and_output_json_schemas_match_sensitive_rules():
    input_props = PaymentCard.model_json_schema(mode="validation")[
        "properties"
    ]
    assert input_props["pan"]["type"] == "string"
    assert input_props["age"]["type"] == "integer"
    assert input_props["age"]["writeOnly"] is True

    output_props = PaymentCard.model_json_schema(mode="serialization")[
        "properties"
    ]
    assert output_props["age"]["format"] == "password"
