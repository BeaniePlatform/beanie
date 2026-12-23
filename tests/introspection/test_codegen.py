"""Code generation, module merging, validator extra-key notes, nested cell
name checks, and collection selection validation."""

import ast
import dataclasses
import datetime
import textwrap

import pytest
from bson import Decimal128, ObjectId
from pydantic import BaseModel, ValidationError

from beanie import Document
from beanie._rights_patterns import Name
from beanie.exceptions import GenerationError, IntrospectionError
from beanie.platform.introspection import (
    _builder,
    _inspector,
)
from beanie.platform.introspection import (
    _codegen as codegen,
)
from beanie.platform.introspection import (
    _validators as validators,
)
from beanie.platform.introspection._description import describe_models
from beanie.platform.introspection._ir import (
    ArrayType,
    DiscriminatorHint,
    DynamicKeys,
    FieldSchema,
    Hints,
    IndexSpec,
    ObjectType,
    SampleStats,
    Scalar,
)
from beanie.platform.introspection._sampler import SampleOptions
from tests.support.database import init_on, scratch_database
from tests.support.introspection import (
    collection_of,
    pythonpath_env,
    rich_schema,
    schema_of,
)
from tests.support.process import run_python

pytestmark = pytest.mark.unit


# ----------------------------------------------------------------- helpers


def _load(source: str) -> dict:
    namespace: dict = {"__name__": "generated_models"}
    exec(compile(source, "<generated>", "exec"), namespace)
    return namespace


def _generate(schema=None, **kwargs) -> str:
    return codegen.generate_source(schema or rich_schema(), **kwargs)


@pytest.fixture
async def scratch_db():
    async with scratch_database("codegen") as database:
        yield database


@pytest.fixture
def load_ready(scratch_db):
    """Execute generated source and bind the Document classes to scratch_db."""

    async def go(source: str) -> dict:
        namespace = _load(source)
        models = [
            value
            for value in namespace.values()
            if isinstance(value, type)
            and issubclass(value, Document)
            and value.__module__ == "generated_models"
        ]
        await init_on(scratch_db, *models, skip_indexes=True)
        return namespace

    return go


# ------------------------------------------------------------------ output


def test_output_is_valid_python():
    ast.parse(_generate())


def test_output_is_deterministic():
    assert _generate() == _generate()


def test_header_says_where_it_came_from_but_never_leaks_a_uri():
    source = _generate()
    header = "\n".join(
        line for line in source.splitlines() if line.startswith("#")
    )
    assert "generated" in header.lower()
    assert "shop" in header
    assert "mongodb:" not in source
    assert "mongodb+srv:" not in source


def test_classes_are_documents_with_settings():
    namespace = _load(_generate())
    orders = namespace["Orders"]
    assert issubclass(orders, Document)
    assert orders.Settings.name == "orders"


def test_a_discriminator_is_mentioned_in_the_class_docstring():
    source = _generate()
    assert "told apart by 'kind'" in source


def test_views_are_not_generated():
    namespace = _load(_generate())
    assert "Customers" not in namespace


def test_only_and_exclude():
    schema = schema_of(
        collection_of("alpha"),
        collection_of("beta"),
        collection_of("gamma"),
    )
    only = _load(_generate(schema, only=[Name("alpha"), Name("gamma")]))
    assert {"Alpha", "Gamma"} <= set(only)
    assert "Beta" not in only
    excluded = _load(_generate(schema, exclude=[Name("beta")]))
    assert "Beta" not in excluded


def test_fields_and_requiredness():
    orders = _load(_generate())["Orders"]
    fields = orders.model_fields
    assert {"status", "items", "customer_id", "email", "uuid"} <= set(fields)
    assert fields["status"].is_required()
    assert not fields["customer_id"].is_required()


