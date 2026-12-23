"""Unit tests for browse helpers, nested value outlines, JSON literals, paths, and number formatting."""

from __future__ import annotations

import datetime as dt
import decimal
from typing import Any

import pytest
from bson import Binary, DBRef, Decimal128, Int64, ObjectId

from beanie.exceptions import FilterError, PathError
from beanie.platform.admin._browse import (
    MAX_OUTLINE_ITEMS,
    Condition,
    build_filter,
    coerce,
    columns_for,
    condition_filter,
    crumbs,
    default_columns,
    describe,
    dig,
    field_paths,
    find_field,
    flatten_fields,
    get_path,
    json_literal,
    outline,
    parse_condition,
    sort_keys,
    sort_spec,
    sort_text,
    summary_of,
    tree,
)
from beanie.platform.admin._numbers import grouped_html, plain_number
from beanie.platform.explore._cost import Plan, parse_explain
from beanie.platform.introspection._ir import (
    ArrayType,
    FieldSchema,
    Hints,
    ObjectType,
    Scalar,
)

pytestmark = pytest.mark.unit


def _field(
    name: str, *kinds: Any, presence: float = 1.0, ref: str | None = None
) -> FieldSchema:
    types = tuple(k if not isinstance(k, str) else Scalar(k) for k in kinds)
    return FieldSchema(
        name, types, presence=presence, hints=Hints(ref_collection=ref)
    )


ROOT = ObjectType(
    fields=(
        _field("_id", "objectId"),
        _field("age", "int"),
        _field("score", "double"),
        _field("active", "bool"),
        _field("price", "decimal"),
        _field("owner", "objectId", ref="people"),
        _field("born", "date"),
        _field("name", "string", presence=0.9),
        FieldSchema("nick", (Scalar("string"),), nullable=True),
        _field("rare", "string", presence=0.1),
        _field(
            "address",
            ObjectType(
                fields=(_field("city", "string"), _field("zip", "int"))
            ),
            presence=0.8,
        ),
        _field(
            "items",
            ArrayType(items=(ObjectType(fields=(_field("sku", "string"),)),)),
        ),
    )
)

NESTED_ROOT = ObjectType(
    fields=(
        _field("_id", "objectId"),
        _field("name", "string"),
        _field("founded", "int"),
        _field(
            "hq",
            ObjectType(
                fields=(
                    _field("city", "string"),
                    _field("country", "string"),
                    _field("street", "string"),
                    _field(
                        "geo",
                        ObjectType(
                            fields=(
                                _field("lat", "double"),
                                _field("lng", "double"),
                            )
                        ),
                    ),
                )
            ),
        ),
        _field(
            "departments",
            ArrayType(
                items=(
                    ObjectType(
                        fields=(
                            _field("name", "string"),
                            _field(
                                "employees",
                                ArrayType(
                                    items=(
                                        ObjectType(
                                            fields=(_field("name", "string"),)
                                        ),
                                    )
                                ),
                            ),
                        )
                    ),
                )
            ),
        ),
        _field("tags", ArrayType(items=(Scalar("string"),))),
        _field("meta", ObjectType(fields=(_field("tier", "string"),))),
        _field("rare", "string", presence=0.05),
    )
)

NESTED_DOC: dict[str, Any] = {
    "_id": ObjectId("6af8b1966afc742fba616b0d"),
    "name": "Hill Tea Co",
    "hq": {"city": "Paris", "geo": {"lat": 48.86, "lng": 2.35}},
    "departments": [
        {"name": "Sales", "employees": [{"name": "Ann"}, {"name": "Bob"}]},
        {"name": "Ops", "employees": []},
    ],
    "tags": ["supplier", "preferred"],
}


# ---------------------------------------------------------------- conditions


def test_a_condition_reads_from_its_text() -> None:
    assert parse_condition("age|above|30") == Condition("age", "above", "30")
    assert parse_condition("name|is|a|b").value == "a|b"
    assert parse_condition("name|exists").op == "exists"


@pytest.mark.parametrize(
    "text, message_part, hint_part",
    [
        ("", "is not a condition", "field|operator|value"),
        ("age", "is not a condition", "field|operator|value"),
        ("|is|1", "is not a condition", "field|operator|value"),
        ("age|nope|1", "unknown operator 'nope'", "Use one of:"),
        ("age|is|", "needs a value", "Add a value"),
        ("age|above", "needs a value", "Add a value"),
    ],
)
def test_bad_conditions_are_refused(
    text: str, message_part: str, hint_part: str
) -> None:
    with pytest.raises(FilterError, match=message_part) as caught:
        parse_condition(text)
    assert caught.value.beanie_hint is not None
    assert hint_part in caught.value.beanie_hint


