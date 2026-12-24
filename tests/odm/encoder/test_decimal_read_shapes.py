"""The plan that turns stored Decimal128 values into Decimals before
validation, checked on plain pydantic models and on schema nodes written out
by hand: every kind of place a Decimal can sit in, and every place that must
be left as stored."""

import dataclasses
from decimal import Decimal
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    NamedTuple,
    Optional,
)

import bson
import pytest
from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    BeforeValidator,
    Field,
    WrapValidator,
    model_validator,
)
from typing_extensions import TypedDict

from beanie._odm.utils.stored_walk import (
    _Builder,
    _Compiler,
    build_stored_walk,
    reset_stored_walk,
    validate_stored,
)
from beanie.exceptions import ModelError
from beanie.fields import DecimalAnnotation

pytestmark = pytest.mark.unit

D = bson.Decimal128

if TYPE_CHECKING:
    from decimal import (
        Decimal as Later,  # a name that is not there at run time
    )


def stored(model, data):
    return validate_stored(model, data)


def test_a_class_without_decimals_has_no_plan():
    class Plain(BaseModel):
        name: str
        tags: list[int] = []

    assert build_stored_walk(Plain) is None
    assert build_stored_walk(Plain) is None
    assert stored(Plain, {"name": "x"}).name == "x"


def test_a_class_that_is_not_ready_has_no_plan():
    class Waiting(BaseModel):
        value: "Later"

    assert build_stored_walk(Waiting) is None
    assert build_stored_walk(int) is None


def test_sequences_sets_and_tuples():
    class Many(BaseModel):
        items: list[Decimal]
        unique: frozenset[Decimal]
        variadic: tuple[Decimal, ...]
        fixed: tuple[Decimal, str, Decimal]

    one = stored(
        Many,
        {
            "items": [D("1"), D("2")],
            "unique": [D("3")],
            "variadic": (D("4"), D("5")),
            "fixed": (D("6"), "x", D("7")),
        },
    )
    assert one.items == [Decimal("1"), Decimal("2")]
    assert one.unique == frozenset({Decimal("3")})
    assert one.variadic == (Decimal("4"), Decimal("5"))
    assert one.fixed == (Decimal("6"), "x", Decimal("7"))


def test_a_fixed_tuple_of_another_length_is_left_to_validation():
    class Pair(BaseModel):
        pair: tuple[Decimal, Decimal]

    walk = build_stored_walk(Pair)
    row = {"pair": [D("1")]}
    assert walk(row) is row
    assert walk({"pair": "no"})["pair"] == "no"
    assert walk({"pair": [D("1"), D("2")]})["pair"] == [
        Decimal("1"),
        Decimal("2"),
    ]


def test_dict_values_and_keys_by_alias():
    class Priced(BaseModel):
        prices: dict[str, Decimal]
        cost: Decimal = Field(validation_alias="c")
        either: Decimal = Field(
            validation_alias=AliasChoices("e1", "e2"), default=Decimal(0)
        )

    one = stored(Priced, {"prices": {"a": D("1")}, "c": D("2")})
    assert one.prices == {"a": Decimal("1")}
    assert one.cost == Decimal("2")


def test_an_alias_path_names_no_top_level_key():
    """The steps of an `AliasPath` are not keys of the row: a stored value
    under a key that only a step is called is an extra and is converted as one
    (in the schema a bare path is the flat list `['ab', 'c']`, whose text
    steps must not be taken for one-step paths)."""

    class Paths(BaseModel):
        model_config = {"extra": "allow"}
        __pydantic_extra__: dict[str, Decimal]

        one: list[Decimal] = Field(
            default=[], validation_alias=AliasPath("p", "q")
        )
        two: list[Decimal] = Field(
            default=[], validation_alias=AliasPath("ab", "c")
        )
        three: list[Decimal] = Field(
            default=[],
            validation_alias=AliasChoices("x", AliasPath("y", "z")),
        )

    row = {key: D("1.5") for key in ("p", "q", "c", "y", "z")}
    row["x"] = [D("2")]

    one = stored(Paths, row)

    assert one.three == [Decimal("2")]
    assert one.model_extra == {
        key: Decimal("1.5") for key in ("p", "q", "c", "y", "z")
    }