async def test_generated_models_validate_documents(load_ready):
    orders = (await load_ready(_generate()))["Orders"]
    loaded = orders.model_validate(
        {
            "status": "paid",
            "items": [{"sku": "a", "qty": 2}],
            "customer_id": ObjectId(),
            "unknown_extra": 1,
        }
    )
    assert loaded.items[0].sku == "a"
    assert loaded.model_dump()["unknown_extra"] == 1
    with pytest.raises(ValidationError):
        orders.model_validate({"items": []})


async def test_invalid_keys_are_aliased(load_ready):
    schema = schema_of(
        collection_of(
            "things",
            FieldSchema("first-name", (Scalar("string"),)),
            FieldSchema("class", (Scalar("string"),)),
        )
    )
    things = (await load_ready(_generate(schema)))["Things"]
    assert things.model_fields["first_name"].alias == "first-name"
    loaded = things.model_validate({"first-name": "a", "class": "b"})
    assert loaded.model_dump(by_alias=True)["first-name"] == "a"
    assert loaded.model_dump(by_alias=True)["class"] == "b"


async def test_custom_id_type(load_ready):
    schema = schema_of(
        collection_of(
            "things",
            FieldSchema("count", (Scalar("int"),)),
            id_type=(Scalar("string"),),
        )
    )
    things = (await load_ready(_generate(schema)))["Things"]
    assert things.model_validate({"_id": "abc"}).id == "abc"


def test_nested_objects_are_generated_once_per_shape():
    source = _generate(rich_schema())
    assert source.count("class OrdersItems") == 1


# -------------------------------------------------------------------- enums


def _enum_schema(values=("new", "paid", "shipped"), sensitive=False):
    return schema_of(
        collection_of(
            "things",
            FieldSchema(
                "status",
                (Scalar("string"),),
                hints=Hints(enum_values=values, sensitive=sensitive),
            ),
        )
    )


async def test_enums_are_off_by_default(load_ready):
    source = _generate(_enum_schema())
    assert "Enum" not in source
    things = (await load_ready(source))["Things"]
    assert things.model_validate({"status": "other"}).status == "other"


async def test_enums_on_request(load_ready):
    source = _generate(_enum_schema(), enums=True)
    assert "Enum" in source
    things = (await load_ready(source))["Things"]
    assert things.model_validate({"status": "new"}).status == "new"
    with pytest.raises(ValidationError):
        things.model_validate({"status": "other"})


def test_sensitive_fields_never_get_enum_members():
    schema = _enum_schema(values=("topsecretvalue",), sensitive=True)
    source = _generate(schema, enums=True)
    assert "topsecretvalue" not in source


# ----------------------------------------------------- merging into a module

EXISTING = '''"""My models."""

from beanie import Document


class Orders(Document):
    # hand written, do not touch
    total: float = 0.0

    class Settings:
        name = "orders"


def helper():
    return 42
'''


def _merge(existing=EXISTING, **kwargs):
    schema = schema_of(
        collection_of("orders", FieldSchema("total", (Scalar("double"),))),
        collection_of("customers", FieldSchema("name", (Scalar("string"),))),
    )
    return codegen.merge_into_module(existing, schema, **kwargs)


def test_missing_classes_are_appended_and_existing_ones_skipped():
    result = _merge()
    assert result.added == ("Customers",)
    assert result.skipped == ("Orders",)
    namespace = _load(result.source)
    assert issubclass(namespace["Customers"], Document)
    assert namespace["helper"]() == 42


def test_existing_code_is_left_byte_for_byte_alone():
    result = _merge()
    body = EXISTING.split("\n\n", 1)[1]
    assert body in result.source
    assert "# hand written, do not touch" in result.source
    assert result.source.count("class Orders(") == 1


def test_original_lines_keep_their_order():
    result = _merge()
    original = EXISTING.splitlines()
    position = 0
    lines = result.source.splitlines()
    for line in original:
        position = lines.index(line, position) + 1


def test_merging_again_changes_nothing():
    first = _merge()
    second = _merge(first.source)
    assert second.source == first.source
    assert second.added == ()
    assert set(second.skipped) == {"Orders", "Customers"}