def test_a_condition_labels_itself_for_a_chip() -> None:
    assert Condition("age", "above", "30").label() == "age > 30"
    assert Condition("name", "missing").label() == "name is missing"
    assert Condition("a", "is_not", "x").text() == "a|is_not|x"


def test_a_number_too_large_for_an_integer_is_a_filter_error_not_a_crash() -> (
    None
):
    with pytest.raises(
        FilterError, match="too large for an integer field"
    ) as caught:
        coerce("9" * 25, find_field(ROOT, "age"))
    assert caught.value.beanie_hint is not None
    assert "9223372036854775808" in caught.value.beanie_hint
    assert coerce("9" * 25, find_field(ROOT, "score")) == pytest.approx(1e25)
    assert coerce("9" * 25, None) == pytest.approx(1e25)
    assert coerce("9223372036854775807", find_field(ROOT, "age")) == (
        2**63 - 1
    )
    assert coerce(str(-(2**63)), find_field(ROOT, "age")) == -(2**63)
    with pytest.raises(
        FilterError, match="too large for an integer field"
    ) as below:
        coerce(str(-(2**63) - 1), find_field(ROOT, "age"))
    assert below.value.beanie_hint is not None
    assert "9223372036854775808" in below.value.beanie_hint
    mixed = _field("code", "int", "string")
    assert coerce("9" * 25, mixed) == "9" * 25


def test_values_follow_the_type_of_the_field() -> None:
    assert coerce("42", find_field(ROOT, "age")) == 42
    assert coerce("1.5", find_field(ROOT, "score")) == pytest.approx(1.5)
    assert coerce("true", find_field(ROOT, "active")) is True
    assert coerce("null", find_field(ROOT, "nick")) is None
    assert coerce("null", find_field(ROOT, "name")) == "null"
    assert isinstance(coerce("5", find_field(ROOT, "price")), Decimal128)
    oid = "6554a1f0c3b2d4e5f6a7b8c9"
    assert coerce(oid, find_field(ROOT, "owner")) == ObjectId(oid)


def test_dates_become_dates_in_utc() -> None:
    value = coerce("2026-11-13", find_field(ROOT, "born"))
    assert value == dt.datetime(2026, 11, 13, tzinfo=dt.UTC)
    moment = coerce("2026-11-13T09:41:07Z", find_field(ROOT, "born"))
    assert moment == dt.datetime(2026, 11, 13, 9, 41, 7, tzinfo=dt.UTC)


def test_a_text_that_does_not_fit_stays_a_text() -> None:
    assert coerce("abc", find_field(ROOT, "age")) == "abc"
    assert coerce("not-an-id", find_field(ROOT, "owner")) == "not-an-id"
    assert coerce("hello", find_field(ROOT, "name")) == "hello"
    assert coerce("7", find_field(ROOT, "name")) == "7"


def test_without_a_schema_numbers_are_guessed() -> None:
    assert coerce("7", None) == 7
    assert coerce("7.5", None) == pytest.approx(7.5)
    assert coerce("seven", None) == "seven"


def test_each_operator_makes_its_filter() -> None:
    def one(op: str, value: str = "") -> dict[str, Any]:
        return condition_filter(Condition("age", op, value), ROOT)

    assert one("is", "30") == {"age": 30}
    assert one("is_not", "30") == {"age": {"$ne": 30}}
    assert one("above", "30") == {"age": {"$gt": 30}}
    assert one("below", "30") == {"age": {"$lt": 30}}
    assert one("exists") == {"age": {"$exists": True}}
    assert one("missing") == {"age": {"$exists": False}}


def test_contains_is_a_safe_case_insensitive_match() -> None:
    made = condition_filter(Condition("name", "contains", "a.b(c"), ROOT)
    assert made == {"name": {"$regex": "a\\.b\\(c", "$options": "i"}}


def test_conditions_are_anded() -> None:
    assert build_filter([], ROOT) == {}
    one = Condition("age", "is", "1")
    two = Condition("name", "is", "x")
    assert build_filter([one], ROOT) == {"age": 1}
    assert build_filter([one, two], ROOT) == {
        "$and": [{"age": 1}, {"name": "x"}]
    }


# ------------------------------------------------------------------ schema


