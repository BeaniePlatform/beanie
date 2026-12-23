"""Unit tests for introspection heuristics: sensitive field detection, enum
candidates, string formats, discriminator detection, and Sensitive[T] schema
marking."""

import enum
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ValidationError

from beanie import Document
from beanie.fields import Sensitive
from beanie.platform.introspection._heuristics import (
    is_sensitive,
    mark_paths,
    mark_sensitive,
    redact_metadata,
)
from beanie.platform.introspection._infer import (
    CollectionAccumulator,
    InferConfig,
)
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    Constraints,
    DiscriminatorHint,
    FieldSchema,
    Hints,
    ObjectType,
    Scalar,
)
from beanie.platform.introspection._models import from_models

pytestmark = pytest.mark.unit

LISTED_NAMES = (
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "private",
    "credential",
    "ssn",
    "card",
    "iban",
)

LISTED = InferConfig(sensitive_names=LISTED_NAMES)
STR = Scalar("string")


def infer(docs, *, complete=False, config=None):
    acc = CollectionAccumulator(LISTED if config is None else config)
    for doc in docs:
        acc.add(doc)
    return acc.finalize(complete=complete)


def field_named(shape, name):
    found = shape.root.field(name)
    assert found is not None, f"field {name!r} missing"
    return found


def make_field(name, *types, **kwargs):
    return FieldSchema(name, tuple(types), **kwargs)


def hidden_flags(node):
    return {field.name: field.hints.sensitive for field in node.fields}


# ---------------------------------------------------------------- sensitive


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "userPassword",
        "passwd",
        "api_key",
        "apiKey",
        "API-KEY",
        "Token",
        "access_token",
        "SECRET_KEY",
        "client_secret",
        "card_number",
        "iban",
        "ssn",
        "privateKey",
    ],
)
def test_sensitive_names_are_flagged(name):
    shape = infer([{name: "value"}])
    assert field_named(shape, name).hints.sensitive is True


@pytest.mark.parametrize("name", ["name", "status", "title", "total", "email"])
def test_ordinary_names_are_not_flagged(name):
    shape = infer([{name: "value"}])
    assert field_named(shape, name).hints.sensitive is False


def test_extra_sensitive_names_can_be_configured():
    config = InferConfig(sensitive_names=("salary",))
    shape = infer([{"salary": 1, "password": "x"}], config=config)
    assert field_named(shape, "salary").hints.sensitive is True
    assert field_named(shape, "password").hints.sensitive is False


def test_sensitivity_is_inherited_by_nested_fields():
    shape = infer([{"secrets": {"key": "x", "nested": {"pin": 1}}}])
    assert field_named(shape, "secrets").hints.sensitive is True
    (secrets,) = field_named(shape, "secrets").types
    assert isinstance(secrets, ObjectType)
    inner = secrets.field("key")
    deeper = secrets.field("nested")
    assert inner is not None
    assert deeper is not None
    assert inner.hints.sensitive is True
    assert deeper.hints.sensitive is True


def test_sensitivity_reaches_array_elements_and_maps():
    shape = infer([{"tokens": [{"value": "x"}]}])
    (array,) = field_named(shape, "tokens").types
    (element,) = array.items
    assert isinstance(element, ObjectType)
    inner = element.field("value")
    assert inner is not None
    assert inner.hints.sensitive is True


def test_sensitive_fields_never_get_enum_values_or_formats():
    docs = [{"password": "same", "email_token": "a@b.co"} for _ in range(80)]
    shape = infer(docs)
    for name in ("password", "email_token"):
        hints = field_named(shape, name).hints
        assert hints.sensitive is True
        assert hints.enum_values is None
        assert hints.format is None


def test_no_secret_value_survives_in_the_output():
    secret = "correct-horse-battery-staple"
    docs = [
        {"password": secret, "profile": {"api_key": secret}} for _ in range(80)
    ]
    shape = infer(docs)
    assert secret not in repr(shape)


# -------------------------------------------------------------------- enums


def status_docs(values, count=60):
    return [{"status": values[i % len(values)]} for i in range(count)]


def test_few_repeated_strings_become_an_enum_candidate():
    shape = infer(status_docs(["new", "paid", "shipped"]))
    assert field_named(shape, "status").hints.enum_values == (
        "new",
        "paid",
        "shipped",
    )


def test_enum_values_are_sorted():
    shape = infer(status_docs(["zeta", "alpha", "mid"]))
    assert field_named(shape, "status").hints.enum_values == (
        "alpha",
        "mid",
        "zeta",
    )