def test_imports_are_added_only_when_missing():
    result = _merge()
    import_lines = [
        line
        for line in result.source.splitlines()
        if line.startswith(("import ", "from "))
    ]
    assert len(import_lines) == len(set(import_lines))
    assert result.source.count("from beanie import Document") == 1


def test_selected_collections_only():
    result = _merge(collections=[Name("customers")])
    assert result.added == ("Customers",)
    assert result.skipped == ()


def test_empty_existing_source():
    result = _merge("")
    assert set(result.added) == {"Orders", "Customers"}
    _load(result.source)


def test_syntax_errors_are_reported_without_producing_output():
    broken = "x = 1\ny = 2\ndef broken(:\n"
    with pytest.raises(GenerationError, match="not valid Python") as caught:
        _merge(broken)
    assert "line 3" in str(caught.value)
    assert isinstance(caught.value.__cause__, SyntaxError)
    assert "syntax" in caught.value.beanie_hint.lower()


# --------------------------------------------------- against a live database


async def test_generated_code_loads_real_documents(scratch_db):
    await scratch_db["orders"].insert_many(
        [
            {
                "_id": ObjectId(),
                "status": "paid" if i % 2 else "new",
                "total": Decimal128(f"{i}.25"),
                "created": datetime.datetime(2026, 1, 1 + i),
                "items": [{"sku": f"s{i}", "qty": i}],
                "optional_thing": "x" if i % 3 == 0 else None,
            }
            for i in range(12)
        ]
    )
    inferred = await _inspector.inspect_collection(
        scratch_db, "orders", options=SampleOptions(strategy="full")
    )
    namespace = _load(_generate(schema_of(inferred)))
    orders = namespace["Orders"]
    await init_on(scratch_db, orders, skip_indexes=True)
    assert len(await orders.find_all().to_list()) == 12


def test_odd_unicode_keys_and_values_still_give_source_that_compiles():
    schema = schema_of(
        collection_of(
            "x²",
            FieldSchema("x²", (Scalar("string"),)),
            FieldSchema(
                "level",
                (Scalar("string"),),
                hints=Hints(enum_values=("a½", "n¹")),
            ),
        )
    )
    source = _generate(schema, enums=True)
    ast.parse(source)
    assert "'x²'" in source or '"x²"' in source


def _links_schema():
    link = FieldSchema(
        "customer",
        (Scalar("dbPointer"),),
        hints=Hints(ref_collection="customers"),
    )
    many = FieldSchema(
        "friends",
        (ArrayType(items=(Scalar("dbPointer"),)),),
        hints=Hints(ref_collection="customers"),
    )
    return schema_of(
        collection_of("orders", link, many),
        collection_of("customers", FieldSchema("name", (Scalar("string"),))),
    )


def test_a_link_is_written_as_a_link_to_the_generated_class():
    source = _generate(_links_schema())
    assert 'customer: Link["Customers"]' in source
    assert 'friends: list[Link["Customers"]]' in source
    assert "from beanie.fields import Link" in source


def test_a_link_to_a_collection_that_is_not_generated_stays_any():
    source = _generate(_links_schema(), only=[Name("orders")])
    assert "customer: Any" in source
    assert "Link" not in source


def test_generated_links_work_whatever_the_order_of_classes(tmp_path):
    (tmp_path / "generated_links.py").write_text(
        _generate(_links_schema()), encoding="utf-8"
    )
    script = textwrap.dedent(
        """
        import asyncio
        import generated_links
        from tests.support.database import init_on, scratch_database

        async def main():
            async with scratch_database("codegen_links") as database:
                await init_on(
                    database,
                    generated_links.Orders,
                    generated_links.Customers,
                    skip_indexes=True,
                )
                customer = generated_links.Customers(name="alice")
                await customer.insert()
                order = generated_links.Orders(
                    customer=customer, friends=[customer]
                )
                await order.insert()
                found = await generated_links.Orders.find_one(fetch_links=True)
                assert found is not None
                assert found.customer.name == "alice"
                assert found.friends[0].name == "alice"

        asyncio.run(main())
        """
    )
    result = run_python(script, env=pythonpath_env(tmp_path), isolated=False)
    assert result.returncode == 0, result.stderr


