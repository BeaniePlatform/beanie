"""`IndexModelField` describes one index: its equality and hash, `same_fields`,
`list_to_index_model`, `merge_indexes`, what it accepts as a pydantic type and
`from_pymongo_index_information` (docs/odm/indexes.md "Compare with the
indexes in the database"). No database is needed."""

import copy
import logging
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError
from pymongo import IndexModel

from beanie.fields import IndexModelField

pytestmark = pytest.mark.unit

LOGGER_FAMILY = "beanie"


def make(keys: Any, **options: Any) -> IndexModelField:
    return IndexModelField(IndexModel(keys, **options))


def described(info: dict[str, Any]) -> list[IndexModelField]:
    return IndexModelField.from_pymongo_index_information(info)


class IndexList(BaseModel):
    indexes: list[IndexModelField] = []


def test_a_description_holds_its_name_keys_fields_and_options():
    field = make([("b", 1), ("a", -1)], unique=True, name="mine")

    assert isinstance(field.index, IndexModel)
    assert (field.name, field.keys, field.fields, field.options) == (
        "mine",
        (("b", 1), ("a", -1)),
        ("a", "b"),
        (("name", "mine"), ("unique", True)),
    )


def test_pymongo_names_a_description_without_a_name_after_its_keys():
    field = make([("a", 1)])

    assert field.name == "a_1"
    assert field.options == (("name", "a_1"),)


def test_equality_follows_the_whole_keys_and_the_options():
    assert make([("a", 1), ("b", 1)]) == make([("a", 1), ("b", 1)])
    assert make([("a", 1), ("b", 1)]) != make([("b", 1), ("a", 1)])
    assert make([("a", 1)]) != make([("a", -1)])
    assert make("a", unique=True) != make("a")
    assert make("a") != make("b")
    assert make("a", name="x") == make("a", name="x")
    assert make("a", name="x") != make("a", name="y")
    assert make([("a", 1), ("b", 1)], name="x") != make(
        [("b", 1), ("a", 1)], name="x"
    )


def test_a_description_is_never_equal_to_a_foreign_object_and_never_raises():
    field = make("a")

    assert field != None
    assert field != "a"
    assert field != 5
    assert field != field.index
    assert field not in [None, "a", 5, object()]
    assert field in [None, make("a")]


def test_equal_descriptions_hash_alike_also_with_a_list_inside_an_option():
    assert hash(make("a")) == hash(make("a"))
    assert hash(make([("a", 1)])) != hash(make([("a", -1)]))
    listed = {"a": {"$in": [1, 2]}}
    with_list = make("a", partialFilterExpression=listed)
    assert hash(with_list) == hash(
        make("a", partialFilterExpression={"a": {"$in": [1, 2]}})
    )
    assert len({make("a"), make("a"), make("a", unique=True)}) == 2
    assert len({make([("a", 1)]), make([("a", -1)])}) == 2
    assert {make("a"): "found"}[make("a")] == "found"


def test_the_text_of_a_description_is_stable():
    assert repr(make("a", unique=True)) == (
        "IndexModelField(a_1, ('a',), (('name', 'a_1'), ('unique', True)))"
    )


def test_same_fields_compares_the_sorted_field_names_only():
    declared = make([("room", 1), ("starts_at", -1)], name="room_starts_at")
    other = make([("starts_at", 1), ("room", 1)])

    assert declared.same_fields(other) is True
    assert (declared == other) is False
    assert make("a").same_fields(make("a", unique=True))
    assert make([("a", 1), ("b", 1)]).same_fields(make([("b", 1), ("a", 1)]))
    assert not make("a").same_fields(make("b"))
    assert not make([("a", 1), ("b", 1)]).same_fields(make("a"))
    assert not make("a").same_fields(make([("a", 1), ("b", 1)]))


def test_list_to_index_model_gives_the_pymongo_models_in_the_same_order():
    first, second = make("a"), make("b", unique=True)

    assert IndexModelField.list_to_index_model([first, second]) == [
        first.index,
        second.index,
    ]
    assert IndexModelField.list_to_index_model([]) == []


def test_the_index_of_the_right_list_takes_the_place_of_the_same_keys(caplog):
    left = [make("a", unique=True, name="left_a"), make("b")]
    right = [make("a", unique=True, name="right_a"), make("c")]

    with caplog.at_level(logging.WARNING, logger=LOGGER_FAMILY):
        merged = IndexModelField.merge_indexes(left, right)

    assert [item.name for item in merged] == ["right_a", "b_1", "c_1"]
    assert caplog.records == []


