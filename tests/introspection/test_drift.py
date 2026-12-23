"""Feature tests for model-description drift (`compare_descriptions`),
index-drift edges, and collection `$jsonSchema` validator drift against a real
MongoDB database."""

import copy
import enum
from dataclasses import replace
from decimal import Decimal
from typing import Literal

import pytest
from pydantic import Field

from beanie import Document
from beanie._odm.utils.init import schema as init_schema
from beanie.exceptions import IntrospectionError, ModelDescriptionError
from beanie.fields import Link, Sensitive
from beanie.platform.introspection._description import describe_models
from beanie.platform.introspection._diff import diff_schemas
from beanie.platform.introspection._drift import compare_descriptions
from beanie.platform.introspection._inspector import (
    INDEXES_UNKNOWN_NOTE,
    _to_json,
    inspect_collection,
)
from beanie.platform.introspection._ir import (
    CollectionSchema,
    IndexSpec,
    ObjectType,
)
from beanie.platform.introspection._models import from_models
from tests.support.database import init, scratch_database

pytestmark = pytest.mark.feature


# ------------------------------------------------------------------ description drift models


class Customer(Document):
    name: str

    class Settings:
        name = "customers"


class Order(Document):
    qty: int
    note: str = "x"
    customer: Link[Customer]
    status: Literal["new", "done"] = "new"
    total: Decimal

    class Settings:
        name = "orders"
        use_soft_delete = False


class PlainDoc(Document):
    name: str


class LockedDoc(Document):
    name: Sensitive[str]


def described(*models):
    return describe_models(list(models)).data


def make_vip_customer():
    class Customer(Document):
        name: str
        vip: bool = False

        class Settings:
            name = "customers"

    return Customer


def make_order(
    *,
    float_total: bool = False,
    alias_total: bool = False,
    sensitive_note: bool = False,
    soft_delete: bool = False,
    extra_field: bool = False,
    link_target=None,
):
    target = link_target or Customer
    total_type = float if float_total else Decimal

    if extra_field:

        class Order(Document):
            qty: int
            note: str = "x"
            customer: Link[target]
            status: Literal["new", "done"] = "new"
            total: Decimal
            extra: int = 0

            class Settings:
                name = "orders"
                use_soft_delete = False

        return Order

    if alias_total:

        class Order(Document):
            qty: int
            note: str = "x"
            customer: Link[target]
            status: Literal["new", "done"] = "new"
            total: Decimal = Field(alias="amount")

            class Settings:
                name = "orders"
                use_soft_delete = False

        return Order

    if sensitive_note:

        class Order(Document):
            qty: int
            note: Sensitive[str] = "x"
            customer: Link[target]
            status: Literal["new", "done"] = "new"
            total: Decimal

            class Settings:
                name = "orders"
                use_soft_delete = False

        return Order

    if soft_delete:

        class Order(Document):
            qty: int
            note: str = "x"
            customer: Link[target]
            status: Literal["new", "done"] = "new"
            total: Decimal

            class Settings:
                name = "orders"
                use_soft_delete = True

        return Order

    class Order(Document):
        qty: int
        note: str = "x"
        customer: Link[target]
        status: Literal["new", "done"] = "new"
        total: total_type

        class Settings:
            name = "orders"
            use_soft_delete = False

    return Order


# ------------------------------------------------------------------ description drift tests


def test_equal_and_missing_or_extra_models_in_description_drift():
    admin = described(Order, Customer)
    image = described(Order, Customer)
    assert compare_descriptions(admin, image) == []

    assert compare_descriptions(admin, described(Customer)) == [
        "Order: the image has no such model"
    ]
    assert compare_descriptions(described(Customer), admin) == [
        "Order: the image has a model that the admin does not have"
    ]