def test_nested_fields_are_found_by_a_dotted_path() -> None:
    city = find_field(ROOT, "address.city")
    assert city is not None
    assert city.name == "city"
    sku = find_field(ROOT, "items.sku")
    assert sku is not None
    assert sku.name == "sku"
    assert find_field(ROOT, "address.nothing") is None
    assert find_field(ROOT, "nothing") is None


def test_columns_are_the_id_then_the_fields_most_documents_have() -> None:
    columns = columns_for(ROOT)
    assert columns[0] == "_id"
    assert len(columns) == 7
    assert "rare" not in columns
    assert columns[1:] == sorted(
        columns[1:],
        key=lambda c: (-(find_field(ROOT, c).presence), c),
    )


def test_several_sort_keys_keep_their_order() -> None:
    assert sort_spec("-age,address.city", ROOT) == {
        "age": -1,
        "address.city": 1,
    }
    ordered = sort_spec("address.city,-age", ROOT)
    assert ordered is not None
    assert list(ordered) == ["address.city", "age"]
    assert sort_keys("a,-a,b,,c") == [("a", 1), ("b", 1), ("c", 1)]
    assert sort_text(sort_keys("-a,b")) == "-a,b"
    assert len(sort_keys("a,b,c,d,e,f,g")) == 5
    with pytest.raises(
        FilterError, match="cannot sort by 'ghost': no such field"
    ) as caught:
        sort_spec("age,ghost", ROOT)
    assert caught.value.beanie_hint is not None
    assert "Sort by a field" in caught.value.beanie_hint


def test_sorting_needs_a_known_field() -> None:
    assert sort_spec(None, ROOT) is None
    assert sort_spec("age", ROOT) == {"age": 1}
    assert sort_spec("-age", ROOT) == {"age": -1}
    assert sort_spec("_id", ROOT) == {"_id": 1}
    assert sort_spec("address.city", ROOT) == {"address.city": 1}
    with pytest.raises(
        FilterError, match="cannot sort by 'ghost': no such field"
    ) as caught:
        sort_spec("ghost", ROOT)
    assert caught.value.beanie_hint is not None
    assert "Sort by a field" in caught.value.beanie_hint


# ------------------------------------------------------------------ values


@pytest.mark.parametrize(
    "value, type_name, kind",
    [
        (None, "null", "null"),
        (True, "bool", "bool"),
        (5, "int", "int"),
        (Int64(5), "long", "int"),
        (1.5, "double", "int"),
        ("hi", "string", "string"),
        (ObjectId(), "ObjectId", "id"),
        (dt.datetime(2026, 1, 1), "date", "date"),
        ({"a": 1}, "object", "neutral"),
        ([1], "array", "neutral"),
        (Binary(b"ab"), "binary", "neutral"),
        (Decimal128("1.5"), "Decimal128", "dec"),
    ],
)
def test_every_value_has_a_type_and_a_colour(
    value: Any, type_name: str, kind: str
) -> None:
    cell = describe(value)
    assert (cell.type, cell.kind) == (type_name, kind)


def test_values_are_shown_in_a_readable_way() -> None:
    assert describe(dt.datetime(2026, 11, 13, 9, 41, 7)).text == (
        "2026-11-13 09:41:07"
    )
    assert describe({"a": 1, "b": 2}).text == "{…} 2 keys"
    assert describe([1, 2, 3]).text == "[3]"
    assert describe(Binary(b"abcd")).text == "4 bytes"
    assert describe(Decimal128("214.00")).text == "214.00"
    assert describe(None).text == "null"


def test_a_table_cuts_long_values_but_keeps_them_in_the_title() -> None:
    long_text = "x" * 200
    cell = describe(long_text, table=True)
    assert len(cell.text) < 90
    assert cell.text.endswith("…")
    assert cell.full == long_text
    assert describe(long_text).text == long_text
    oid = ObjectId()
    assert describe(oid, table=True).text == str(oid)


# ------------------------------------------------------------------- tree


def test_a_document_becomes_rows_with_nested_values_below_their_parents() -> (
    None
):
    document = {
        "name": "ann",
        "address": {"city": "Rome", "zip": 100},
        "items": [{"sku": "a"}],
    }
    rows = tree(document, ROOT)
    assert [(r.depth, r.key) for r in rows] == [
        (0, "name"),
        (0, "address"),
        (1, "city"),
        (1, "zip"),
        (0, "items"),
        (1, "0"),
        (2, "sku"),
    ]