def test_the_unique_index_of_the_page_takes_the_place_of_the_first(caplog):
    first = make("room", name="room_1")
    second = make([("starts_at", -1)])
    unique = make("room", name="room_1", unique=True)

    with caplog.at_level(logging.WARNING, logger=LOGGER_FAMILY):
        merged = IndexModelField.merge_indexes([first, second], [unique])

    assert [item.name for item in merged] == ["room_1", "starts_at_-1"]
    assert merged[0] is unique
    assert [record.getMessage() for record in caplog.records] == [
        "Index on ('room',) is declared twice with different options, "
        "{} and {'unique': True}; the later one is used."
    ]


def test_another_direction_or_key_order_is_a_separate_index_in_a_merge(caplog):
    left = [make([("a", 1), ("b", 1)], name="ab")]
    right = [
        make([("a", 1), ("b", -1)], name="ab_down"),
        make([("b", 1), ("a", 1)], name="ba"),
    ]

    with caplog.at_level(logging.WARNING, logger=LOGGER_FAMILY):
        merged = IndexModelField.merge_indexes(left, right)
        one_list = IndexModelField.merge_indexes(right, [])

    assert [item.name for item in merged] == ["ab", "ab_down", "ba"]
    assert [item.name for item in one_list] == ["ab_down", "ba"]
    assert IndexModelField.merge_indexes([*left, *right], []) == merged
    assert caplog.records == []


def test_an_index_of_the_same_name_is_replaced_even_with_other_keys(caplog):
    left = [make([("a", 1)], name="by_a"), make([("b", 1)])]
    right = [make([("a", -1)], name="by_a")]

    with caplog.at_level(logging.WARNING, logger=LOGGER_FAMILY):
        merged = IndexModelField.merge_indexes(left, right)

    assert [item.name for item in merged] == ["by_a", "b_1"]
    assert [item.keys for item in merged] == [(("a", -1),), (("b", 1),)]


def test_a_merge_without_an_overlap_joins_the_lists_and_empty_lists_are_fine():
    left, right = [make("a")], [make("b")]

    assert IndexModelField.merge_indexes(left, right) == left + right
    assert IndexModelField.merge_indexes([], []) == []
    assert IndexModelField.merge_indexes(left, []) == left
    assert IndexModelField.merge_indexes([], right) == right


def test_a_merge_warns_when_the_indexes_differ_in_more_than_the_name(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER_FAMILY):
        merged = IndexModelField.merge_indexes(
            [make("a", unique=True), make("b")], [make("a")]
        )

    assert merged == [make("a"), make("b")]
    assert [
        (record.levelname, record.getMessage()) for record in caplog.records
    ] == [
        (
            "WARNING",
            "Index on ('a',) is declared twice with different options, "
            "{'unique': True} and {}; the later one is used.",
        )
    ]


def test_a_merge_does_not_warn_for_other_names_or_equal_options(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER_FAMILY):
        other_names = IndexModelField.merge_indexes(
            [make("a", name="one")], [make("a", name="two")]
        )
        equal = IndexModelField.merge_indexes(
            [make("a", unique=True)], [make("a", unique=True)]
        )

    assert [item.name for item in other_names] == ["two"]
    assert equal == [make("a", unique=True)]
    assert caplog.records == []


def test_the_type_accepts_an_index_model():
    result = TypeAdapter(IndexModelField).validate_python(
        IndexModel([("a", 1), ("b", -1)])
    )

    assert isinstance(result, IndexModelField)
    assert result.fields == ("a", "b")


@pytest.mark.parametrize(
    "value, name, keys, fields",
    [
        ("title", "title_1", (("title", 1),), ("title",)),
        (
            [("room", 1), ("starts_at", -1)],
            "room_1_starts_at_-1",
            (("room", 1), ("starts_at", -1)),
            ("room", "starts_at"),
        ),
        (
            {"created": -1, "title": 1},
            "created_-1_title_1",
            (("created", -1), ("title", 1)),
            ("created", "title"),
        ),
    ],
    ids=["bare field name", "key-pair list", "key-direction dict"],
)
def test_the_type_accepts_v2_shorthand_forms_for_keys(
    value, name, keys, fields
):
    result = TypeAdapter(IndexModelField).validate_python(value)

    assert isinstance(result, IndexModelField)
    assert (result.name, result.keys, result.fields, result.options) == (
        name,
        keys,
        fields,
        (("name", name),),
    )


def test_a_dict_shorthand_with_non_direction_values_is_refused():
    with pytest.raises(ValidationError) as caught:
        TypeAdapter(IndexModelField).validate_python(
            {"keys": [("title", 1)], "unique": True}
        )

    (error,) = caught.value.errors()
    assert error["type"] == "value_error"
    assert error["msg"].endswith(INDEX_HINT_SENTENCE)