def test_field_type_missing_extra_alias_sensitive_and_setting_drift():
    assert compare_descriptions(
        described(Order, Customer),
        described(make_order(float_total=True), Customer),
    ) == ["Order.total: the admin has decimal, the image has float"]

    with_extra = described(make_order(extra_field=True), Customer)
    base = described(Order, Customer)
    assert compare_descriptions(with_extra, base) == [
        "Order.extra: the image has no such field"
    ]
    assert compare_descriptions(base, with_extra) == [
        "Order.extra: the image has a field that the admin does not have"
    ]

    [alias_line] = compare_descriptions(
        described(make_order(alias_total=True), Customer), base
    )
    assert alias_line.startswith("Order.total:")
    assert "alias" in alias_line

    [sens_line] = compare_descriptions(
        described(make_order(sensitive_note=True), Customer), base
    )
    assert "Order.note" in sens_line
    assert "sensitive" in sens_line

    [soft_line] = compare_descriptions(
        described(make_order(soft_delete=True), Customer), base
    )
    assert soft_line.startswith("Order:")
    assert "use_soft_delete" in soft_line
    assert "the admin has True, the image has False" in soft_line


def test_beanie_version_format_multiple_differences_links_and_bad_input():
    admin = described(Order, Customer)

    [ver_line] = compare_descriptions(admin, {**admin, "beanie": "9.9"})
    assert "beanie" in ver_line
    assert "9.9" in ver_line
    assert "update the notebook image" in ver_line

    [fmt_line] = compare_descriptions(admin, {**admin, "v": 99})
    assert "format" in fmt_line

    many = compare_descriptions(
        described(make_order(extra_field=True), Customer),
        described(make_order(float_total=True), Customer),
    )
    assert len(many) == 2
    assert many == sorted(many)

    wider = make_vip_customer()
    lines = compare_descriptions(
        described(make_order(link_target=wider), wider), admin
    )
    assert "Customer.vip: the image has no such field" in lines

    assert compare_descriptions(described(PlainDoc), described(PlainDoc)) == []
    assert (
        compare_descriptions(
            copy.deepcopy(described(LockedDoc)), described(LockedDoc)
        )
        == []
    )


@pytest.mark.parametrize("bad", [None, [], "x", {"models": []}])
def test_non_description_input_is_reported_without_crashing(bad):
    lines = compare_descriptions(described(Order, Customer), bad)
    assert len(lines) == 1
    assert "description" in lines[0]


@pytest.mark.parametrize(
    "bad_model, expected_detail",
    [
        ({"class": "Order", "fields": [{"type": {"k": "str"}}]}, "name"),
        ({"class": "Order", "fields": [{"name": "note"}]}, "note"),
        (
            {"class": "Order", "fields": [{"name": "note", "type": "str"}]},
            "note",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "list"}}],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {"name": "note", "type": {"k": "list", "of": "str"}}
                ],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {
                        "name": "note",
                        "type": {"k": "dict", "key": {"k": "str"}},
                    }
                ],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {"name": "note", "type": {"k": "dict", "of": {"k": "str"}}}
                ],
            },
            "key",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {
                        "name": "note",
                        "type": {"k": "union", "of": "not-a-list"},
                    }
                ],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "tuple"}}],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "vartuple"}}],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "link"}}],
            },
            "to",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "backlink"}}],
            },
            "to",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "enum"}}],
            },
            "name",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {
                        "name": "note",
                        "type": {"k": "enum", "name": "Status"},
                    }
                ],
            },
            "members",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {
                        "name": "note",
                        "type": {
                            "k": "enum",
                            "name": "Status",
                            "members": [["A", "a"]],
                        },
                    }
                ],
            },
            "base",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "model"}}],
            },
            "name",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "literal"}}],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [{"name": "note", "type": {"k": "custom"}}],
            },
            "name",
        ),
        ({"class": "Order", "fields": "not-a-list"}, "fields"),
        (
            {"class": "Order", "settings": ["not-a-mapping"], "fields": []},
            "settings",
        ),
        (
            {"class": "Order", "generic": "not-a-mapping", "fields": []},
            "generic",
        ),
        (
            {
                "class": "Order",
                "generic": {"origin": "Box", "args": [{"k": "list"}]},
                "fields": [],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "generic": {"origin": "Box", "args": ["bad"]},
                "fields": [],
            },
            "generic",
        ),
        ({"class": 123, "fields": []}, "class"),
        (
            {"class": "Order", "fields": [{"name": "note", "type": {}}]},
            "note",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {
                        "name": "note",
                        "type": {
                            "k": "dict",
                            "key": {"k": "str"},
                            "of": {"k": "list"},
                        },
                    }
                ],
            },
            "of",
        ),
        (
            {
                "class": "Order",
                "fields": [
                    {
                        "name": "note",
                        "type": {"k": "union", "of": [{"k": "str"}, "bad"]},
                    }
                ],
            },
            "of",
        ),
        (
            {"class": "ExtraOnly", "fields": [{"name": "broken"}]},
            "ExtraOnly",
        ),
    ],
)
def test_malformed_description_raises_model_description_error(
    bad_model, expected_detail
):
    admin = described(Order, Customer)
    malformed = {
        "v": admin["v"],
        "beanie": admin["beanie"],
        "models": [bad_model],
    }
    with pytest.raises(ModelDescriptionError) as caught:
        compare_descriptions(admin, malformed)
    assert expected_detail in str(caught.value)
    assert "describe_models" in caught.value.beanie_hint