def test_a_database_name_with_a_newline_stays_inside_the_comment():
    schema = dataclasses.replace(
        rich_schema(), database='shop"\nimport os\nos.system("x")\n#'
    )
    source = _generate(schema)
    tree = ast.parse(source)
    assert not [
        node
        for node in tree.body
        if isinstance(node, ast.Import)
        and any(a.name == "os" for a in node.names)
    ]
    assert "\nimport os" not in source
    assert "\nos.system" not in source
    header = source.splitlines()[0]
    assert header.startswith("#")
    assert "shop" in header


# ----------------------------------------- unions built from whole members


def _one_field(*types):
    return _generate(
        schema_of(collection_of("things", FieldSchema("value", types)))
    )


def _annotation_of(source):
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.AnnAssign)
            and getattr(node.target, "id", "") == "value"
        ):
            return ast.unparse(node.annotation)
    raise AssertionError(source)


MIXED = [
    (
        (
            ArrayType((Scalar("int"), Scalar("string"))),
            ArrayType((Scalar("double"), Scalar("string"))),
        ),
        {"list[int | str]", "list[float | str]"},
    ),
    (
        (
            ArrayType((Scalar("string"), Scalar("int"))),
            ObjectType(
                dynamic_keys=DynamicKeys(
                    value_types=(Scalar("string"), Scalar("int"))
                )
            ),
        ),
        {"list[str | int]", "dict[str, str | int]"},
    ),
    (
        (
            ObjectType(
                dynamic_keys=DynamicKeys(
                    value_types=(Scalar("int"), Scalar("string"))
                )
            ),
            ObjectType(
                dynamic_keys=DynamicKeys(
                    value_types=(Scalar("double"), Scalar("string"))
                )
            ),
        ),
        {"dict[str, int | str]", "dict[str, float | str]"},
    ),
]


def _flatten(node):
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flatten(node.left) + _flatten(node.right)
    return [node]


def _canon(node):
    if isinstance(node, ast.Subscript):
        inner = node.slice
        if isinstance(inner, ast.Tuple):
            key, value = inner.elts
            return (
                f"{ast.unparse(node.value)}[{ast.unparse(key)}, "
                f"{_canon(value)}]"
            )
        return f"{ast.unparse(node.value)}[{_canon(inner)}]"
    parts = _flatten(node)
    if len(parts) == 1:
        return ast.unparse(node)
    return " | ".join(sorted(_canon(part) for part in parts))


def _members_of(source):
    shown = ast.parse(_annotation_of(source), mode="eval").body
    return {_canon(part) for part in _flatten(shown)} - {"None"}


@pytest.mark.parametrize("types, members", MIXED)
def test_a_union_of_containers_keeps_each_container_whole(types, members):
    source = _one_field(*types, Scalar("null"))
    assert _members_of(source) == {
        _canon(ast.parse(m, mode="eval").body) for m in members
    }
    ast.parse(_one_field(*types))


def test_a_binary_uuid_is_two_members_beside_other_types():
    found = _members_of(_one_field(Scalar("binData", 4), Scalar("string")))
    assert {"BsonBinary", "str"} <= found
    assert any(part.endswith("UUID") for part in found)


def test_the_same_member_twice_is_written_once():
    found = _members_of(
        _one_field(ArrayType((Scalar("int"),)), ArrayType((Scalar("int"),)))
    )
    assert found == {"list[int]"}


@pytest.mark.parametrize(
    "existing",
    [
        '"""Models."""',
        "# a\x0c b\nimport os\n",
        "# a\u2028 b\nimport os\n",
        "import os\r\nX = 1\r\n",
        "from __future__ import annotations",
        '"""Models."""\r\nX = 1',
    ],
    ids=[
        "docstring-no-newline",
        "form-feed-in-comment",
        "line-separator-in-comment",
        "crlf",
        "future-last-line-no-newline",
        "crlf-docstring",
    ],
)
def test_merged_source_always_parses(existing):
    result = _merge(existing)
    assert sorted(result.added) == ["Customers", "Orders"]
    ast.parse(result.source)
    assert existing[:6] in result.source


