"""Schema IR serialization round trips, determinism, forward compatibility, and
reader error reporting."""

import copy
import json

import pytest

from beanie.exceptions import IRError, IRVersionError
from beanie.platform.introspection._ir import IR_VERSION
from beanie.platform.introspection._serialize import (
    dumps,
    from_dict,
    loads,
    to_dict,
)
from tests.support.introspection import rich_schema

pytestmark = pytest.mark.unit

SCHEMA_REWRITE_HINT = "beanie inspect --out schema.json"


# -------------------------------------------------------------- round trips


def test_dict_round_trip():
    schema = rich_schema()
    assert from_dict(to_dict(schema)) == schema


def test_json_round_trip():
    schema = rich_schema()
    assert loads(dumps(schema)) == schema


def test_dumps_is_deterministic_and_ends_with_newline():
    first = dumps(rich_schema())
    second = dumps(rich_schema())
    assert first == second
    assert first.endswith("\n")


def test_dumps_is_valid_json_with_version():
    data = json.loads(dumps(rich_schema()))
    assert data["ir_version"] == IR_VERSION


def test_dump_is_insensitive_to_construction_order():
    schema = rich_schema()
    data = to_dict(schema)
    reordered = copy.deepcopy(data)
    reordered["collections"].reverse()
    assert from_dict(reordered) == schema
    assert dumps(from_dict(reordered)) == dumps(schema)


def test_to_dict_is_json_safe():
    json.dumps(to_dict(rich_schema()))


def test_newer_version_is_refused_with_a_clear_message():
    data = to_dict(rich_schema())
    data["ir_version"] = IR_VERSION + 1
    with pytest.raises(IRVersionError, match="newer") as caught:
        from_dict(data)
    assert "pip install -U 'beanie'" in caught.value.beanie_hint


@pytest.mark.parametrize("version", [0, -1, "1", None, 1.5, True])
def test_invalid_version_is_refused(version):
    data = to_dict(rich_schema())
    data["ir_version"] = version
    with pytest.raises(IRError, match="ir_version") as caught:
        from_dict(data)
    assert "Set ir_version to a positive integer" in caught.value.beanie_hint
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_missing_version_is_refused():
    data = to_dict(rich_schema())
    del data["ir_version"]
    with pytest.raises(IRError, match="ir_version") as caught:
        from_dict(data)
    assert "Set ir_version to a positive integer" in caught.value.beanie_hint
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_unknown_type_kind_is_refused():
    data = to_dict(rich_schema())
    data["collections"][0]["id_type"] = [{"kind": "mystery"}]
    with pytest.raises(IRError, match="kind") as caught:
        from_dict(data)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_missing_required_key_is_refused():
    data = to_dict(rich_schema())
    del data["collections"][0]["name"]
    with pytest.raises(IRError, match="name") as caught:
        from_dict(data)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_wrong_value_type_is_refused():
    data = to_dict(rich_schema())
    data["collections"][0]["notes"] = "not a list"
    with pytest.raises(IRError, match="notes") as caught:
        from_dict(data)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_invalid_literal_is_reported_as_ir_error():
    data = to_dict(rich_schema())
    data["collections"][0]["kind"] = "table"
    with pytest.raises(IRError, match="kind") as caught:
        from_dict(data)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_top_level_must_be_an_object():
    with pytest.raises(IRError, match="expected an object") as caught:
        from_dict([])
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint
    with pytest.raises(IRError, match="expected an object") as caught:
        loads("[1, 2]")
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint
    with pytest.raises(IRError, match="invalid JSON") as caught:
        loads("{not json")
    assert "not valid JSON" in caught.value.beanie_hint
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_unknown_extra_keys_are_ignored_for_forward_compatibility():
    data = to_dict(rich_schema())
    data["something_new"] = 1
    data["collections"][0]["something_newer"] = {"x": 1}
    assert from_dict(data) == rich_schema()


# ----------------------------------------------------------- reader errors

BASE = to_dict(rich_schema())
ORDERS_INDEX = 1


def _changed(edit):
    data = copy.deepcopy(BASE)
    edit(data["collections"][ORDERS_INDEX])
    return data


def _field(collection, name="customer_id"):
    return next(f for f in collection["root"]["fields"] if f["name"] == name)