def test_malformed_expected_description_also_raises_model_description_error():
    image = described(Order, Customer)
    bad_expected = {
        "v": image["v"],
        "beanie": image["beanie"],
        "models": [{"class": "Order", "fields": [{"name": "note"}]}],
    }
    with pytest.raises(ModelDescriptionError) as caught:
        compare_descriptions(bad_expected, image)
    assert "Order" in str(caught.value)
    assert "note" in str(caught.value)
    assert "describe_models" in caught.value.beanie_hint


def make_admin_ticket():
    class Status(enum.StrEnum):
        OPEN = "open"
        CLOSED = "closed"

    class Ticket(Document):
        status: Status
        history: list[Status] = []

        class Settings:
            name = "tickets"

    return Ticket


def make_image_ticket():
    class Status(enum.StrEnum):
        OPEN = "open"
        PENDING = "pending"

    class Ticket(Document):
        status: Status
        history: list[Status] = []

        class Settings:
            name = "tickets"

    return Ticket


def make_revalued_ticket():
    class Status(enum.StrEnum):
        OPEN = "opened"
        CLOSED = "closed"

    class Ticket(Document):
        status: Status
        history: list[Status] = []

        class Settings:
            name = "tickets"

    return Ticket


def make_plain_enum_ticket():
    class Status(enum.Enum):
        OPEN = "open"

    class Ticket(Document):
        status: Status

        class Settings:
            name = "tickets"

    return Ticket


def make_str_enum_ticket():
    class Status(enum.StrEnum):
        OPEN = "open"

    class Ticket(Document):
        status: Status

        class Settings:
            name = "tickets"

    return Ticket


def test_enum_member_drift_reports_concrete_member_differences():
    lines = compare_descriptions(
        described(make_admin_ticket()), described(make_image_ticket())
    )
    status_line = next(
        line for line in lines if line.startswith("Ticket.status:")
    )
    admin_part, image_part = status_line.split(", the image has ", 1)
    assert admin_part != f"Ticket.status: the admin has {image_part}"
    assert "CLOSED" in status_line or "closed" in status_line
    assert "PENDING" in status_line or "pending" in status_line

    history_line = next(
        line for line in lines if line.startswith("Ticket.history:")
    )
    h_admin, h_image = history_line.split(", the image has ", 1)
    assert h_admin != f"Ticket.history: the admin has {h_image}"

    value_lines = compare_descriptions(
        described(make_admin_ticket()), described(make_revalued_ticket())
    )
    revalued_line = next(
        line for line in value_lines if line.startswith("Ticket.status:")
    )
    v_admin, v_image = revalued_line.split(", the image has ", 1)
    assert v_admin != f"Ticket.status: the admin has {v_image}"
    assert "open" in revalued_line
    assert "opened" in revalued_line


def test_enum_base_drift_reports_concrete_base_difference():
    [line] = compare_descriptions(
        described(make_plain_enum_ticket()), described(make_str_enum_ticket())
    )
    admin_part, image_part = line.split(", the image has ", 1)
    assert admin_part != f"Ticket.status: the admin has {image_part}"
    assert "plain" in line
    assert "str" in line