def test_an_id_links_to_the_collection_the_schema_says() -> None:
    owner = ObjectId()
    rows = tree({"owner": owner}, ROOT)
    assert rows[0].link == "people"


def test_an_id_links_by_its_name_when_the_schema_does_not_say() -> None:
    plain = ObjectType(fields=(_field("customer_id", "objectId"),))
    rows = tree({"customer_id": ObjectId()}, plain, {"customers", "orders"})
    assert rows[0].link == "customers"
    rows = tree({"customer": ObjectId()}, None, {"customers"})
    assert rows[0].link == "customers"
    assert tree({"other": ObjectId()}, None, {"customers"})[0].link is None


def test_only_ids_link() -> None:
    assert tree({"customer": "x"}, None, {"customers"})[0].link is None


def test_a_huge_document_is_cut() -> None:
    rows = tree({str(i): i for i in range(2000)}, None, max_rows=50)
    assert len(rows) == 50


def test_deep_nesting_stops_at_a_limit() -> None:
    deep = {"a": {"b": {"c": {"d": 1}}}}
    rows = tree(deep, None, max_depth=1)
    assert [r.key for r in rows] == ["a", "b"]


# ------------------------------------------------------------------- plans


def test_a_plan_with_an_index_names_it() -> None:
    plan = {
        "queryPlanner": {
            "winningPlan": {
                "stage": "FETCH",
                "inputStage": {"stage": "IXSCAN", "indexName": "status_1"},
            }
        }
    }
    assert parse_explain(plan) == Plan("index", ("status_1",))


def test_a_scan_is_a_scan() -> None:
    plan = {"queryPlanner": {"winningPlan": {"stage": "COLLSCAN"}}}
    assert parse_explain(plan) == Plan("collection", ())


def test_a_plan_inside_a_stage_list_is_found() -> None:
    plan = {
        "stages": [
            {
                "$cursor": {
                    "queryPlanner": {
                        "winningPlan": {"stage": "IXSCAN", "indexName": "a_1"}
                    }
                }
            }
        ]
    }
    assert parse_explain(plan) == Plan("index", ("a_1",))


def test_an_unreadable_plan_is_unknown() -> None:
    assert parse_explain({}) == Plan("unknown", ())


def test_a_rejected_index_plan_does_not_mask_a_winning_collscan() -> None:
    plan = {
        "queryPlanner": {
            "winningPlan": {"stage": "COLLSCAN"},
            "rejectedPlans": [
                {
                    "stage": "FETCH",
                    "inputStage": {
                        "stage": "IXSCAN",
                        "indexName": "status_1",
                    },
                }
            ],
        }
    }
    assert parse_explain(plan) == Plan("collection", ())


def test_flatten_fields_walks_nested_arrays_of_objects() -> None:
    nested = ObjectType(
        fields=(
            _field(
                "matrix",
                ArrayType(
                    items=(
                        ArrayType(
                            items=(
                                ObjectType(
                                    fields=(_field("sku", "string"),)
                                ),
                            )
                        ),
                    )
                ),
            ),
        )
    )
    rows = flatten_fields(nested)
    by_path = {row.path: row for row in rows}
    assert "matrix.sku" in by_path
    assert by_path["matrix.sku"].in_array is True


# ---------------------------------------------------------------- the outline


def test_a_scalar_is_one_cell() -> None:
    node = outline(42)
    assert node.kind == "scalar"
    assert node.cell is not None
    assert node.cell.text == "42"


def test_an_object_is_children_in_the_order_of_the_document() -> None:
    node = outline(NESTED_DOC)
    assert node.kind == "object"
    assert [k for k, _ in node.children] == [
        "_id",
        "name",
        "hq",
        "departments",
        "tags",
    ]
    assert node.size == 5


def test_an_array_is_children_keyed_by_index() -> None:
    node = outline(NESTED_DOC)
    departments = dict(node.children)["departments"]
    assert departments.kind == "array"
    assert [k for k, _ in departments.children] == ["0", "1"]
    sales = departments.children[0][1]
    assert sales.kind == "object"
    employees = dict(sales.children)["employees"]
    assert employees.kind == "array"
    name_cell = dict(employees.children[0][1].children)["name"].cell
    assert name_cell is not None
    assert name_cell.text == "Ann"


def test_the_summary_of_a_container_says_what_and_how_many() -> None:
    node = outline(NESTED_DOC)
    assert summary_of(node) == "{} 5 fields"
    assert summary_of(dict(node.children)["tags"]) == "[] 2 items"
    assert summary_of(outline({"a": 1})) == "{} 1 field"
    assert summary_of(outline([1])) == "[] 1 item"
    assert summary_of(outline(5)) == ""


