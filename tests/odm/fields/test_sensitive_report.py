"""Sensitive-fields report (`sensitive_fields`, `render_report`, and CLI).

Covers model scanning, dotted nested paths, Link/BackLink/cycle/unresolved
targets, dataclasses and TypedDicts, inherited marks, Encrypted markers,
table/JSON/CSV rendering with CSV formula quoting, error handling on unknown
formats, and the `beanie sensitive` CLI command."""

import csv
import dataclasses
import io
import json
import textwrap
from typing import Annotated, ForwardRef

import pytest
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from beanie import Document
from beanie.fields import (
    AesGcm256,
    AesSiv,
    BackLink,
    Encrypted,
    Link,
    Sensitive,
)
from beanie.platform.introspection import (
    ReportFormat,
    SensitiveField,
    render_report,
    sensitive_fields,
)
from tests.support.process import REPOSITORY, run_python

pytestmark = pytest.mark.feature


class CardPart(BaseModel):
    number: Sensitive[str]
    holder: str = ""


class Customer(Document):
    name: str
    pin: Sensitive[str] = Field(title="PIN", default=Sensitive("0000"))
    card: CardPart | None = None

    class Settings:
        name = "report_customers"


class CatalogItem(Document):
    title: str

    class Settings:
        name = "report_catalog"


class Order(Document):
    who: Link[Customer]
    item: Link[CatalogItem] | None = None

    class Settings:
        name = "report_orders"


MODELS = [Customer, CatalogItem, Order]

FORMULA_ROW = SensitiveField(
    model="FormulaModel",
    collection="formula_items",
    field="note",
    label="=1+1",
    encrypted=False,
    kind="field",
)


class SecretPart(BaseModel):
    secret: Sensitive[str] = Field(title="Inner secret")


class HolderPart(BaseModel):
    inner: SecretPart | None = None


class BaseAccount(Document):
    token: Sensitive[str] = Field(title="Token")

    class Settings:
        name = "report_shared_accounts"


class ChildAccount(BaseAccount):
    note: str = ""


class NestedAccount(Document):
    items: list[HolderPart] = []
    by_name: dict[str, HolderPart] = {}
    maybe: HolderPart | None = None


class FirstHop(Document):
    leaf: Link[Customer]


class SecondHop(Document):
    hop: Link[FirstHop]


class OwnerWrapperPart(BaseModel):
    owner: Link[Customer]


class WrappedOwner(Document):
    wrapped: OwnerWrapperPart


@dataclasses.dataclass
class CardRecord:
    number: Sensitive[str]
    holder: str = ""


@dataclasses.dataclass
class NoteRecord:
    note: str = ""


class TokenMeta(TypedDict):
    token: Sensitive[str]


class NoteMeta(TypedDict):
    note: str


class StructuredHolder(Document):
    card: CardRecord
    meta: TokenMeta
    harmless: NoteRecord
    plain: NoteMeta


class TitledOwner(Document):
    secret_owner: Link[Customer] = Field(title="Owner")


class PaymentDetailsPart(BaseModel):
    pan: Annotated[str, Encrypted(AesSiv())]
    note: Sensitive[str] = Sensitive("")


class PaymentAccount(Document):
    plain: Sensitive[str] = Sensitive("")
    sealed: Annotated[str, Encrypted(AesGcm256())] = "cipher-source"
    maybe: Annotated[str, Encrypted()] | None = None
    inner: PaymentDetailsPart | None = None


def rows_by_key(
    rows: list[SensitiveField],
) -> dict[tuple[str, str, str], SensitiveField]:
    return {(row.model, row.field, row.kind): row for row in rows}


def fields_of(model: type[Document]) -> list[tuple[str, str, str]]:
    return [
        (row.field, row.kind, row.label) for row in sensitive_fields([model])
    ]


def test_marked_field_is_reported_with_collection_label_and_flag():
    found = rows_by_key(sensitive_fields(MODELS))
    row = found["Customer", "pin", "field"]
    assert row.collection == "report_customers"
    assert row.label == "PIN"
    assert row.encrypted is False


def test_nested_model_field_uses_dotted_path():
    found = rows_by_key(sensitive_fields(MODELS))
    assert ("Customer", "card.number", "field") in found


def test_link_to_sensitive_model_produces_link_row():
    found = rows_by_key(sensitive_fields(MODELS))
    assert ("Order", "who", "link") in found
    assert ("Order", "item", "link") not in found