def test_generic_and_settings_dict_drift_format_human_readable_differences():
    base = described(PlainDoc)
    admin = copy.deepcopy(base)
    image = copy.deepcopy(base)
    admin["models"][0]["generic"] = {
        "name": "Box[int]",
        "origin": "Box",
        "args": [{"k": "int"}],
    }
    image["models"][0]["generic"] = {
        "name": "Box[str]",
        "origin": "Box",
        "args": [{"k": "str"}],
    }
    admin["models"][0]["settings"]["timeseries"] = {
        "time_field": "ts",
        "granularity": "seconds",
    }
    image["models"][0]["settings"]["timeseries"] = {
        "time_field": "ts",
        "granularity": "minutes",
    }
    lines = compare_descriptions(admin, image)
    generic_line = next(line for line in lines if "generic" in line)
    assert "Box[int]" in generic_line
    assert "Box[str]" in generic_line
    assert "{'k':" not in generic_line

    ts_line = next(line for line in lines if "timeseries" in line)
    assert "granularity" in ts_line
    assert "seconds" in ts_line
    assert "minutes" in ts_line
    assert "{'granularity':" not in ts_line
    assert "{'time_field':" not in ts_line

    # generic present on only one side falls back to repr for None
    one_sided = copy.deepcopy(base)
    one_sided["models"][0]["generic"] = {
        "name": "Box[int]",
        "origin": "Box",
        "args": [{"k": "int"}],
    }
    [one_line] = compare_descriptions(one_sided, base)
    assert "Box[int]" in one_line
    assert "None" in one_line


def test_valid_union_tuple_model_and_custom_descriptions_compare_cleanly():
    base = described(PlainDoc)
    desc = {
        "v": base["v"],
        "beanie": base["beanie"],
        "models": [
            {
                "class": "RichRecord",
                "kind": "document",
                "collection": "rich_records",
                "fields": [
                    {
                        "name": "choice",
                        "type": {
                            "k": "union",
                            "of": [{"k": "int"}, {"k": "str"}],
                        },
                        "required": True,
                        "nullable": False,
                        "sensitive": False,
                    },
                    {
                        "name": "pair",
                        "type": {
                            "k": "tuple",
                            "of": [{"k": "int"}, {"k": "str"}],
                        },
                        "required": True,
                        "nullable": False,
                        "sensitive": False,
                    },
                    {
                        "name": "nested",
                        "type": {"k": "model", "name": "AddressPart"},
                        "required": True,
                        "nullable": False,
                        "sensitive": False,
                    },
                    {
                        "name": "opaque",
                        "type": {"k": "custom", "name": "pkg.Opaque"},
                        "required": True,
                        "nullable": False,
                        "sensitive": False,
                    },
                ],
            }
        ],
    }
    assert compare_descriptions(desc, copy.deepcopy(desc)) == []


# ------------------------------------------------------------------ index drift edges


class KeyedRecord(Document):
    code: int = 0

    class Settings:
        name = "keyed_records"
        indexes = [[("code", 1)]]


class BrokenIndexRecord(Document):
    code: int = 0

    class Settings:
        name = "broken_index_records"
        indexes = [42]


def test_unknown_indexes_note_suppresses_missing_index_drift():
    expected = from_models([KeyedRecord])
    assert expected.collections[0].indexes
    observed = CollectionSchema(
        name="keyed_records",
        kind="collection",
        source="inferred",
        id_type=expected.collections[0].id_type,
        root=ObjectType(fields=()),
        notes=(INDEXES_UNKNOWN_NOTE,),
    )
    report = diff_schemas(expected, replace(expected, collections=(observed,)))
    assert [i for i in report.items if i.kind.startswith("index_")] == []


def test_known_empty_indexes_reports_index_missing():
    expected = from_models([KeyedRecord])
    observed = CollectionSchema(
        name="keyed_records",
        kind="collection",
        source="inferred",
        id_type=expected.collections[0].id_type,
        root=ObjectType(fields=()),
    )
    report = diff_schemas(expected, replace(expected, collections=(observed,)))
    assert [i.kind for i in report.items if i.kind.startswith("index_")] == [
        "index_missing"
    ]


def test_invalid_index_declaration_raises_introspection_error_with_hint():
    with pytest.raises(IntrospectionError) as caught:
        from_models([BrokenIndexRecord])
    assert "BrokenIndexRecord" in str(caught.value)
    assert caught.value.beanie_hint
    assert IndexSpec(name="code_1", keys=(("code", 1),)).unique is False


# ------------------------------------------------------------------ validator drift


class ManagedItem(Document):
    label: str = ""
    amount: int = 0

    class Settings:
        name = "managed_items"
        manage_schema = True


class UnmanagedItem(Document):
    label: str = ""
    amount: int = 0

    class Settings:
        name = "unmanaged_items"


