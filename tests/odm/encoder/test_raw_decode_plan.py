"""`raw_decode.plan_for` builds its native decoder plan from Pydantic's core
schema via the shared `stored_walk` builder: plain `Decimal`,
`DecimalAnnotation`, `BeanieObjectId`, `AliasChoices`, nested `TypedDict` /
`dataclass` / forward-referenced models, unsupported `stored_walk` tags, and
validator guards all come from one walker."""

import dataclasses
import re
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any

import bson
import pytest
from bson import Decimal128, ObjectId
from bson.raw_bson import RawBSONDocument
from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainValidator,
    WrapValidator,
    model_validator,
)
from typing_extensions import TypedDict

from beanie import Document
from beanie._odm.fields.object_id import BeanieObjectId
from beanie._odm.utils.raw_decode import RawDecoder, plan_for
from beanie.fields import DecimalAnnotation

pytestmark = pytest.mark.unit


class PlainPriceModel(BaseModel):
    price: Decimal


class AnnotatedPriceModel(BaseModel):
    cost: DecimalAnnotation
    owner_id: BeanieObjectId


class AliasPriceModel(BaseModel):
    amount: Decimal = Field(validation_alias=AliasChoices("amt", "amount"))


class PriceEntry(TypedDict):
    unit_price: Decimal


@dataclasses.dataclass
class DiscountPart:
    amount: Decimal


class ForwardParentModel(BaseModel):
    child: "ForwardChildModel"


class ForwardChildModel(BaseModel):
    total: Decimal


ForwardParentModel.model_rebuild()


class CoreSchemaShapesModel(BaseModel):
    entry: PriceEntry
    discount: DiscountPart


class NestedOrderModel(BaseModel):
    items: list[PlainPriceModel]
    totals: dict[str, Decimal]
    optional_tax: Decimal | None = None


class MixedUnsupportedTagsModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    price: Decimal
    owner_id: BeanieObjectId
    pattern: re.Pattern[str]
    flexible: Decimal | int
    pair: tuple[Decimal, str]


class RecursivePriceNode(BaseModel):
    price: Decimal
    child: "RecursivePriceNode | None" = None


RecursivePriceNode.model_rebuild()


def _passthrough(value: Any) -> Any:
    return value


def _wrap_passthrough(value: Any, handler: Any) -> Any:
    return handler(value)


class CustomBeforeFieldModel(BaseModel):
    price: Annotated[Decimal, BeforeValidator(_passthrough)]


class CustomWrapFieldModel(BaseModel):
    price: Annotated[Decimal, WrapValidator(_wrap_passthrough)]


class CustomPlainFieldModel(BaseModel):
    price: Annotated[Decimal, PlainValidator(_passthrough)]


class CustomBeforeModel(BaseModel):
    price: Decimal

    @model_validator(mode="before")
    @classmethod
    def inspect_row(cls, data: Any) -> Any:
        return data


class GuardedAnnotatedModel(BaseModel):
    cost: DecimalAnnotation

    @model_validator(mode="before")
    @classmethod
    def inspect_row(cls, data: Any) -> Any:
        return data


class CatalogItem(Document):
    price: Decimal


if TYPE_CHECKING:
    from decimal import Decimal as UnresolvedDecimal


class IncompleteForwardModel(BaseModel):
    price: "UnresolvedDecimal"


def _decode(model: type[BaseModel], payload: dict[str, Any]) -> dict[str, Any]:
    plan = plan_for(model)
    assert plan is not None
    raw = RawBSONDocument(bson.encode(payload))
    return RawDecoder(plan)(raw)


def test_plan_for_includes_plain_decimal_fields_and_decodes_natively():
    assert plan_for(PlainPriceModel) == ("m", {"price": "d"})

    decoded = _decode(PlainPriceModel, {"price": Decimal128("12.50")})
    assert decoded["price"] == Decimal("12.50")
    assert type(decoded["price"]) is Decimal


def test_plan_for_handles_decimal_annotation_and_object_id():
    assert plan_for(AnnotatedPriceModel) == (
        "m",
        {"cost": "d", "owner_id": "o"},
    )

    oid = ObjectId()
    decoded = _decode(
        AnnotatedPriceModel,
        {"cost": Decimal128("3.75"), "owner_id": oid},
    )
    assert decoded["cost"] == Decimal("3.75")
    assert type(decoded["cost"]) is Decimal
    assert decoded["owner_id"] == oid
    assert type(decoded["owner_id"]) is BeanieObjectId


def test_plan_for_resolves_alias_choices_from_core_schema():
    assert plan_for(AliasPriceModel) == ("m", {"amount": "d", "amt": "d"})

    decoded_short = _decode(AliasPriceModel, {"amt": Decimal128("4.25")})
    decoded_full = _decode(AliasPriceModel, {"amount": Decimal128("5.50")})
    assert type(decoded_short["amt"]) is Decimal
    assert decoded_short["amt"] == Decimal("4.25")
    assert type(decoded_full["amount"]) is Decimal
    assert decoded_full["amount"] == Decimal("5.50")