def test_too_few_documents_is_not_an_enum():
    shape = infer(status_docs(["new", "paid"], count=49))
    assert field_named(shape, "status").hints.enum_values is None
    shape = infer(status_docs(["new", "paid"], count=50))
    assert field_named(shape, "status").hints.enum_values == ("new", "paid")


def test_too_many_distinct_values_is_not_an_enum():
    assert (
        field_named(
            infer(status_docs([f"v{i}" for i in range(12)], count=120)),
            "status",
        ).hints.enum_values
        is not None
    )
    assert (
        field_named(
            infer(status_docs([f"v{i}" for i in range(13)], count=130)),
            "status",
        ).hints.enum_values
        is None
    )


def test_long_values_are_not_enums():
    shape = infer(status_docs(["x" * 41, "y"], count=60))
    assert field_named(shape, "status").hints.enum_values is None
    shape = infer(status_docs(["x" * 40, "y"], count=60))
    assert field_named(shape, "status").hints.enum_values is not None


def test_mixed_types_are_not_enums():
    docs = status_docs(["new", "paid"], count=60) + [{"status": 5}]
    assert field_named(infer(docs), "status").hints.enum_values is None


def test_nulls_do_not_prevent_an_enum():
    docs = status_docs(["new", "paid"], count=60) + [{"status": None}]
    assert field_named(infer(docs), "status").hints.enum_values == (
        "new",
        "paid",
    )


def test_nested_fields_can_be_enums():
    docs = [{"details": {"kind": "a" if i % 2 else "b"}} for i in range(60)]
    (details,) = field_named(infer(docs), "details").types
    assert isinstance(details, ObjectType)
    kind = details.field("kind")
    assert kind is not None
    assert kind.hints.enum_values == ("a", "b")


def test_array_elements_do_not_get_enum_hints():
    docs = [{"tags": ["a", "b"]} for _ in range(60)]
    assert field_named(infer(docs), "tags").hints.enum_values is None


def test_enum_detection_can_be_switched_off():
    config = InferConfig(detect_enums=False)
    shape = infer(status_docs(["new", "paid"]), config=config)
    assert field_named(shape, "status").hints.enum_values is None


def test_enum_limits_are_configurable():
    config = InferConfig(enum_max_values=2, enum_min_count=5)
    shape = infer(status_docs(["a", "b"], count=6), config=config)
    assert field_named(shape, "status").hints.enum_values == ("a", "b")
    shape = infer(status_docs(["a", "b", "c"], count=6), config=config)
    assert field_named(shape, "status").hints.enum_values is None


def test_enum_detection_survives_merging():
    docs = status_docs(["new", "paid", "shipped"], count=90)
    whole = infer(docs)
    left, right = CollectionAccumulator(), CollectionAccumulator()
    for doc in docs[:30]:
        left.add(doc)
    for doc in docs[30:]:
        right.add(doc)
    left.merge(right)
    assert left.finalize() == whole


def test_merging_can_exceed_the_enum_limit():
    left, right = CollectionAccumulator(), CollectionAccumulator()
    for doc in status_docs([f"a{i}" for i in range(8)], count=80):
        left.add(doc)
    for doc in status_docs([f"b{i}" for i in range(8)], count=80):
        right.add(doc)
    left.merge(right)
    assert field_named(left.finalize(), "status").hints.enum_values is None


# ------------------------------------------------------------------ formats


@pytest.mark.parametrize(
    "value,expected",
    [
        ("someone@example.com", "email"),
        ("https://example.com/a/b?c=1", "uri"),
        ("http://example.org/items", "uri"),
        ("123e4567-e89b-12d3-a456-426614174000", "uuid"),
        ("2026-01-31T12:30:00Z", "date-time"),
        ("2026-01-31T12:30:00.123+02:00", "date-time"),
        ("2026-01-31", "date"),
    ],
)
def test_string_formats_are_detected(value, expected):
    docs = [{"val": value.replace("someone", f"user{i}")} for i in range(10)]
    assert field_named(infer(docs), "val").hints.format == expected


@pytest.mark.parametrize(
    "value",
    ["plain text", "not-an-email@", "ftp//missing", "2026-13-45", "12345"],
)
def test_other_strings_have_no_format(value):
    docs = [{"val": f"{value}"} for _ in range(10)]
    assert field_named(infer(docs), "val").hints.format is None