def test_model_without_sensitive_fields_is_omitted():
    assert all(row.model != "CatalogItem" for row in sensitive_fields(MODELS))


def test_rows_preserve_model_and_field_order():
    rows = sensitive_fields(MODELS)
    assert [(row.model, row.field) for row in rows] == [
        ("Customer", "pin"),
        ("Customer", "card.number"),
        ("Order", "who"),
    ]


def test_default_values_never_appear_in_rendered_report():
    text = render_report(sensitive_fields(MODELS), ReportFormat.JSON)
    assert "0000" not in text


def test_csv_renderer_outputs_expected_columns_and_rows():
    text = render_report(sensitive_fields(MODELS), ReportFormat.CSV)
    parsed = list(csv.reader(io.StringIO(text)))
    assert parsed[0] == ["model", "field", "label", "encrypted"]
    assert parsed[1] == ["Customer", "pin", "PIN", "no"]
    assert parsed[3] == [
        "Order",
        "who",
        "link to a model with sensitive data",
        "no",
    ]
    assert len(parsed) == 4


def test_json_renderer_outputs_list_of_row_objects():
    data = json.loads(
        render_report(sensitive_fields(MODELS), ReportFormat.JSON)
    )
    assert data[0] == {
        "model": "Customer",
        "field": "pin",
        "label": "PIN",
        "encrypted": False,
    }


def test_table_renderer_formats_header_rows_and_empty_message():
    text = render_report(sensitive_fields(MODELS), ReportFormat.TABLE)
    first, rule, *body = text.splitlines()
    assert first.split() == ["MODEL", "FIELD", "LABEL", "ENCRYPTED"]
    assert set(rule) <= {"-", " "}
    assert len(body) == 3
    assert body[0].split() == ["Customer", "pin", "PIN", "no"]
    assert body[1].split() == ["Customer", "card.number", "no"]
    assert "Order" in body[2]
    assert "who" in body[2]
    assert "link to a model with sensitive data" in body[2]
    assert body[2].rstrip().endswith("no")
    assert render_report([], ReportFormat.TABLE) == "No sensitive fields.\n"


@pytest.mark.parametrize("formula", ["=1+1", "+1+1", "-1+1", "@SUM(A1)"])
def test_formula_like_cell_is_quoted_only_in_csv(formula: str):
    row = dataclasses.replace(FORMULA_ROW, label=formula)
    parsed = list(
        csv.reader(io.StringIO(render_report([row], ReportFormat.CSV)))
    )
    assert parsed[1][2] == f"'{formula}"
    table_text = render_report([row], ReportFormat.TABLE)
    assert formula in table_text
    assert f"'{formula}" not in table_text
    assert (
        json.loads(render_report([row], ReportFormat.JSON))[0]["label"]
        == formula
    )


def test_sensitive_fields_in_list_dict_and_optional_have_dotted_paths():
    assert fields_of(NestedAccount) == [
        ("items.inner.secret", "field", "Inner secret"),
        ("by_name.inner.secret", "field", "Inner secret"),
        ("maybe.inner.secret", "field", "Inner secret"),
    ]


def test_inherited_sensitive_field_is_reported_on_child():
    assert fields_of(ChildAccount) == [("token", "field", "Token")]


def test_unmarked_model_sharing_collection_has_no_row():
    class SiblingAccount(Document):
        other: str = ""

        class Settings:
            name = "report_shared_accounts"

    assert sensitive_fields([SiblingAccount]) == []
    assert len(sensitive_fields([BaseAccount, SiblingAccount])) == 1


def test_two_hop_link_produces_link_row():
    assert fields_of(SecondHop) == [("hop", "link", "")]


def test_nested_model_holding_link_produces_link_row():
    assert fields_of(WrappedOwner) == [("wrapped", "link", "")]


def test_backlink_to_sensitive_model_produces_link_row():
    class BackLinkOwner(Document):
        people: list[BackLink[Customer]] = Field(
            default_factory=list,
            json_schema_extra={"original_field": "owner"},
        )

    assert fields_of(BackLinkOwner) == [("people", "link", "")]


def test_link_cycle_terminates_and_reports_sensitive_reach():
    class CycleLeft(Document):
        partner: Link["CycleRight"] | None = None

    class CycleRight(Document):
        partner: Link[CycleLeft] | None = None
        pin: Sensitive[str] = Sensitive("1")

    CycleLeft.model_rebuild(_types_namespace={"CycleRight": CycleRight})
    assert fields_of(CycleLeft) == [("partner", "link", "")]
    assert [field for field, _, _ in fields_of(CycleRight)] == [
        "pin",
        "partner",
    ]