@pytest.mark.parametrize(
    "edit, message",
    [
        (
            lambda c: _field(c).update(presence="high"),
            "presence: expected a number",
        ),
        (
            lambda c: _field(c).update(presence=True),
            "presence: expected a number",
        ),
        (lambda c: _field(c).update(name=5), "name: expected a string"),
        (lambda c: _field(c).update(source=5), "source: expected a string"),
        (
            lambda c: _field(c).update(required="yes"),
            "required: expected a boolean",
        ),
        (
            lambda c: _field(c).update(nullable=1),
            "nullable: expected a boolean",
        ),
        (
            lambda c: _field(c)["constraints"].update(minimum="low"),
            "minimum: expected a number or null",
        ),
        (
            lambda c: _field(c)["constraints"].update(min_length=1.5),
            "min_length: expected an integer or null",
        ),
        (
            lambda c: _field(c)["constraints"].update(min_length=True),
            "min_length: expected an integer or null",
        ),
        (
            lambda c: _field(c)["constraints"].update(pattern=5),
            "pattern: expected a string or null",
        ),
        (
            lambda c: _field(c)["constraints"].update(enum=[{}]),
            "enum: expected scalar values",
        ),
        (
            lambda c: _field(c)["hints"].update(classes=[1]),
            "classes: expected strings",
        ),
        (
            lambda c: _field(c)["hints"].update(sensitive="yes"),
            "sensitive: expected a boolean",
        ),
        (
            lambda c: _field(c)["hints"].update(format=3),
            "format: expected a string or null",
        ),
        (lambda c: _field(c).update(constraints=[]), "constraints"),
        (lambda c: _field(c).update(hints="x"), "hints"),
    ],
)
def test_a_wrong_value_in_a_field_is_refused_with_its_place(edit, message):
    with pytest.raises(IRError, match=message) as caught:
        from_dict(_changed(edit))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


@pytest.mark.parametrize(
    "keys, message",
    [
        ([["a"]], r"keys\[0\]: expected \[name, direction\]"),
        ([["a", 1.5]], r"keys\[0\]: expected \[name, direction\]"),
        ([[1, 1]], r"keys\[0\]: expected \[name, direction\]"),
        (["a"], r"keys\[0\]: expected \[name, direction\]"),
        ([["a", 1, 2]], r"keys\[0\]: expected \[name, direction\]"),
    ],
)
def test_a_wrong_index_key_is_refused(keys, message):
    with pytest.raises(IRError, match=message) as caught:
        from_dict(_changed(lambda c: c["indexes"][0].update(keys=keys)))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_an_index_flag_of_the_wrong_kind_is_refused():
    with pytest.raises(IRError, match="unique: expected a boolean") as caught:
        from_dict(_changed(lambda c: c["indexes"][0].update(unique="yes")))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_an_index_without_a_name_is_refused():
    def edit(collection):
        del collection["indexes"][0]["name"]

    with pytest.raises(IRError, match="name") as caught:
        from_dict(_changed(edit))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_an_expiry_that_is_not_a_number_is_refused():
    def edit(collection):
        collection["indexes"][0]["expire_after_seconds"] = "soon"

    with pytest.raises(IRError, match="expire_after_seconds") as caught:
        from_dict(_changed(edit))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_a_collection_root_that_is_not_an_object_is_refused():
    def edit(collection):
        collection["root"] = {"kind": "scalar", "bson_type": "string"}

    with pytest.raises(
        IRError, match="root: expected an object type"
    ) as caught:
        from_dict(_changed(edit))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_a_collection_without_a_root_is_refused():
    def edit(collection):
        del collection["root"]

    with pytest.raises(IRError, match="missing required key 'root'") as caught:
        from_dict(_changed(edit))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


@pytest.mark.parametrize("key", ["sampled", "estimated_total", "seed"])
def test_a_stat_that_is_not_an_integer_is_refused(key):
    with pytest.raises(IRError, match=key) as caught:
        from_dict(_changed(lambda c: c["stats"].update({key: "many"})))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_a_stats_object_that_is_not_an_object_is_refused():
    with pytest.raises(IRError, match="stats") as caught:
        from_dict(_changed(lambda c: c.update(stats=[1])))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