def test_format_needs_nearly_all_values_to_match():
    docs = [{"val": f"u{i}@example.com"} for i in range(19)] + [
        {"val": "plain"}
    ]
    assert field_named(infer(docs), "val").hints.format == "email"
    docs = [{"val": f"u{i}@example.com"} for i in range(17)] + [
        {"val": "plain"},
        {"val": "plain"},
        {"val": "plain"},
    ]
    assert field_named(infer(docs), "val").hints.format is None


def test_format_needs_a_few_samples():
    docs = [{"val": f"u{i}@example.com"} for i in range(4)]
    assert field_named(infer(docs), "val").hints.format is None
    docs = [{"val": f"u{i}@example.com"} for i in range(5)]
    assert field_named(infer(docs), "val").hints.format == "email"


def test_non_strings_have_no_format():
    assert field_named(infer([{"val": 1}] * 10), "val").hints.format is None


def test_format_detection_can_be_switched_off():
    config = InferConfig(detect_formats=False)
    docs = [{"val": f"u{i}@example.com"} for i in range(10)]
    assert field_named(infer(docs, config=config), "val").hints.format is None


def test_very_long_strings_are_not_inspected():
    docs = [{"val": "a" * 5000 + "@example.com"} for _ in range(10)]
    assert field_named(infer(docs), "val").hints.format is None


# ------------------------------------------------------------ discriminator


def payment_docs(count=60):
    docs = []
    for i in range(count):
        if i % 2:
            docs.append({"kind": "card", "last4": "1234", "brand": "visa"})
        else:
            docs.append({"kind": "bank", "iban": "DE00", "bic": "ABC"})
    return docs


def test_a_field_that_splits_the_shapes_is_reported():
    shape = infer(payment_docs())
    assert shape.discriminator is not None
    assert shape.discriminator.field == "kind"
    assert shape.discriminator.values == ("bank", "card")


def test_a_field_that_does_not_split_shapes_is_not_a_discriminator():
    docs = [
        {"kind": "a" if i % 2 else "b", "same": 1, "fields": 2}
        for i in range(60)
    ]
    assert infer(docs).discriminator is None


def test_noisy_optional_fields_are_not_a_discriminator():
    docs = []
    for i in range(80):
        doc = {"kind": "a" if i % 2 else "b"}
        for bit in range(6):
            if (i >> bit) & 1:
                doc[f"opt{bit}"] = 1
        docs.append(doc)
    assert infer(docs).discriminator is None


def test_high_cardinality_fields_are_not_discriminators():
    docs = [{"name": f"n{i}", "x": i % 2, f"f{i % 2}": 1} for i in range(60)]
    assert infer(docs).discriminator is None


def test_a_single_value_is_not_a_discriminator():
    docs = [{"kind": "only", "count": 1} for _ in range(40)]
    assert infer(docs).discriminator is None


def test_discriminator_must_be_present_nearly_everywhere():
    docs = payment_docs(60) + [{"last4": "1"} for _ in range(30)]
    assert infer(docs).discriminator is None


def test_too_few_documents_is_not_enough():
    assert infer(payment_docs(10)).discriminator is None


def test_sensitive_fields_are_never_discriminators():
    docs = []
    for i in range(60):
        value = "x" if i % 2 else "y"
        docs.append(
            {"token": value, **({"left": 1} if i % 2 else {"right": 1})}
        )
    assert infer(docs).discriminator is None


def test_discriminator_detection_can_be_switched_off():
    config = InferConfig(detect_discriminator=False)
    assert infer(payment_docs(), config=config).discriminator is None


def test_discriminator_survives_merging():
    docs = payment_docs(80)
    left, right = CollectionAccumulator(), CollectionAccumulator()
    for doc in docs[:30]:
        left.add(doc)
    for doc in docs[30:]:
        right.add(doc)
    left.merge(right)
    assert left.finalize().discriminator == infer(docs).discriminator


def test_memory_for_signatures_is_bounded():
    config = InferConfig(max_signatures=20)
    docs = [{f"unique_{i}": 1, "kind": "a"} for i in range(500)]
    shape = infer(docs, config=config)
    assert shape.discriminator is None
    assert shape.documents == 500


# ---------------------------------------------- is_sensitive / mark_sensitive


def test_a_name_matches_whatever_its_case_and_separators():
    assert is_sensitive("API-KEY", LISTED_NAMES) is True
    assert is_sensitive("apiKey", LISTED_NAMES) is True
    assert is_sensitive("pass_word", ["password"]) is True
    assert is_sensitive("title", LISTED_NAMES) is False