# ----------------------------------------------------------- codegen logic


def _field(name, *types, required=True, nullable=False, presence=1.0, **kw):
    return FieldSchema(
        name=name,
        types=tuple(types),
        required=required,
        nullable=nullable,
        presence=presence,
        **kw,
    )


def _source_of(*fields, **options):
    return codegen.generate_source(
        schema_of(collection_of("things", *fields, **options))
    )


def _line_of(source, name):
    return next(
        line.strip()
        for line in source.splitlines()
        if line.strip().startswith(f"{name}:")
    )


@pytest.mark.parametrize(
    "scalar, annotation",
    [
        (Scalar("string"), "str"),
        (Scalar("long"), "int"),
        (Scalar("double"), "float"),
        (Scalar("bool"), "bool"),
        (Scalar("null"), "None"),
        (Scalar("binData", 0), "bytes"),
        (Scalar("binData", 4), "_uuid.UUID | BsonBinary"),
        (Scalar("binData", 3), "BsonBinary"),
        (Scalar("date"), "_datetime.datetime"),
        (Scalar("regex"), "Any"),
    ],
)
def test_a_scalar_is_written_as_its_python_type(scalar, annotation):
    source = _source_of(_field("value", scalar))
    assert _line_of(source, "value").startswith(f"value: {annotation}")


def test_the_names_a_scalar_needs_are_imported():
    source = _source_of(
        _field("ref_id", Scalar("objectId")),
        _field("price", Scalar("decimal")),
        _field("token", Scalar("binData", 4)),
    )
    assert "PydanticObjectId" in source
    assert "DecimalAnnotation" in source
    assert "BsonBinary" in source
    assert "import uuid as _uuid" in source


def test_a_union_has_each_type_once_and_none_last():
    source = _source_of(
        _field(
            "value",
            Scalar("null"),
            Scalar("string"),
            Scalar("int"),
            Scalar("string"),
        )
    )
    assert (
        _line_of(source, "value")
        == "value: int | str | None  # sample: int, null, string"
    )


def test_a_union_with_any_is_any():
    source = _source_of(_field("value", Scalar("string"), Scalar("regex")))
    assert _line_of(source, "value") == "value: Any  # sample: regex, string"


def test_a_field_without_types_is_any():
    source = _source_of(_field("value"))
    assert _line_of(source, "value") == "value: Any"


def test_a_required_nullable_field_is_written_with_none():
    source = _source_of(_field("name", Scalar("string"), nullable=True))
    assert _line_of(source, "name") == "name: str | None"


def test_an_optional_field_defaults_to_none_and_says_how_often_it_is_there():
    source = _source_of(
        _field("note", Scalar("string"), required=False, presence=0.4)
    )
    assert (
        _line_of(source, "note") == "note: str | None = None  # present in 40%"
    )


def test_an_optional_field_that_is_always_there_has_no_comment():
    source = _source_of(_field("note", Scalar("string"), required=False))
    assert _line_of(source, "note") == "note: str | None = None"


def test_an_optional_any_field_stays_any():
    source = _source_of(_field("note", Scalar("regex"), required=False))
    assert _line_of(source, "note") == "note: Any = None  # sample: regex"


def test_a_name_that_is_not_python_gets_an_alias():
    required = _source_of(_field("first-name", Scalar("string")))
    assert 'Field(alias="first-name")' in required
    optional = _source_of(
        _field("last-name", Scalar("string"), required=False)
    )
    assert 'Field(default=None, alias="last-name")' in optional
    imported = {
        alias.name
        for node in ast.parse(optional).body
        if isinstance(node, ast.ImportFrom) and node.module == "pydantic"
        for alias in node.names
    }
    assert "Field" in imported