@pytest.mark.parametrize("key", ["server", "database", "generated_at"])
def test_a_missing_top_level_key_is_refused(key):
    data = copy.deepcopy(BASE)
    del data[key]
    with pytest.raises(IRError, match=key) as caught:
        from_dict(data)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_a_server_of_the_wrong_shape_is_refused():
    data = copy.deepcopy(BASE)
    data["server"] = "mongod"
    with pytest.raises(IRError, match="server") as caught:
        from_dict(data)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_a_value_the_constructor_rejects_is_an_ir_error():
    with pytest.raises(IRError, match="presence") as caught:
        from_dict(_changed(lambda c: _field(c).update(presence=2.0)))
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_deeply_nested_json_raises_ir_error_instead_of_recursion_error():
    deep_json = "[" * 100000 + "]" * 100000
    with pytest.raises(IRError, match="deep") as caught:
        loads(deep_json)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


@pytest.mark.parametrize("shape_kind", ["array", "object", "dynamic_keys"])
def test_deeply_nested_ir_raises_ir_error_instead_of_recursion_error(
    shape_kind,
):
    node: dict[str, object] = {"kind": "scalar", "bson_type": "string"}
    for _ in range(3000):
        if shape_kind == "array":
            node = {"kind": "array", "items": [node]}
        elif shape_kind == "object":
            node = {
                "kind": "object",
                "fields": [{"name": "child", "types": [node]}],
            }
        else:
            node = {
                "kind": "object",
                "fields": [],
                "dynamic_keys": {"key_pattern": None, "value_types": [node]},
            }
    data = copy.deepcopy(BASE)
    data["collections"][ORDERS_INDEX]["root"]["fields"][0]["types"] = [node]
    with pytest.raises(IRError, match="deep") as caught:
        from_dict(data)
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_ir_error_path_is_not_duplicated_when_nested_errors_bubble_up():
    bad_id = copy.deepcopy(BASE)
    bad_id["collections"][0]["id_type"] = [{"kind": "mystery"}]
    with pytest.raises(IRError) as caught:
        from_dict(bad_id)
    message = str(caught.value)
    assert message.startswith("$.collections[0].id_type[0]:")
    assert message.count("$.collections[0]") == 1
    assert not message.startswith("$: ")

    bad_field_type = _changed(
        lambda c: _field(c).update(types=[{"kind": "mystery"}])
    )
    with pytest.raises(IRError) as caught:
        from_dict(bad_field_type)
    message = str(caught.value)
    assert message.count(f"$.collections[{ORDERS_INDEX}]") == 1
    assert not message.startswith("$: ")

    bad_presence = _changed(lambda c: _field(c).update(presence=2.0))
    with pytest.raises(IRError) as caught:
        from_dict(bad_presence)
    message = str(caught.value)
    assert message.count(f"$.collections[{ORDERS_INDEX}]") == 1
    assert not message.startswith("$: ")

    bad_kind = copy.deepcopy(BASE)
    bad_kind["collections"][0]["kind"] = "table"
    with pytest.raises(IRError) as caught:
        from_dict(bad_kind)
    message = str(caught.value)
    assert message.count("$.collections[0]") == 1
    assert not message.startswith("$: ")

    dup_col = copy.deepcopy(BASE)
    dup_col["collections"].append(copy.deepcopy(dup_col["collections"][0]))
    with pytest.raises(IRError, match="duplicate collection") as caught:
        from_dict(dup_col)
    message = str(caught.value)
    assert message.startswith("$: ")
    assert message.count("$: ") == 1
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint


def test_missing_ir_migration_raises_ir_version_error_and_chains_steps():
    from beanie.platform.introspection._serialize import (
        _MIGRATIONS,
        _from_dict,
    )

    assert set(_MIGRATIONS) == set(range(1, IR_VERSION))

    data = copy.deepcopy(BASE)
    with pytest.raises(IRVersionError, match="migration") as caught:
        _from_dict(data, ir_version=2, migrations={})
    assert SCHEMA_REWRITE_HINT in caught.value.beanie_hint

    def step_1_to_2(doc):
        return {**doc, "database": f"{doc['database']}_v2"}

    def step_2_to_3(doc):
        return {**doc, "database": f"{doc['database']}_v3"}

    upgraded = _from_dict(
        data,
        ir_version=3,
        migrations={1: step_1_to_2, 2: step_2_to_3},
    )
    assert upgraded.database == f"{BASE['database']}_v2_v3"