def test_recursion():
    class Node(BaseModel):
        price: Decimal
        child: Optional["Node"] = None
        kids: list["Node"] = []

    row = {
        "price": D("1"),
        "child": {"price": D("2"), "child": {"price": D("3")}},
        "kids": [{"price": D("4")}],
    }
    one = stored(Node, row)
    assert one.child.child.price == Decimal("3")
    assert one.kids[0].price == Decimal("4")
    assert row["child"]["price"] == D("2")  # the input is not changed


def test_unions_and_discriminated_unions():
    class Cat(BaseModel):
        kind: Literal["cat"] = "cat"
        weight: Decimal

    class Dog(BaseModel):
        kind: Literal["dog"] = "dog"
        weight: Decimal

    class Holder(BaseModel):
        number: Decimal | int
        pet: Annotated[Cat | Dog, Field(discriminator="kind")]
        pets: list[Cat | Dog] = []
        none_or: Decimal | None = None

    one = stored(
        Holder,
        {
            "number": D("1"),
            "pet": {"kind": "dog", "weight": D("2")},
            "pets": [{"kind": "cat", "weight": D("3")}],
        },
    )
    assert one.number == Decimal("1")
    assert one.pet.weight == Decimal("2")
    assert one.pets[0].weight == Decimal("3")
    walk = build_stored_walk(Holder)
    odd = {"number": 5, "pet": {"kind": "other"}}
    assert walk(odd) is odd  # a tag no member has: left to validation


def test_a_union_with_a_member_that_takes_any_value_keeps_the_stored_value():
    class Loose(BaseModel):
        value: Decimal | Any
        raw: Decimal | D

        model_config = {"arbitrary_types_allowed": True}

    one = stored(Loose, {"value": D("1"), "raw": D("2")})
    assert isinstance(one.value, D)
    assert isinstance(one.raw, D)


class StoredRow(TypedDict):
    amount: Decimal


@dataclasses.dataclass
class Money:
    amount: Decimal
    note: str = ""


class Coord(NamedTuple):
    x: Decimal
    y: int


def test_typed_dicts_dataclasses_and_named_tuples():
    class Holder(BaseModel):
        row: StoredRow
        money: Money
        coord: Coord

    one = stored(
        Holder,
        {
            "row": {"amount": D("1")},
            "money": {"amount": D("2")},
            "coord": (D("3"), 4),
        },
    )
    assert one.row["amount"] == Decimal("1")
    assert one.money.amount == Decimal("2")
    assert one.coord.x == Decimal("3")


def test_annotated_decimal_and_constraints():
    class Holder(BaseModel):
        a: DecimalAnnotation
        b: Annotated[Decimal, Field(max_digits=4, decimal_places=2)]
        c: Annotated[Decimal, Field(gt=0)]

    one = stored(Holder, {"a": D("1"), "b": D("2.5"), "c": D("3")})
    assert (one.a, one.b, one.c) == (Decimal("1"), Decimal("2.5"), Decimal(3))


def test_validators_of_the_user():
    seen: list[type] = []

    def look(value):
        seen.append(type(value))
        return value.to_decimal() if isinstance(value, D) else value

    def wrap(value, handler):
        seen.append(type(value))
        return handler(value.to_decimal() if isinstance(value, D) else value)

    class Fields(BaseModel):
        before: Annotated[Decimal, BeforeValidator(look)]
        wrapped: Annotated[Decimal, WrapValidator(wrap)]
        plain: Decimal

    one = stored(
        Fields,
        {
            "before": D("1"),
            "wrapped": D("2"),
            "plain": D("4"),
        },
    )
    assert seen == [D, D]  # a field validator sees the stored value
    assert one.before == Decimal("1")
    assert one.wrapped == Decimal("2")
    assert one.plain == Decimal("4")