@pytest.mark.parametrize(
    "value, text",
    [
        (None, "<class 'NoneType'>"),
        (5, "<class 'int'>"),
        (
            make("a"),
            "an index is given as an IndexModel or its keys",
        ),
    ],
    ids=["none", "number", "a description"],
)
def test_the_type_refuses_everything_else_with_a_value_error(value, text):
    with pytest.raises(ValidationError) as caught:
        TypeAdapter(IndexModelField).validate_python(value)

    (error,) = caught.value.errors()
    assert error["type"] == "value_error"
    assert error["msg"].startswith("Value error, ")
    assert text in error["msg"]


INDEX_HINT_SENTENCE = (
    " Pass an IndexModel, or the keys of one, for example [('name', 1)]."
)


@pytest.mark.parametrize(
    "value", [None, 5, make("a")], ids=["none", "number", "a description"]
)
def test_the_refusal_of_the_type_carries_its_hint_in_the_text(value):
    with pytest.raises(ValidationError) as caught:
        TypeAdapter(IndexModelField).validate_python(value)

    (error,) = caught.value.errors()
    assert error["msg"].endswith(INDEX_HINT_SENTENCE)
    assert str(caught.value).count("Pass an IndexModel") == 1


def test_the_type_reports_the_position_of_a_wrong_entry_in_a_list():
    holder = IndexList(indexes=[IndexModel([("b", 1)])])
    assert [item.fields for item in holder.indexes] == [("b",)]

    with pytest.raises(ValidationError) as caught:
        IndexList(indexes=[IndexModel([("b", 1)]), None])

    assert caught.value.errors()[0]["loc"] == ("indexes", 1)


def test_the_report_of_pymongo_becomes_descriptions_with_whole_directions():
    result = described({"a_1": {"v": 2, "key": [("a", 1.0)], "unique": True}})

    assert len(result) == 1
    field = result[0]
    assert field.name == "a_1"
    assert list(field.index.document["key"].items()) == [("a", 1)]
    assert type(field.index.document["key"]["a"]) is int
    assert field.index.document["unique"] is True
    assert field == make("a", name="a_1", unique=True)
    assert dict(field.options) == {"name": "a_1", "unique": True}
    assert field.index.document["v"] == 2


def test_every_float_direction_of_a_compound_entry_becomes_a_whole_number():
    field = described({"x": {"key": [("a", 1.0), ("b", -1.0)]}})[0]

    keys = list(field.index.document["key"].items())
    assert keys == [("a", 1), ("b", -1)]
    assert all(type(direction) is int for _, direction in keys)
    assert field.keys == (("a", 1), ("b", -1))


@pytest.mark.parametrize("kind", ["text", "2dsphere", "hashed"])
def test_the_direction_of_a_special_index_stays_as_it_is(kind):
    field = described({"x": {"key": [("a", kind)]}})[0]

    assert list(field.index.document["key"].items()) == [("a", kind)]


def test_other_details_of_an_entry_are_options_of_the_description():
    details = {
        "v": 2,
        "key": [("a", "text")],
        "weights": {"a": 1},
        "default_language": "english",
        "partialFilterExpression": {"b": {"$gt": 1}},
        "2dsphereIndexVersion": 3,
    }

    field = described({"t": details})[0]

    for name in (
        "weights",
        "default_language",
        "partialFilterExpression",
        "2dsphereIndexVersion",
    ):
        assert field.index.document[name] == details[name]
    assert dict(field.options)["default_language"] == "english"


def test_keys_given_as_a_mapping_keep_their_order_and_become_whole_numbers():
    result = described({"a_1": {"key": {"a": 1.0, "b": -1}}})

    assert [item.keys for item in result] == [(("a", 1), ("b", -1))]
    assert list(result[0].index.document["key"].items()) == [
        ("a", 1),
        ("b", -1),
    ]


def test_the_report_keeps_the_order_leaves_the_input_alone_and_may_be_empty():
    info = {
        "b_1": {"key": [("b", 1)]},
        "_id_": {"v": 2, "key": [("_id", 1)]},
        "a_1": {"v": 2, "key": [("a", 1.0)], "unique": True},
    }
    snapshot = copy.deepcopy(info)

    assert [field.name for field in described(info)] == ["b_1", "a_1"]
    assert info == snapshot
    assert described({}) == []


@pytest.mark.parametrize("direction", [1, 1.0])
def test_the_default_index_on_the_id_alone_is_left_out(direction):
    assert described({"_id_": {"v": 2, "key": [("_id", direction)]}}) == []


@pytest.mark.parametrize(
    "key",
    [
        [("a", 1), ("_id", 1)],
        [("_id", -1)],
        [("_id", 1), ("a", 1)],
        [("_id", "hashed")],
    ],
    ids=["id second", "id descending", "id first", "id hashed"],
)
def test_every_other_index_that_holds_the_id_is_kept(key):
    assert len(described({"x": {"key": key}})) == 1