def test_an_empty_pattern_matches_nothing():
    assert is_sensitive("anything", [""]) is False


def test_everything_inside_a_sensitive_object_is_sensitive():
    inner = ObjectType(
        fields=(make_field("number", STR), make_field("holder", STR))
    )
    root = ObjectType(
        fields=(make_field("card", inner), make_field("title", STR))
    )
    marked = mark_sensitive(root, LISTED_NAMES)
    assert hidden_flags(marked) == {"card": True, "title": False}
    (card_type,) = marked.fields[0].types
    assert hidden_flags(card_type) == {"number": True, "holder": True}


def test_a_name_inside_an_object_marks_only_that_field():
    inner = ObjectType(
        fields=(make_field("token", STR), make_field("city", STR))
    )
    root = ObjectType(fields=(make_field("profile", inner),))
    marked = mark_sensitive(root, LISTED_NAMES)
    assert hidden_flags(marked) == {"profile": False}
    (profile_type,) = marked.fields[0].types
    assert hidden_flags(profile_type) == {"token": True, "city": False}


def test_the_objects_in_a_sensitive_array_are_sensitive_too():
    item = ObjectType(fields=(make_field("value", STR),))
    root = ObjectType(
        fields=(make_field("credentials", ArrayType(items=(item,))),)
    )
    marked = mark_sensitive(root, LISTED_NAMES)
    assert hidden_flags(marked) == {"credentials": True}
    (array,) = marked.fields[0].types
    (item_type,) = array.items
    assert hidden_flags(item_type) == {"value": True}


def test_the_objects_in_a_plain_array_are_marked_by_their_own_names():
    item = ObjectType(
        fields=(make_field("secret", STR), make_field("label", STR))
    )
    root = ObjectType(
        fields=(make_field("entries", ArrayType(items=(item,))),)
    )
    marked = mark_sensitive(root, LISTED_NAMES)
    (array,) = marked.fields[0].types
    (item_type,) = array.items
    assert hidden_flags(item_type) == {"secret": True, "label": False}


def test_a_field_that_was_flagged_before_stays_flagged():
    flagged = make_field("harmless", STR)
    flagged = FieldSchema(
        "harmless",
        (STR,),
        hints=flagged.hints.__class__(sensitive=True),
    )
    marked = mark_sensitive(ObjectType(fields=(flagged,)), ["nothing"])
    assert hidden_flags(marked) == {"harmless": True}


def test_mark_sensitive_and_mark_paths_clear_validator_constraints_and_enum_hints():
    secret_field = FieldSchema(
        "api_key",
        (STR,),
        constraints=Constraints(
            enum=("secret-alpha", "secret-beta"),
            pattern="^secret-",
            raw='{"const":"secret-gamma"}',
        ),
        hints=Hints(enum_values=("secret-alpha", "secret-beta")),
    )
    nested_pin = FieldSchema(
        "pin",
        (STR,),
        constraints=Constraints(
            enum=("pin-111", "pin-222"),
            pattern="^pin-",
            raw='{"const":"pin-333"}',
        ),
        hints=Hints(enum_values=("pin-111", "pin-222")),
    )
    vault_field = FieldSchema("vault", (ObjectType(fields=(nested_pin,)),))
    public_field = FieldSchema(
        "status",
        (STR,),
        constraints=Constraints(enum=("open", "closed"), pattern="^[a-z]+$"),
        hints=Hints(enum_values=("open", "closed")),
    )
    root = ObjectType(fields=(secret_field, vault_field, public_field))

    marked = mark_sensitive(root, LISTED_NAMES)
    secret_out = marked.field("api_key")
    public_out = marked.field("status")
    assert secret_out is not None
    assert public_out is not None
    assert secret_out.hints.sensitive is True
    assert secret_out.hints.enum_values is None
    assert secret_out.constraints.enum is None
    assert secret_out.constraints.pattern is None
    assert secret_out.constraints.raw is None
    assert "secret-alpha" not in repr(secret_out)
    assert "secret-beta" not in repr(secret_out)
    assert "secret-gamma" not in repr(secret_out)
    assert public_out.constraints.enum == ("open", "closed")
    assert public_out.constraints.pattern == "^[a-z]+$"
    assert public_out.hints.enum_values == ("open", "closed")

    by_path = mark_paths(root, {"vault"})
    vault_out = by_path.field("vault")
    assert vault_out is not None
    assert vault_out.hints.sensitive is True
    (vault_obj,) = vault_out.types
    assert isinstance(vault_obj, ObjectType)
    pin_out = vault_obj.field("pin")
    assert pin_out is not None
    assert pin_out.hints.sensitive is True
    assert pin_out.hints.enum_values is None
    assert pin_out.constraints.enum is None
    assert pin_out.constraints.pattern is None
    assert pin_out.constraints.raw is None
    assert "pin-111" not in repr(by_path)
    assert by_path.field("status").constraints.enum == ("open", "closed")