def test_a_validator_of_the_model_sees_the_row_as_stored():
    seen: list[type] = []

    class Guarded(BaseModel):
        annotated: DecimalAnnotation
        plain: Decimal

        @model_validator(mode="before")
        @classmethod
        def look(cls, data):
            seen.append(type(data["annotated"]))
            seen.append(type(data["plain"]))
            return data

    one = stored(Guarded, {"annotated": D("1"), "plain": D("2")})
    assert seen == [D, Decimal]
    assert (one.annotated, one.plain) == (Decimal("1"), Decimal("2"))


def test_the_plan_is_kept_and_reset():
    class Once(BaseModel):
        value: Decimal

    walk = build_stored_walk(Once)
    assert build_stored_walk(Once) is walk
    reset_stored_walk(Once)
    assert build_stored_walk(Once) is not None
    reset_stored_walk(int)  # not a model: nothing to reset


def test_other_values_are_left_alone():
    class Holder(BaseModel):
        value: Decimal
        many: list[Decimal] = []
        nested: dict[str, Decimal] = {}

    walk = build_stored_walk(Holder)
    row = {"value": Decimal("1"), "many": [Decimal("2")], "nested": {}}
    assert walk(row) is row
    assert walk("not a row") == "not a row"
    assert walk({"value": 1, "many": "text", "nested": [1]})["many"] == "text"


# The reader of the schema, fed with the nodes Pydantic makes for less common
# types, written out by hand.


def plan_and_convert(schema, value):
    builder = _Builder()
    plan = builder.build(schema)
    convert = _Compiler(builder.plans).compile(plan)
    return convert(value), plan


DEC = {"type": "decimal"}
INT = {"type": "int"}


def test_lax_or_strict_json_or_python_and_chain():
    for node in (
        {"type": "lax-or-strict", "lax_schema": DEC, "strict_schema": DEC},
        {"type": "json-or-python", "python_schema": DEC, "json_schema": DEC},
        {"type": "chain", "steps": [DEC, INT]},
    ):
        value, plan = plan_and_convert(node, D("1"))
        assert value == Decimal("1")
    value, plan = plan_and_convert({"type": "chain", "steps": []}, D("1"))
    assert plan is None


def test_tuples_with_a_variadic_part():
    one = {"type": "tuple", "items_schema": [DEC], "variadic_item_index": 0}
    two = {
        "type": "tuple",
        "items_schema": [INT, DEC],
        "variadic_item_index": 1,
    }
    value, _ = plan_and_convert(one, [D("1"), D("2")])
    assert value == [Decimal("1"), Decimal("2")]
    value, plan = plan_and_convert(two, [1, D("2")])
    assert plan is None  # not read: left to validation
    assert value == [1, D("2")]


def test_call_arguments_by_position_and_by_name():
    arguments = {
        "type": "arguments",
        "arguments_schema": [
            {"name": "x", "schema": DEC},
            {"name": "y", "schema": INT},
        ],
    }
    node = {"type": "call", "arguments_schema": arguments}
    value, _ = plan_and_convert(node, (D("1"), 2))
    assert value == (Decimal("1"), 2)
    value, _ = plan_and_convert(node, [D("1")])
    assert value == [Decimal("1")]
    value, _ = plan_and_convert(node, {"x": D("1"), "y": 2})
    assert value == {"x": Decimal("1"), "y": 2}
    same = (Decimal("1"), 2)
    assert plan_and_convert(node, same)[0] is same
    for odd in ("text", (D("1"), 2, 3)):
        assert plan_and_convert(node, odd)[0] == odd
    only_ints = {
        "type": "arguments",
        "arguments_schema": [{"name": "y", "schema": INT}],
    }
    assert plan_and_convert(only_ints, (1,))[1] is None