def test_unresolved_link_reference_produces_link_row():
    class DanglingReference(Document):
        gone: Link[ForwardRef("MissingTargetModel")]

    assert fields_of(DanglingReference) == [("gone", "link", "")]


@pytest.fixture
def sample_project(tmp_path):
    package = tmp_path / "shop_report_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "models.py").write_text(
        textwrap.dedent(
            """
            from beanie import Document
            from beanie.fields import Sensitive

            class User(Document):
                pin: Sensitive[str]
            """
        )
    )
    return tmp_path


def run_cli(*args: str):
    return run_python(
        (
            "import sys; from beanie.executors.cli import cli; "
            "cli.main(sys.argv[1:], standalone_mode=False)"
        ),
        args=args,
        cwd=REPOSITORY,
        isolated=False,
    )


def test_cli_sensitive_command_prints_csv(sample_project):
    result = run_cli(
        "--root",
        str(sample_project),
        "sensitive",
        "--models",
        "shop_report_pkg.models",
        "--format",
        "csv",
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines[0] == "model,field,label,encrypted"
    assert lines[1] == "User,pin,,no"


def test_cli_sensitive_command_reports_missing_module(sample_project):
    result = run_cli(
        "--root",
        str(sample_project),
        "sensitive",
        "--models",
        "missing_report_module",
    )
    assert result.returncode != 0
    assert "missing_report_module" in (result.stdout + result.stderr)


def test_dataclass_and_typeddict_sensitive_fields_are_reported():
    rows = sensitive_fields([StructuredHolder])
    assert [(row.field, row.kind) for row in rows] == [
        ("card.number", "field"),
        ("meta.token", "field"),
    ]


def test_harmless_dataclass_and_typeddict_are_not_link_rows():
    assert all(
        row.field not in ("harmless", "plain")
        for row in sensitive_fields([StructuredHolder])
    )


def test_titled_link_row_retains_link_suffix():
    text = render_report(
        sensitive_fields([TitledOwner, Customer]), ReportFormat.CSV
    )
    rows = list(csv.reader(io.StringIO(text)))
    link_rows = [row for row in rows if row[0] == "TitledOwner"]
    assert link_rows == [
        [
            "TitledOwner",
            "secret_owner",
            "Owner (link to a model with sensitive data)",
            "no",
        ]
    ]


def test_json_renderer_writes_only_the_four_documented_columns():
    rows = sensitive_fields([Customer])
    assert set(json.loads(render_report(rows, ReportFormat.JSON))[0]) == {
        "model",
        "field",
        "label",
        "encrypted",
    }


def test_encrypted_flag_distinguishes_encrypted_markers_from_sensitive():
    rows = {row.field: row for row in sensitive_fields([PaymentAccount])}
    assert rows["plain"].encrypted is False
    assert rows["sealed"].encrypted is True
    assert rows["maybe"].encrypted is True


def test_nested_model_sets_encrypted_flag_per_field():
    rows = {row.field: row for row in sensitive_fields([PaymentAccount])}
    assert rows["inner.pan"].encrypted is True
    assert rows["inner.note"].encrypted is False


def test_encrypted_flag_renders_yes_and_true_across_report_formats():
    rows = sensitive_fields([PaymentAccount])

    csv_rows = {
        row[1]: row[3]
        for row in list(
            csv.reader(io.StringIO(render_report(rows, ReportFormat.CSV)))
        )[1:]
    }
    assert csv_rows == {
        "plain": "no",
        "sealed": "yes",
        "maybe": "yes",
        "inner.pan": "yes",
        "inner.note": "no",
    }

    json_rows = {
        row["field"]: row["encrypted"]
        for row in json.loads(render_report(rows, ReportFormat.JSON))
    }
    assert json_rows == {
        "plain": False,
        "sealed": True,
        "maybe": True,
        "inner.pan": True,
        "inner.note": False,
    }

    _, _, *table_body = render_report(rows, ReportFormat.TABLE).splitlines()
    table_flags = {line.split()[1]: line.split()[-1] for line in table_body}
    assert table_flags == {
        "plain": "no",
        "sealed": "yes",
        "maybe": "yes",
        "inner.pan": "yes",
        "inner.note": "no",
    }