def test_redact_metadata_handles_nested_json_schema_items_and_combinators():
    validator = {
        "$jsonSchema": {
            "bsonType": "object",
            "properties": {
                "entries": {
                    "bsonType": "array",
                    "items": {
                        "bsonType": "object",
                        "properties": {
                            "token": {
                                "bsonType": "string",
                                "enum": ["item-secret-1"],
                            },
                            "label": {
                                "bsonType": "string",
                                "enum": ["public-tag"],
                            },
                        },
                    },
                },
                "choice": {
                    "anyOf": [
                        {
                            "bsonType": "object",
                            "properties": {
                                "password": {
                                    "bsonType": "string",
                                    "pattern": "^pw-secret",
                                }
                            },
                        }
                    ]
                },
            },
        }
    }
    redacted = redact_metadata(validator, LISTED_NAMES)
    assert "item-secret-1" not in repr(redacted)
    assert "^pw-secret" not in repr(redacted)
    assert "public-tag" in repr(redacted)
    assert (
        "token"
        in redacted["$jsonSchema"]["properties"]["entries"]["items"][
            "properties"
        ]
    )
    assert redact_metadata(validator, ()) == validator


def test_discriminator_is_detected_when_enum_detection_is_disabled():
    config = InferConfig(detect_enums=False, detect_discriminator=True)
    docs = payment_docs(60)
    shape = infer(docs, config=config)
    assert shape.discriminator == DiscriminatorHint(
        field="kind", values=("bank", "card")
    )
    assert field_named(shape, "kind").hints.enum_values is None

    left = CollectionAccumulator(config)
    right = CollectionAccumulator(config)
    left.add_many(docs[:30])
    right.add_many(docs[30:])
    left.merge(right)
    merged = left.finalize()
    assert merged.discriminator == DiscriminatorHint(
        field="kind", values=("bank", "card")
    )
    assert field_named(merged, "kind").hints.enum_values is None


@pytest.mark.parametrize(
    "field_name, kwargs",
    [
        ("max_depth", {"max_depth": 0}),
        ("max_depth", {"max_depth": -1}),
        ("max_fields_per_object", {"max_fields_per_object": 0}),
        ("dynamic_key_threshold", {"dynamic_key_threshold": 0}),
        ("dynamic_presence_threshold", {"dynamic_presence_threshold": -0.1}),
        ("dynamic_presence_threshold", {"dynamic_presence_threshold": 1.1}),
        ("enum_max_values", {"enum_max_values": 0}),
        ("enum_max_length", {"enum_max_length": 0}),
        ("enum_min_count", {"enum_min_count": 0}),
        ("format_min_samples", {"format_min_samples": 0}),
        ("format_threshold", {"format_threshold": 0.0}),
        ("format_threshold", {"format_threshold": 1.5}),
        ("format_max_checked", {"format_max_checked": 0}),
        ("discriminator_purity", {"discriminator_purity": 0.0}),
        ("discriminator_purity", {"discriminator_purity": 1.5}),
        ("discriminator_min_documents", {"discriminator_min_documents": 0}),
        ("discriminator_min_presence", {"discriminator_min_presence": 0.0}),
        ("discriminator_min_presence", {"discriminator_min_presence": 1.5}),
        ("max_signatures", {"max_signatures": 0}),
        ("unknown_option", {"unknown_option": 1}),
    ],
)
def test_infer_config_rejects_out_of_bounds_and_unknown_fields(
    field_name, kwargs
):
    with pytest.raises(ValidationError) as caught:
        InferConfig(**kwargs)
    errors = caught.value.errors()
    assert any(field_name in err["loc"] for err in errors)
    assert field_name in str(caught.value)