def test_tagged_unions_by_the_form_of_the_discriminator():
    model = {
        "type": "model-fields",
        "fields": {"w": {"type": "model-field", "schema": DEC}},
    }
    plain = {"type": "model-fields", "fields": {}}

    def tagged(discriminator):
        return {
            "type": "tagged-union",
            "discriminator": discriminator,
            "choices": {"a": model, "b": plain},
        }

    row = {"k": "a", "w": D("1")}
    for form in ("k", [["k"]], [["other"], ["k"]]):
        value, _ = plan_and_convert(tagged(form), row)
        assert value["w"] == Decimal("1")
    # a path of two names reads the tag inside the stored sub-document
    nested = {"k": {"inner": "a"}, "w": D("1")}
    value, _ = plan_and_convert(tagged([["k", "inner"]]), nested)
    assert value["w"] == Decimal("1")
    # a function as the discriminator cannot be read: loud, with a hint
    with pytest.raises(ModelError) as caught:
        plan_and_convert(tagged(lambda v: "a"), row)
    assert "Field(discriminator" in caught.value.beanie_hint
    assert plan_and_convert(tagged("k"), {"k": "b"})[0] == {"k": "b"}
    assert plan_and_convert(tagged("k"), "text")[0] == "text"
    only_plain = {
        "type": "tagged-union",
        "discriminator": "k",
        "choices": {"b": plain},
    }
    assert plan_and_convert(only_plain, row)[1] is None


def test_definitions_and_references():
    node = {
        "type": "definitions",
        "schema": {"type": "definition-ref", "schema_ref": "n"},
        "definitions": [
            {
                "type": "list",
                "ref": "n",
                "items_schema": {"type": "definition-ref", "schema_ref": "n"},
            },
            {
                "type": "model-fields",
                "ref": "price",
                "fields": {"p": {"type": "model-field", "schema": DEC}},
            },
        ],
    }
    value, _ = plan_and_convert(node, [[], []])
    assert value == [[], []]  # a recursion with no Decimal in it
    ref = {"type": "definition-ref", "schema_ref": "missing"}
    assert plan_and_convert(ref, 1)[1] == ("r", "missing")


def test_values_that_are_already_decimals_are_the_same_object():
    node = {"type": "dict", "values_schema": DEC}
    same = {"a": Decimal("1")}
    assert plan_and_convert(node, same)[0] is same
    fixed = {"type": "tuple", "items_schema": [DEC, INT]}
    same_tuple = (Decimal("1"), 2)
    assert plan_and_convert(fixed, same_tuple)[0] is same_tuple
    kept = [Decimal("1")]
    assert (
        plan_and_convert({"type": "list", "items_schema": DEC}, kept)[0]
        is kept
    )


def test_a_discriminator_that_is_not_made_of_names_is_refused_with_a_hint():
    model = {
        "type": "model-fields",
        "fields": {"w": {"type": "model-field", "schema": DEC}},
    }
    for form in ([], [1], [["k", 1]], [[]]):
        node = {
            "type": "tagged-union",
            "discriminator": form,
            "choices": {"a": model},
        }
        with pytest.raises(ModelError) as caught:
            plan_and_convert(node, {"k": "a", "w": D("1")})
        assert "discriminator" in str(caught.value)


def test_a_tag_path_that_the_row_does_not_follow_leaves_the_row_alone():
    model = {
        "type": "model-fields",
        "fields": {"w": {"type": "model-field", "schema": DEC}},
    }
    node = {
        "type": "tagged-union",
        "discriminator": [["k", "inner"]],
        "choices": {"a": model},
    }
    row = {"k": "text", "w": D("1")}
    assert plan_and_convert(node, row)[0] == row


class HoldsDecimal(BaseModel):
    v: Decimal


class HoldsText(BaseModel):
    v: str


class HoldsEither(BaseModel):
    x: HoldsDecimal | HoldsText


def test_a_union_of_two_models_converts_only_for_the_member_that_has_a_decimal():
    stored_decimal = validate_stored(
        HoldsEither, {"x": {"v": bson.Decimal128("1.5")}}
    )
    assert stored_decimal.x == HoldsDecimal(v=Decimal("1.5"))
    stored_text = validate_stored(HoldsEither, {"x": {"v": "abc xyz"}})
    assert stored_text.x == HoldsText(v="abc xyz")