class DisabledSchemaItem(Document):
    label: str = ""
    amount: int = 0

    class Settings:
        name = "disabled_schema_items"
        manage_schema = False


async def validator_report(database, model_cls, collection_name):
    expected = from_models([model_cls])
    observed = replace(
        expected,
        collections=(await inspect_collection(database, collection_name),),
    )
    return expected, diff_schemas(expected, observed)


def test_managed_class_carries_init_validator_and_unmanaged_does_not():
    found = from_models([ManagedItem]).collections[0]
    assert found.validator == _to_json(
        init_schema.collection_validator([ManagedItem])
    )
    assert from_models([UnmanagedItem]).collections[0].validator is None
    assert from_models([DisabledSchemaItem]).collections[0].validator is None


async def test_validator_written_by_init_has_no_drift():
    async with init(ManagedItem) as env:
        expected, report = await validator_report(
            env.database, ManagedItem, "managed_items"
        )
        assert expected.collections[0].validator is not None
        assert "validator_changed" not in [i.kind for i in report.items]


async def test_validator_changed_in_database_is_warning():
    async with init(ManagedItem) as env:
        await env.database.command(
            {
                "collMod": "managed_items",
                "validator": {
                    "$jsonSchema": {
                        "bsonType": "object",
                        "properties": {"label": {"bsonType": "int"}},
                    }
                },
            }
        )
        _, report = await validator_report(
            env.database, ManagedItem, "managed_items"
        )
        changed = [i for i in report.items if i.kind == "validator_changed"]
        assert [i.severity for i in changed] == ["warning"]


async def test_validator_removed_in_database_is_warning():
    async with init(ManagedItem) as env:
        await env.database.command(
            {"collMod": "managed_items", "validator": {}}
        )
        _, report = await validator_report(
            env.database, ManagedItem, "managed_items"
        )
        changed = [i for i in report.items if i.kind == "validator_changed"]
        assert [i.severity for i in changed] == ["warning"]


async def test_unmanaged_class_validator_is_not_checked():
    async with scratch_database("drift_unmanaged") as database:
        await database.create_collection(
            "unmanaged_items",
            validator={"$jsonSchema": {"bsonType": "object"}},
        )
        _, report = await validator_report(
            database, UnmanagedItem, "unmanaged_items"
        )
        assert "validator_changed" not in [i.kind for i in report.items]


async def test_init_manage_schema_argument_alone_is_not_covered_by_diff():
    async with init(UnmanagedItem, manage_schema=True) as env:
        await env.database.command(
            {"collMod": "unmanaged_items", "validator": {}}
        )
        _, report = await validator_report(
            env.database, UnmanagedItem, "unmanaged_items"
        )
        assert "validator_changed" not in [i.kind for i in report.items]


def test_compare_descriptions_formats_every_structural_type_label():
    base = described(PlainDoc)
    expected = {
        "v": base["v"],
        "beanie": base["beanie"],
        "models": [
            {
                "class": "Labeled",
                "kind": "document",
                "collection": "labeled",
                "fields": [
                    {
                        "name": "a_dict",
                        "type": {
                            "k": "dict",
                            "key": {"k": "str"},
                            "of": {"k": "int"},
                        },
                    },
                    {
                        "name": "a_union",
                        "type": {
                            "k": "union",
                            "of": [{"k": "int"}, {"k": "str"}],
                        },
                    },
                    {
                        "name": "a_link",
                        "type": {"k": "link", "to": "Target"},
                    },
                    {
                        "name": "a_model",
                        "type": {"k": "model", "name": "Nested"},
                    },
                    {
                        "name": "a_lit",
                        "type": {"k": "literal", "of": ["x", "y"]},
                    },
                    {
                        "name": "a_custom",
                        "type": {"k": "custom", "name": "pkg.Thing"},
                    },
                ],
            }
        ],
    }
    actual = copy.deepcopy(expected)
    for field in actual["models"][0]["fields"]:
        field["type"] = {"k": "str"}
    lines = compare_descriptions(expected, actual)
    joined = "\n".join(lines)
    assert "dict of str to int" in joined
    assert "union of int, str" in joined
    assert "link to Target" in joined
    assert "model Nested" in joined
    assert "one of 'x', 'y'" in joined
    assert "the custom type pkg.Thing" in joined