def test_infer_config_accepts_valid_boundaries_and_is_frozen_pydantic_model():
    config = InferConfig(
        dynamic_presence_threshold=0.0,
        format_threshold=1.0,
        discriminator_purity=1.0,
        discriminator_min_presence=1.0,
    )
    assert config.dynamic_presence_threshold == 0.0
    assert (
        InferConfig(dynamic_presence_threshold=1.0).dynamic_presence_threshold
        == 1.0
    )
    mutable: Any = config
    with pytest.raises(ValidationError) as caught:
        mutable.max_depth = 4
    assert any("max_depth" in err["loc"] for err in caught.value.errors())


# ------------------------------------------- Sensitive[T] in model schema IR


class BillingPart(BaseModel):
    number: Sensitive[str]
    kind: str


class Customer(Document):
    name: str
    email: Sensitive[str]
    billing: BillingPart
    notes: list[BillingPart] = []


def _schema_fields_of(schema, collection):
    root = next(c for c in schema.collections if c.name == collection).root
    return {field.name: field for field in root.fields}


def test_a_marked_field_is_sensitive_in_the_schema():
    schema = from_models([Customer])
    fields = _schema_fields_of(schema, "Customer")
    assert fields["email"].hints.sensitive is True
    assert fields["name"].hints.sensitive is False
    assert fields["billing"].hints.sensitive is False


def test_a_marked_field_of_a_nested_model_is_sensitive_there():
    fields = _schema_fields_of(from_models([Customer]), "Customer")
    nested = fields["billing"].types[0]
    marks = {f.name: f.hints.sensitive for f in nested.fields}
    assert marks == {"number": True, "kind": False}


def test_a_marked_field_in_a_list_of_models_is_sensitive_too():
    fields = _schema_fields_of(from_models([Customer]), "Customer")
    items = fields["notes"].types[0].items[0]
    assert {f.name: f.hints.sensitive for f in items.fields}["number"] is True


def test_a_marked_field_keeps_no_enum_hint():
    class Clearance(enum.StrEnum):
        restricted = "restricted"
        classified = "classified"

    class Choice(Document):
        public_level: Literal["low", "high"]
        secret_level: Sensitive[Literal["low", "high"]]
        secret_clearance: Sensitive[Clearance]

    fields = _schema_fields_of(from_models([Choice]), "Choice")
    assert fields["public_level"].types == (STR,)
    assert fields["public_level"].hints.enum_values == ("high", "low")
    assert fields["secret_level"].types == (STR,)
    assert fields["secret_level"].hints.sensitive is True
    assert fields["secret_level"].hints.enum_values is None
    assert fields["secret_clearance"].types == (STR,)
    assert fields["secret_clearance"].hints.sensitive is True
    assert fields["secret_clearance"].hints.enum_values is None


class ApiToken(Sensitive[str]):
    pass


class SecretDetailPart(BaseModel):
    issuer: str


class VaultRecord(Document):
    secret_text: Sensitive[str]
    pin_code: Sensitive[int]
    recovery_email: Sensitive[str] | None = None
    optional_pin: Sensitive[int | None] = None
    backup_codes: Sensitive[list[int]]
    api_token: ApiToken
    detail: Sensitive[SecretDetailPart]
    raw_secret: Sensitive


def test_sensitive_preserves_inner_bson_types_and_nullability():
    fields = _schema_fields_of(from_models([VaultRecord]), "VaultRecord")

    assert fields["secret_text"].types == (STR,)
    assert fields["secret_text"].nullable is False
    assert fields["secret_text"].hints.sensitive is True

    assert fields["pin_code"].types == (Scalar("int"),)
    assert fields["pin_code"].nullable is False
    assert fields["pin_code"].hints.sensitive is True

    assert fields["recovery_email"].types == (STR,)
    assert fields["recovery_email"].nullable is True
    assert fields["recovery_email"].required is False
    assert fields["recovery_email"].hints.sensitive is True

    assert fields["optional_pin"].types == (Scalar("int"),)
    assert fields["optional_pin"].nullable is True
    assert fields["optional_pin"].hints.sensitive is True

    assert fields["backup_codes"].types == (ArrayType(items=(Scalar("int"),)),)
    assert fields["backup_codes"].hints.sensitive is True

    assert fields["api_token"].types == (STR,)
    assert fields["api_token"].hints.sensitive is True

    (detail_type,) = fields["detail"].types
    assert isinstance(detail_type, ObjectType)
    assert detail_type.field("issuer").types == (STR,)
    assert fields["detail"].hints.sensitive is True

    assert fields["raw_secret"].types == (AnyType(),)
    assert fields["raw_secret"].hints.sensitive is True