def _indexed(spec):
    return _source_of(
        _field("rank", Scalar("int")),
        indexes=(IndexSpec(name="_id_", keys=(("_id", 1),)), spec),
    )


def test_the_default_id_index_is_not_written():
    assert "_id_" not in _indexed(
        IndexSpec(name="rank_1", keys=(("rank", 1),))
    )


def test_an_index_with_options_is_written_with_them():
    source = _indexed(
        IndexSpec(
            name="rank_1",
            keys=(("rank", 1),),
            unique=True,
            sparse=True,
            expire_after_seconds=60,
        )
    )
    assert (
        "        indexes = [\n"
        "            IndexModel(\n"
        '                [("rank", 1)],\n'
        '                name="rank_1",\n'
        "                unique=True,\n"
        "                sparse=True,\n"
        "                expireAfterSeconds=60,\n"
        "            ),\n"
        "        ]\n"
    ) in source


def test_a_long_index_is_written_on_several_lines():
    source = _indexed(
        IndexSpec(
            name="rank_text_long_name_1",
            keys=(("rank", 1), ("other_field", -1)),
            unique=True,
            partial_filter=(
                '{"rank": {"$gt": 5}, "tags": ["a", "b"], '
                '"ok": true, "x": null}'
            ),
            collation='{"locale": "en", "strength": 2}',
        )
    )
    assert "IndexModel(\n" in source
    assert (
        'partialFilterExpression={"rank": {"$gt": 5}, "tags": ["a", "b"], '
        '"ok": True, "x": None}'
    ) in source
    assert 'collation={"locale": "en", "strength": 2}' in source
    ast.parse(source)


def test_a_collection_taken_from_a_validator_says_so():
    collection = collection_of("things", source="validator")
    assert (
        codegen._describe(collection)
        == "Collection 'things', taken from its validator."
    )


def test_a_sampled_collection_says_how_many_documents():
    base = collection_of("things")
    with_total = dataclasses.replace(
        base,
        stats=SampleStats(
            sampled=100, estimated_total=5000, strategy="sample", seed=1
        ),
    )
    assert codegen._describe(with_total) == (
        "Collection 'things', inferred from 100 of about 5000 documents."
    )
    without_total = dataclasses.replace(
        base,
        stats=SampleStats(
            sampled=100, estimated_total=None, strategy="head", seed=None
        ),
    )
    assert codegen._describe(without_total) == (
        "Collection 'things', inferred from 100 documents."
    )


def test_a_discriminator_and_odd_characters_are_written_safely():
    base = collection_of('we"ird\\name')
    hinted = dataclasses.replace(
        base,
        discriminator=DiscriminatorHint(field='ty"pe', values=("a", "b")),
    )
    text = codegen._describe(hinted)
    assert text.startswith("Collection 'we\\\"ird\\\\name'.")
    assert text.endswith("told apart by 'ty\\\"pe'.")


ONE_COLLECTION = schema_of(
    collection_of("things", _field("rank", Scalar("int")))
)


def _merged(existing):
    result = codegen.merge_into_module(existing, ONE_COLLECTION)
    ast.parse(result.source)
    return result


def test_imports_go_after_the_future_import():
    result = _merged(
        '"""Doc."""\nfrom __future__ import annotations\n\nimport os\n'
    )
    lines = result.source.splitlines()
    future = lines.index("from __future__ import annotations")
    assert any(
        line.startswith("from beanie import") for line in lines[future + 1 :]
    )
    assert lines.index("import os") > future


def test_imports_go_above_the_first_existing_import():
    result = _merged("import os\n\nX = 1\n")
    lines = result.source.splitlines()
    assert lines.index("import os") > next(
        i
        for i, line in enumerate(lines)
        if line.startswith("from beanie import")
    )


def test_imports_go_after_a_module_docstring():
    result = _merged('"""Doc."""\n\nX = 1\n')
    lines = result.source.splitlines()
    assert lines[0] == '"""Doc."""'
    assert any(line.startswith("from beanie import") for line in lines[1:5])