def test_plan_for_resolves_typed_dict_dataclass_and_forward_ref_via_core_schema():
    assert plan_for(CoreSchemaShapesModel) == (
        "m",
        {
            "entry": ("m", {"unit_price": "d"}),
            "discount": ("m", {"amount": "d"}),
        },
    )
    decoded_shapes = _decode(
        CoreSchemaShapesModel,
        {
            "entry": {"unit_price": Decimal128("8.00")},
            "discount": {"amount": Decimal128("1.25")},
        },
    )
    assert type(decoded_shapes["entry"]["unit_price"]) is Decimal
    assert decoded_shapes["entry"]["unit_price"] == Decimal("8.00")
    assert type(decoded_shapes["discount"]["amount"]) is Decimal
    assert decoded_shapes["discount"]["amount"] == Decimal("1.25")

    assert plan_for(ForwardParentModel) == (
        "m",
        {"child": ("m", {"total": "d"})},
    )
    decoded_forward = _decode(
        ForwardParentModel,
        {"child": {"total": Decimal128("19.95")}},
    )
    assert type(decoded_forward["child"]["total"]) is Decimal
    assert decoded_forward["child"]["total"] == Decimal("19.95")


def test_plan_for_handles_nested_models_lists_dicts_and_optional():
    assert plan_for(NestedOrderModel) == (
        "m",
        {
            "items": ("l", ("m", {"price": "d"})),
            "totals": ("v", "d"),
            "optional_tax": "d",
        },
    )

    decoded = _decode(
        NestedOrderModel,
        {
            "items": [{"price": Decimal128("1.10")}],
            "totals": {"usd": Decimal128("9.99")},
            "optional_tax": Decimal128("0.50"),
        },
    )
    assert type(decoded["items"][0]["price"]) is Decimal
    assert type(decoded["totals"]["usd"]) is Decimal
    assert type(decoded["optional_tax"]) is Decimal


def test_raw_decoder_compiles_models_mixing_supported_and_unsupported_tags():
    plan = plan_for(MixedUnsupportedTagsModel)
    assert plan == ("m", {"price": "d", "owner_id": "o"})

    oid = ObjectId()
    decoded = _decode(
        MixedUnsupportedTagsModel,
        {
            "price": Decimal128("6.50"),
            "owner_id": oid,
            "pattern": bson.Regex("^abc", "i"),
            "flexible": Decimal128("2.00"),
            "pair": [Decimal128("3.00"), "note"],
            "extra_amount": Decimal128("4.00"),
        },
    )
    assert type(decoded["price"]) is Decimal
    assert decoded["price"] == Decimal("6.50")
    assert type(decoded["owner_id"]) is BeanieObjectId
    assert decoded["owner_id"] == oid
    assert isinstance(decoded["pattern"], bson.Regex)
    assert isinstance(decoded["flexible"], Decimal128)
    assert isinstance(decoded["pair"][0], Decimal128)

    recursive_plan = plan_for(RecursivePriceNode)
    assert recursive_plan == ("m", {"price": "d"})
    decoded_recursive = _decode(
        RecursivePriceNode,
        {
            "price": Decimal128("10.00"),
            "child": {"price": Decimal128("5.00"), "child": None},
        },
    )
    assert type(decoded_recursive["price"]) is Decimal
    assert decoded_recursive["price"] == Decimal("10.00")
    assert isinstance(decoded_recursive["child"]["price"], Decimal128)


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(CustomBeforeFieldModel, id="before-field"),
        pytest.param(CustomWrapFieldModel, id="wrap-field"),
        pytest.param(CustomPlainFieldModel, id="plain-field"),
        pytest.param(CustomBeforeModel, id="before-model-decimal"),
        pytest.param(GuardedAnnotatedModel, id="before-model-annotated"),
    ],
)
def test_plan_for_skips_models_and_fields_with_custom_validators(
    model: type[BaseModel],
):
    assert plan_for(model) is None


def test_plan_for_allows_document_with_own_back_ref_validator():
    plan = plan_for(CatalogItem)
    assert plan is not None
    assert plan[0] == "m"
    assert plan[1]["_id"] == "o"
    assert plan[1]["price"] == "d"

    oid = ObjectId()
    decoded = _decode(CatalogItem, {"_id": oid, "price": Decimal128("7.25")})
    assert type(decoded["_id"]) is BeanieObjectId
    assert decoded["_id"] == oid
    assert type(decoded["price"]) is Decimal
    assert decoded["price"] == Decimal("7.25")


def test_plan_for_returns_none_for_unready_or_non_model_types():
    non_model: Any = int
    assert plan_for(non_model) is None
    assert plan_for(IncompleteForwardModel) is None