def test_an_empty_container_is_shown_as_empty_not_as_something_to_open() -> (
    None
):
    assert outline({}).kind == "scalar"
    assert outline([]).kind == "scalar"
    empty_obj = outline({}).cell
    empty_arr = outline([]).cell
    assert empty_obj is not None
    assert empty_obj.text == "{} 0 fields"
    assert empty_arr is not None
    assert empty_arr.text == "[] 0 items"


def test_a_long_container_is_cut_and_says_how_many_are_left() -> None:
    node = outline(list(range(MAX_OUTLINE_ITEMS + 7)))
    assert len(node.children) == MAX_OUTLINE_ITEMS
    assert node.more == 7
    assert node.size == MAX_OUTLINE_ITEMS + 7


def test_depth_is_limited_and_the_rest_is_a_summary() -> None:
    deep = {"a": {"b": {"c": {"d": 1}}}}
    node = outline(deep, depth=2)
    inner = dict(dict(node.children)["a"].children)["b"]
    assert inner.kind == "scalar"
    assert inner.cut is True
    assert inner.cell is not None
    assert inner.cell.text == "{} 1 field"


def test_the_whole_outline_has_a_bound_on_its_size() -> None:
    wide = [{f"c{j}": [{"x": i}] * 5 for j in range(8)} for i in range(20)]
    node = outline(wide, depth=6, nodes=60)

    def walk(n: Any) -> Any:
        yield n
        for _, child in n.children:
            yield from walk(child)

    everything = list(walk(node))
    assert len(everything) <= 140
    assert any(n.cut or n.more for n in everything)


def test_long_text_is_cut_and_the_full_text_is_kept_for_the_tooltip() -> None:
    cell = outline({"note": "x" * 1000}).children[0][1].cell
    assert cell is not None
    assert len(cell.text) < 400
    assert cell.full.startswith("x")
    assert len(cell.full) == 1000


# ------------------------------------------------------------------- json


@pytest.mark.parametrize(
    "value, text",
    [
        ("Paris", '"Paris"'),
        ('say "hi"', '"say \\"hi\\""'),
        (42, "42"),
        (1.5, "1.5"),
        (True, "true"),
        (False, "false"),
        (None, "null"),
        (
            ObjectId("6af8b1966afc742fba616b0d"),
            'ObjectId("6af8b1966afc742fba616b0d")',
        ),
        (Int64(7), "NumberLong(7)"),
        (Decimal128("1.50"), 'NumberDecimal("1.50")'),
        (
            dt.datetime(2026, 11, 14, 5, 30, 0, tzinfo=dt.UTC),
            'ISODate("2026-11-14T05:30:00+00:00")',
        ),
        (dt.date(2026, 11, 14), 'ISODate("2026-11-14")'),
        (Binary(b"abc"), "BinData(3 bytes)"),
        (decimal.Decimal("2.5"), '"2.5"'),
    ],
)
def test_json_literals_are_extended_json_like_in_compass(
    value: Any, text: str
) -> None:
    assert json_literal(value).text == text


@pytest.mark.parametrize(
    "value, text",
    [
        (DBRef("users", 5), '{"$ref": "users", "$id": 5}'),
        (DBRef("users", "u-1"), '{"$ref": "users", "$id": "u-1"}'),
        (DBRef("clients_é", 1), '{"$ref": "clients_é", "$id": 1}'),
        (
            DBRef('we"ird', ObjectId("6af8b1966afc742fba616b0d")),
            '{"$ref": "we\\"ird", "$id": ObjectId("6af8b1966afc742fba616b0d")}',
        ),
    ],
)
def test_a_reference_shows_its_own_id_and_a_safe_collection_name(
    value: Any, text: str
) -> None:
    assert json_literal(value).text == text


def test_a_json_literal_has_a_class_for_its_colour() -> None:
    assert json_literal("x").kind == "string"
    assert json_literal(5).kind == "int"
    assert json_literal(None).kind == "null"


def test_a_long_json_string_is_cut() -> None:
    literal = json_literal("y" * 2000)
    assert len(literal.text) < 400
    assert literal.full.startswith('"yyy')


# ------------------------------------------------------------------- dig