def test_imports_go_first_in_a_module_without_any():
    result = _merged("X = 1\n")
    assert result.source.startswith(
        "from beanie import Document\nfrom pydantic import ConfigDict\n\nX = 1\n"
    )


def test_a_name_bound_in_the_module_is_not_used_for_a_nested_class():
    inner = ObjectType(fields=(_field("city", Scalar("string")),))
    schema = schema_of(collection_of("things", _field("address", inner)))
    free = codegen.merge_into_module("X = 1\n", schema)
    taken = codegen.merge_into_module("ThingsAddress = 1\n", schema)
    assert "class ThingsAddress(BaseModel):" in free.source
    assert "class ThingsAddress2(BaseModel):" in taken.source
    assert "address: ThingsAddress2" in taken.source


def test_an_import_that_is_already_there_is_not_added_twice():
    existing = "from beanie import Document\nfrom pydantic import Field\n"
    result = codegen.merge_into_module(existing, ONE_COLLECTION)
    assert result.source.count("from beanie import Document") == 1


def test_a_list_of_scalars_keeps_its_items():
    source = _source_of(_field("tags", ArrayType(items=(Scalar("string"),))))
    assert _line_of(source, "tags") == "tags: list[str]"


def test_a_field_that_became_a_union_says_what_the_sample_saw():
    source = _source_of(
        _field("code", Scalar("string"), Scalar("int")),
        _field("blob", Scalar("string"), ArrayType()),
        _field("name", Scalar("string")),
        _field(
            "note",
            Scalar("string"),
            Scalar("int"),
            required=False,
            presence=0.5,
        ),
    )
    assert _line_of(source, "code").endswith("  # sample: int, string")
    assert _line_of(source, "blob").endswith("  # sample: array, string")
    assert "  # " not in _line_of(source, "name")
    assert _line_of(source, "note").endswith(
        "  # present in 50%; sample: int, string"
    )


def test_an_any_field_says_what_the_sample_saw():
    source = _source_of(_field("odd", Scalar("javascript")))
    assert _line_of(source, "odd").endswith("  # sample: javascript")


def test_the_output_with_the_note_is_deterministic():
    fields = (_field("code", Scalar("string"), Scalar("int")),)
    assert _source_of(*fields) == _source_of(*fields)


def test_a_field_that_looks_sensitive_gets_a_comment_above_it():
    source = _source_of(
        _field("card_number", Scalar("string"), hints=Hints(sensitive=True)),
        _field("name", Scalar("string")),
    )
    lines = [line.strip() for line in source.splitlines()]
    at = lines.index("card_number: str")
    assert lines[at - 1] == (
        "# looks sensitive: mark it Annotated[str, Sensitive()]"
    )
    assert "import Sensitive" not in source
    assert not lines[lines.index("name: str") - 1].startswith("# looks")


def test_a_sensitive_looking_field_is_not_marked_by_the_generator():
    source = _source_of(
        _field("password", Scalar("string"), hints=Hints(sensitive=True))
    )
    assert _line_of(source, "password") == "password: str"
    assert not [
        line
        for line in source.splitlines()
        if "Sensitive" in line and not line.strip().startswith("#")
    ]


# ------------------------------------ validator named fields with extra keys


def _obj_schema(properties=None, **extra):
    schema: dict = {"bsonType": "object", "properties": properties or {}}
    schema.update(extra)
    return schema


def _from_validator(properties, **extra):
    return validators.from_json_schema(_obj_schema(properties, **extra))


def test_named_fields_with_typed_extra_keys_leave_a_note():
    shape = _from_validator(
        {"count": {"bsonType": "int"}},
        additionalProperties={"bsonType": "string"},
    )
    assert any(
        "additionalProperties" in note and "named fields" in note
        for note in shape.notes
    )
    assert shape.root.field("count") is not None