# a named tuple is stored as a list; its schema is its own kind


class Point(NamedTuple):
    x: Decimal
    y: int
    label: str = ""


class Pair(NamedTuple):
    a: int
    b: str


class PointHolder(BaseModel):
    point: Point
    points: list[Point] = []
    maybe: Point | None = None
    plain: Pair | None = None


def test_a_decimal128_in_a_named_tuple_is_read_as_a_decimal() -> None:
    one = validate_stored(PointHolder, {"point": [D("3"), 4, "p"]})

    assert one.point == Point(Decimal("3"), 4, "p")
    assert type(one.point.x) is Decimal
    assert isinstance(one.point, Point)


def test_a_named_tuple_with_a_default_that_is_not_given() -> None:
    one = validate_stored(PointHolder, {"point": [D("1.50"), 2]})

    assert one.point == Point(Decimal("1.50"), 2, "")


def test_named_tuples_in_a_list_and_in_an_optional_field() -> None:
    one = validate_stored(
        PointHolder,
        {
            "point": [D("1"), 1],
            "points": [[D("2"), 2], [D("3"), 3]],
            "maybe": [D("4"), 4],
        },
    )

    assert [p.x for p in one.points] == [Decimal("2"), Decimal("3")]
    assert one.maybe == Point(Decimal("4"), 4)


def test_a_named_tuple_without_a_decimal_is_left_alone() -> None:
    one = validate_stored(
        PointHolder, {"point": [D("1"), 1], "plain": [7, "s"]}
    )

    assert one.plain == Pair(7, "s")


def test_a_dict_for_a_named_tuple_is_read_by_name() -> None:
    one = validate_stored(PointHolder, {"point": {"x": D("5"), "y": 6}})

    assert one.point == Point(Decimal("5"), 6)


def test_the_walk_leaves_other_shapes_alone():
    class Node(BaseModel):
        amount: Decimal
        items: list[Decimal] = []
        child: "Node | None" = None
        note: str = ""

    class Plain(BaseModel):
        note: str

    assert build_stored_walk(Plain) is None
    assert build_stored_walk(Plain) is None  # the answer is remembered
    walk = build_stored_walk(Node)
    one = bson.Decimal128("1")
    row = {"amount": one, "items": [one, one], "child": None, "note": "x"}
    out = walk(row)
    assert out == {
        "amount": Decimal("1"),
        "items": [Decimal("1"), Decimal("1")],
        "child": None,
        "note": "x",
    }
    assert row["amount"] is one  # the input is not changed
    same = {"amount": Decimal("1"), "items": [Decimal("2")], "note": "x"}
    assert walk(same) is same  # nothing to change: the same object
    assert walk({"amount": Decimal("1"), "items": "text"})["items"] == "text"
    assert walk({"amount": Decimal("1"), "child": [1]})["child"] == [1]
    assert walk("not a row") == "not a row"


def test_a_negative_list_position_of_a_path_is_converted():
    class Last(BaseModel):
        price: Decimal = Field(validation_alias=AliasPath("arr", -1))

    one = stored(Last, {"arr": [D("1"), D("2.5")]})

    assert one.price == Decimal("2.5")


def test_the_input_row_of_a_path_is_not_changed():
    class Boxed(BaseModel):
        price: Decimal = Field(validation_alias=AliasPath("box", "price"))
        last: Decimal = Field(validation_alias=AliasPath("arr", 1))

    row = {"box": {"price": D("1.5")}, "arr": [D("1"), D("2")]}

    one = stored(Boxed, row)

    assert one.price == Decimal("1.5")
    assert one.last == Decimal("2")
    assert row == {"box": {"price": D("1.5")}, "arr": [D("1"), D("2")]}
    assert isinstance(row["arr"][1], D)
    assert isinstance(row["box"]["price"], D)