def test_dig_follows_keys_and_indexes_exactly() -> None:
    assert dig(NESTED_DOC, "hq.city") == "Paris"
    assert dig(NESTED_DOC, "departments.0.name") == "Sales"
    assert dig(NESTED_DOC, "departments.0.employees.1.name") == "Bob"
    assert dig(NESTED_DOC, "tags.1") == "preferred"
    assert dig(NESTED_DOC, "") == NESTED_DOC


@pytest.mark.parametrize(
    "path, message_part, hint_part",
    [
        ("nope", "nothing called 'nope'", "key that exists in the document"),
        (
            "hq.nope",
            "nothing called 'nope'",
            "key that exists in the document",
        ),
        ("departments.5", "no element 5 here", "index inside the list"),
        (
            "departments.x",
            "nothing called 'x'",
            "key that exists in the document",
        ),
        (
            "tags.0.deeper",
            "nothing called 'deeper'",
            "key that exists in the document",
        ),
        ("name.x", "nothing called 'x'", "key that exists in the document"),
    ],
)
def test_dig_says_when_the_path_leads_nowhere(
    path: str, message_part: str, hint_part: str
) -> None:
    with pytest.raises(PathError, match=message_part) as caught:
        dig(NESTED_DOC, path)
    assert caught.value.beanie_hint is not None
    assert hint_part in caught.value.beanie_hint


def test_the_crumbs_of_a_path_name_each_step_and_link_to_its_prefix() -> None:
    steps = crumbs("departments.0.employees")
    assert [s.label for s in steps] == ["departments", "0", "employees"]
    assert [s.path for s in steps] == [
        "departments",
        "departments.0",
        "departments.0.employees",
    ]
    assert crumbs("") == []


# ------------------------------------------------------------------ columns


def test_default_columns_open_one_level_of_nested_objects() -> None:
    columns = default_columns(NESTED_ROOT)
    assert columns[0] == "_id"
    assert "name" in columns
    assert "founded" in columns
    assert "hq.city" in columns
    assert "hq" not in columns
    assert "hq.geo" not in columns
    assert "departments" in columns
    assert "tags" in columns
    assert len(columns) <= 8


def test_default_columns_prefer_fields_most_documents_have() -> None:
    assert "rare" not in default_columns(NESTED_ROOT, limit=6)


def test_a_nested_object_with_many_fields_gives_only_a_few_columns() -> None:
    wide = ObjectType(
        fields=(
            _field("_id", "objectId"),
            _field(
                "details",
                ObjectType(
                    fields=tuple(_field(f"col_{i}", "int") for i in range(10))
                ),
            ),
        )
    )
    columns = default_columns(wide)
    assert len([c for c in columns if c.startswith("details.")]) <= 4


# ------------------------------------------------------------------- paths


def test_a_path_goes_through_arrays_and_gives_a_list() -> None:
    doc = {
        "departments": [
            {"name": "Sales", "employees": [{"name": "Ann"}, {"name": "Bob"}]},
            {"name": "Ops", "employees": []},
        ]
    }
    assert get_path(doc, "departments.name") == ["Sales", "Ops"]
    assert get_path(doc, "departments.employees.name") == ["Ann", "Bob"]
    assert get_path(doc, "departments.missing") is None
    assert get_path({"a": {"b": 1}}, "a.b") == 1
    assert get_path({"a": [1, 2]}, "a.b") is None


def test_field_paths_include_members_of_arrays_of_objects() -> None:
    paths = field_paths(NESTED_ROOT)
    assert "hq.geo.lat" in paths
    assert "departments.name" in paths
    assert "departments.employees.name" in paths
    assert "tags" in paths


# ----------------------------------------------------------------- numbers


@pytest.mark.parametrize(
    "value, text",
    [
        (1482300.0, "1482300"),
        (0.25, "0.25"),
        (0.00001, "0.00001"),
        (1e22, "10000000000000000000000"),
        (-1234.5, "-1234.5"),
    ],
)
def test_plain_number_never_uses_an_exponent(value: float, text: str) -> None:
    assert plain_number(value) == text


def test_long_numbers_get_gaps_that_are_not_characters() -> None:
    html = str(grouped_html("1482300.5"))
    assert html.count('class="dg"') == 3
    assert "," not in html
    assert "<span" in html
    assert "1482300" not in html


def test_short_numbers_and_words_are_left_alone() -> None:
    assert str(grouped_html("1180.50")) == "1180.50"
    assert str(grouped_html("84.1k")) == "84.1k"
    assert str(grouped_html("<b>")) == "&lt;b&gt;"