def test_a_nested_object_leaves_the_note_with_its_path():
    shape = _from_validator(
        {
            "inner": _obj_schema(
                {"count": {"bsonType": "int"}},
                patternProperties={"^x": {"bsonType": "string"}},
            )
        }
    )
    assert any(
        note.startswith("inner:") and "patternProperties" in note
        for note in shape.notes
    )


def test_a_pure_map_and_pure_fields_leave_no_such_note():
    map_only = validators.from_json_schema(
        _obj_schema(additionalProperties={"bsonType": "string"})
    )
    fields_only = _from_validator({"count": {"bsonType": "int"}})
    for shape in (map_only, fields_only):
        assert not any("named fields" in note for note in shape.notes)


# ------------------------------------ nested model named like cell variable


class client(BaseModel):
    value: int


class db(BaseModel):
    value: int


class chart(BaseModel):
    value: int


class agg(BaseModel):
    value: int


@pytest.mark.parametrize("nested_cls", [client, db, chart, agg])
def test_a_nested_model_named_like_a_cell_variable_is_a_problem(nested_cls):
    class Holder(Document):
        inner: nested_cls

    found = {p.where: p.why for p in describe_models([Holder]).custom}
    assert "name of a variable of the cell" in found[nested_cls.__name__]


def test_a_nested_model_with_an_ordinary_name_is_no_problem():
    class DetailPart(BaseModel):
        value: int

    class Holder(Document):
        inner: DetailPart

    assert describe_models([Holder]).custom == ()


# ---------------------------------------- only/exclude refuse a bare string


def _users_logs_schema():
    return schema_of(collection_of("users"), collection_of("logs"))


@pytest.mark.parametrize("name", ["only", "exclude"])
@pytest.mark.parametrize(
    "call",
    [
        _builder.build_documents,
        codegen.generate_source,
    ],
)
def test_a_text_instead_of_a_list_is_refused(call, name):
    with pytest.raises(IntrospectionError) as caught:
        call(_users_logs_schema(), **{name: "users"})
    assert name in str(caught.value)
    assert f'{name}=[Name("users")]' in caught.value.beanie_hint


def test_merge_refuses_a_text_for_collections():
    with pytest.raises(IntrospectionError) as caught:
        codegen.merge_into_module(
            "", _users_logs_schema(), collections="users"
        )
    assert 'collections=[Name("users")]' in caught.value.beanie_hint


@pytest.mark.parametrize("name", ["only", "exclude"])
async def test_inspect_database_refuses_a_text(scratch_db, name):
    with pytest.raises(IntrospectionError) as caught:
        await _inspector.inspect_database(scratch_db, **{name: "users"})
    assert f'{name}=[Name("users")]' in caught.value.beanie_hint


def test_a_list_still_works():
    assert set(
        _builder.build_documents(_users_logs_schema(), only=[Name("users")])
    ) == {"users"}


def test_merge_into_module_skips_collection_already_mapped_by_settings_name():
    existing = textwrap.dedent(
        """
        from beanie import Document


        class CustomerOrder(Document):
            total: float

            class Settings:
                name = "orders"
        """
    ).lstrip()
    result = _merge(existing)
    assert result.added == ("Customers",)
    assert result.skipped == ("CustomerOrder",)
    assert "class Orders(" not in result.source
    assert "class CustomerOrder(" in result.source
    assert "class Customers(" in result.source

    second = _merge(result.source)
    assert second.added == ()
    assert second.source == result.source
    assert set(second.skipped) == {"CustomerOrder", "Customers"}


def test_merge_into_module_recognizes_annotated_settings_name():
    existing = textwrap.dedent(
        """
        from beanie import Document


        class HelperDoc(Document):
            label: str

            class Settings:
                use_revision = True


        class RenamedOrder(Document):
            total: float

            class Settings:
                version: int = 1
                name: str = "orders"
        """
    ).lstrip()
    result = _merge(existing)
    assert result.added == ("Customers",)
    assert result.skipped == ("RenamedOrder",)
    assert "class Orders(" not in result.source
