"""ODM usage, query, operator, field, write, and rollback-logging errors:
user-triggerable mistakes raise BeanieError subclasses with hints rather than
bare builtin exceptions, never leak values, and preserve revision state on
failed writes.
"""

import ast
import logging
import pathlib
import pickle
from typing import Annotated, Any
from uuid import UUID, uuid4

import pytest
from bson import DBRef, ObjectId
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from pymongo import IndexModel
from pymongo.errors import BulkWriteError, DuplicateKeyError

import beanie
from beanie import Document
from beanie._odm import functions as agg
from beanie._odm.fields import DeleteRules, IndexModelField, PydanticObjectId
from beanie._odm.operators.update.general import Set
from beanie._odm.queries.spec import QuerySpec
from beanie._odm.settings.frozen import FrozenDict, FrozenList
from beanie._odm.utils.init.orchestrator import _put_back_quietly
from beanie._odm.utils.update_checks import check_update_expressions
from beanie.actions import Delete, Insert, Save, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    BeanieError,
    DocumentNotSavedError,
    ExternalError,
    ModelError,
    ObjectIdError,
    QueryError,
    RevisionConflictError,
    UnknownFieldError,
    UpdateError,
    UsageError,
)
from beanie.fields import BackLink, BeanieObjectId, Indexed, Link
from beanie.operators import All, And, In, Not, NotIn, Or
from tests.support.database import init

pytestmark = pytest.mark.feature

SECRET_TOKEN = "S3CRET-HASH-VALUE"
BEANIE_ROOT = pathlib.Path(beanie.__file__).parent


class BasketItem(Document):
    quantity: int = 0
    limit_value: int = 0
    tags: list[str] = []


class RoomRecord(Document):
    title: str = ""


class HouseRecord(Document):
    title: str = ""
    room: Link[RoomRecord] | None = None


class CustomerAddressPart(BaseModel):
    country: str = "US"


class OrderRecord(Document):
    customer: CustomerAddressPart = CustomerAddressPart()


class LinkTarget(Document):
    score: int = 0


class OtherTarget(Document):
    pass


class LinkOwner(Document):
    link: Link[LinkTarget] | None = None


class BackLinkOwner(Document):
    back_links: list[BackLink[LinkOwner]] = Field(
        default_factory=list, json_schema_extra={"original_field": "link"}
    )


class MetricDocument(Document):
    score: int = 0


class LinkHolderPart(BaseModel):
    target: Link[LinkTarget]


class BackLinkHolderPart(BaseModel):
    back: BackLink[LinkTarget]


class PlainNotePart(BaseModel):
    score: int = 0


# ---- operator and query input errors ----------------------------------------


@pytest.mark.parametrize(
    "build, expected_text, expected_hint",
    [
        (lambda: Not(5).query, "Not()", "Pass a model field comparison"),
        (
            lambda: Not({"quantity": {1: 2}}).query,
            "key that is not text",
            "text keys",
        ),
        (
            lambda: Not({1: 2}).query,
            "must be a model field or str",
            "string field name",
        ),
        (
            lambda: All(BasketItem.tags, 5).query,
            "All(tags, ...)",
            "Pass a list of values",
        ),
        (
            lambda: All(BasketItem.tags, "abc").query,
            "All(tags, ...)",
            "Pass a list of values",
        ),
        (
            lambda: In(BasketItem.quantity, 1).query,
            "In(quantity, ...)",
            "Pass a list of values",
        ),
        (
            lambda: NotIn(BasketItem.quantity, 1).query,
            "NotIn(quantity, ...)",
            "Pass a list of values",
        ),
        (
            lambda: In(BasketItem.quantity, "abc").query,
            "In(quantity, ...)",
            "Pass a list of values",
        ),
    ],
    ids=[
        "not_int",
        "not_bad_nested_key",
        "not_bad_top_key",
        "all_int",
        "all_str",
        "in_int",
        "notin_int",
        "in_str",
    ],
)
async def test_wrong_operator_input_raises_query_error(
    build: Any, expected_text: str, expected_hint: str
) -> None:
    async with init(BasketItem, skip_search_indexes=True):
        with pytest.raises(QueryError) as caught:
            build()
        assert expected_text in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert expected_hint in caught.value.beanie_hint


async def test_valid_operator_collections_and_logical_combinations() -> None:
    async with init(BasketItem, skip_search_indexes=True):
        assert In(BasketItem.quantity, [1, 2]).query == {
            "quantity": {"$in": [1, 2]}
        }
        assert NotIn(BasketItem.quantity, [1, 2]).query == {
            "quantity": {"$nin": [1, 2]}
        }
        assert All(BasketItem.tags, ["x"]).query == {"tags": {"$all": ["x"]}}
        assert In(BasketItem.quantity, range(3)).query == {
            "quantity": {"$in": range(3)}
        }
        assert In(BasketItem.quantity, {1: 2}.keys()).query["quantity"]["$in"]
        assert NotIn(BasketItem.quantity, (v for v in [1])).query["quantity"][
            "$nin"
        ]
        assert In(BasketItem.quantity, (1, 2)).query["quantity"]["$in"] == (
            1,
            2,
        )
        assert All(BasketItem.tags, ("x",)).query["tags"]["$all"] == ("x",)
        assert "$expr" in In(BasketItem.quantity, BasketItem.limit_value).query

        expr = BasketItem.quantity == 1
        for combine in (lambda a, b: a & b, lambda a, b: a | b):
            with pytest.raises(QueryError) as straight:
                combine(expr, True)
            with pytest.raises(QueryError) as mirrored:
                combine(True, expr)
            assert str(straight.value) == str(mirrored.value)

        left = {"quantity": 1} & (BasketItem.limit_value == 2)
        right = (BasketItem.limit_value == 2) & {"quantity": 1}
        assert isinstance(left, And)
        assert left.query == {"$and": [{"quantity": 1}, {"limit_value": 2}]}
        assert right.query == {"$and": [{"limit_value": 2}, {"quantity": 1}]}
        assert isinstance({"quantity": 1} | (BasketItem.limit_value == 2), Or)


async def test_save_refuses_upsert_keyword_with_usage_error() -> None:
    async with init(BasketItem, skip_search_indexes=True):
        doc = await BasketItem(quantity=1).insert()
        options: dict[str, Any] = {"upsert": False}
        with pytest.raises(UsageError) as caught:
            await doc.save(**options)
        assert isinstance(caught.value, BeanieError)
        assert "upsert" in str(caught.value)
        assert (
            caught.value.beanie_hint
            == "Remove 'upsert' from the call; save() sets it."
        )


@pytest.mark.parametrize("length", [0, -1, -50, "3", 2.5, bool])
async def test_to_list_refuses_non_positive_or_non_int_length(
    length: Any,
) -> None:
    async with init(BasketItem, skip_search_indexes=True):
        await BasketItem(quantity=1).insert()
        with pytest.raises(QueryError) as caught:
            await BasketItem.find().to_list(length)
        assert isinstance(caught.value, BeanieError)
        assert "to_list" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "to_list" in caught.value.beanie_hint
        assert len(await BasketItem.find().to_list(1)) == 1


def test_query_layer_has_no_bare_assert_statements() -> None:
    root = BEANIE_ROOT / "_odm" / "queries"
    ignored = {"update.py", "base.py"}
    found = []
    for path in sorted(root.rglob("*.py")):
        if path.name in ignored:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            f"{path.relative_to(root)}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Assert)
        )
    assert found == []


@pytest.mark.parametrize(
    "builder, param_name",
    [
        (agg.Contains, "pattern"),
        (agg.StartsWith, "prefix"),
        (agg.EndsWith, "suffix"),
    ],
)
@pytest.mark.parametrize("bad", [5, None, b"x", ["a"]], ids=repr)
def test_string_agg_functions_refuse_non_text_pattern(
    builder: Any, param_name: str, bad: Any
) -> None:
    with pytest.raises(QueryError) as caught:
        builder("title", bad)
    assert f"{param_name} must be text" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == f'Pass text for {param_name}, for example {param_name}="abc".'
    )
    assert builder("title", "prefix.body") is not None


async def test_fetch_link_non_text_and_query_with_session_pickle() -> None:
    async with init(RoomRecord, HouseRecord, skip_search_indexes=True) as db:
        house = HouseRecord()
        bad_field: Any = ["room"]
        with pytest.raises(QueryError) as link_err:
            await house.fetch_link(bad_field)
        assert "fetch_link() takes the name of a field as text" in str(
            link_err.value
        )
        assert (
            link_err.value.beanie_hint
            == "Pass the name of a link field as text, for example "
            "fetch_link('room')."
        )

        async with db.client.start_session() as session:
            query = HouseRecord.find(session=session)
            with pytest.raises(QueryError) as pickle_err:
                pickle.dumps(query)
        assert (
            str(pickle_err.value)
            == "a query that has a session cannot be pickled: the session "
            "belongs to this process. Make the query again, with the session, "
            "where it runs."
        )
        assert (
            pickle_err.value.beanie_hint
            == "Make the query again, with the session, where it runs."
        )
        revived = pickle.loads(
            pickle.dumps(HouseRecord.find(HouseRecord.title == "alpha"))
        )
        assert revived.document_model is HouseRecord


# ---- frozen containers, QuerySpec, UnknownFieldError, UpdateError -----------


def test_hashing_query_spec_and_mutating_frozen_containers_raise_usage_error() -> (
    None
):
    with pytest.raises(UsageError) as caught:
        hash(QuerySpec())
    assert isinstance(caught.value, TypeError)
    assert "QuerySpec is not hashable" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Use the query itself or its filter as the key, not its spec."
    )

    with pytest.raises(UsageError, match="QuerySpec is not hashable"):
        _ = {QuerySpec(): 1}

    mutations = [
        lambda: FrozenDict().__setitem__("key", 1),
        lambda: FrozenDict().update({"key": 1}),
        lambda: FrozenList().append(1),
        lambda: FrozenList().sort(),
    ]
    for mutate in mutations:
        with pytest.raises(UsageError) as frozen_err:
            mutate()
        assert isinstance(frozen_err.value, TypeError)
        assert "init_beanie" in str(frozen_err.value)
        assert (
            frozen_err.value.beanie_hint
            == "Change the Settings class and call init_beanie again."
        )


async def test_unknown_field_error_constructor_and_misspelled_reference() -> (
    None
):
    with_hint = UnknownFieldError("no such field", "underscore", hint="look")
    assert with_hint.beanie_hint == "look"
    assert with_hint.code == "underscore"
    assert str(with_hint) == "no such field"

    without_hint = UnknownFieldError("no such field")
    assert without_hint.beanie_hint is None
    assert without_hint.code == "unknown_name"

    async with init(OrderRecord, skip_search_indexes=True):
        with pytest.raises(UnknownFieldError) as caught:
            OrderRecord.customer.countri
        assert caught.value.code == "unknown_name"
        assert caught.value.beanie_hint is not None
        assert "spelling" in caught.value.beanie_hint


def test_update_error_names_operator_and_type_without_leaking_value() -> None:
    with pytest.raises(UpdateError) as str_err:
        check_update_expressions([{"$set": SECRET_TOKEN}])
    text = str(str_err.value)
    assert SECRET_TOKEN not in text
    assert "'$set'" in text
    assert "str" in text
    assert str_err.value.beanie_hint is None or (
        SECRET_TOKEN not in str_err.value.beanie_hint
    )

    with pytest.raises(UpdateError) as list_err:
        check_update_expressions([{"$set": [SECRET_TOKEN, 1]}])
    assert SECRET_TOKEN not in str(list_err.value)
    assert "list" in str(list_err.value)


# ---- query errors: fetch_link, negative limit/skip, literal sum/avg/min/max -


async def test_fetch_link_unknown_field_and_unsaved_back_link() -> None:
    async with init(
        LinkTarget, LinkOwner, BackLinkOwner, skip_search_indexes=True
    ):
        target = await LinkTarget(score=5).insert()
        owner = await LinkOwner(link=target).insert()
        with pytest.raises(QueryError) as caught:
            await owner.fetch_link("lnik")
        message = str(caught.value)
        assert "LinkOwner" in message
        assert "lnik" in message
        assert "link" in message
        assert isinstance(caught.value, BeanieError)
        assert (
            caught.value.beanie_hint
            == "Use the name of one of the link fields of the class."
        )

        loaded = await LinkOwner.get(owner.id)
        assert loaded is not None
        await loaded.fetch_all_links()
        assert loaded.link is not None
        assert loaded.link.id == target.id

        unsaved = BackLinkOwner(back_links=[])
        assert unsaved.id is None
        await unsaved.fetch_link("back_links")
        assert unsaved.back_links == []


@pytest.mark.parametrize("method", ["limit", "skip"])
async def test_negative_limit_or_skip_raises_and_leaves_query_unchanged(
    method: str,
) -> None:
    async with init(MetricDocument, skip_search_indexes=True):
        for score in range(4):
            await MetricDocument(score=score).insert()

        query = MetricDocument.find()
        with pytest.raises(QueryError) as caught:
            getattr(query, method)(-5)
        assert method in str(caught.value)
        assert "-5" in str(caught.value)
        assert isinstance(caught.value, ValueError)
        assert caught.value.beanie_hint == (
            "Pass 0 or a positive whole number; sort the other way to take "
            "rows from the end."
        )

        agg_query = MetricDocument.find().aggregate([{"$match": {}}])
        with pytest.raises(QueryError) as agg_caught:
            getattr(agg_query, method)(-1)
        assert agg_caught.value.beanie_hint == (
            "Pass 0 or a positive whole number; sort the other way to take "
            "rows from the end."
        )

        sorted_query = MetricDocument.find().sort("score")
        sorted_query = getattr(sorted_query, method)(0)
        sorted_query = getattr(sorted_query, method)(None)
        sorted_query = getattr(sorted_query, method)(2)
        expected = [0, 1] if method == "limit" else [2, 3]
        assert [doc.score for doc in await sorted_query.to_list()] == expected

        kept = MetricDocument.find().limit(2)
        with pytest.raises(QueryError):
            kept = kept.limit(-1)
        assert kept.spec.cut.limit == 2


@pytest.mark.parametrize("method", ["sum", "avg", "max", "min"])
async def test_numeric_literal_in_aggregation_helpers_raises_with_hint(
    method: str,
) -> None:
    async with init(MetricDocument, skip_search_indexes=True):
        for score in range(3):
            await MetricDocument(score=score).insert()
        for bad in (1, 2.5, True):
            with pytest.raises(QueryError) as caught:
                await getattr(MetricDocument.find(), method)(bad)
            message = str(caught.value)
            assert method in message
            assert "count()" in message
            assert "literal" in message
            assert caught.value.beanie_hint == (
                "Pass a field or an expression, for example "
                "sum(Order.price); use count() to count rows."
            )
        with pytest.raises(QueryError) as cls_caught:
            await getattr(MetricDocument, method)(1)
        assert cls_caught.value.beanie_hint == (
            "Pass a field or an expression, for example "
            "sum(Order.price); use count() to count rows."
        )

        assert await MetricDocument.sum(MetricDocument.score) == 3
        assert await MetricDocument.find().max("score") == 2
        assert await MetricDocument.find().min(MetricDocument.score) == 0
        assert await MetricDocument.avg("score") == 1


@pytest.mark.parametrize(
    "limit, expected_hint",
    [
        (True, "Pass a whole number such as 10, or None to leave it unset."),
        (False, "Pass a whole number such as 10, or None to leave it unset."),
        (1.5, "Pass a whole number such as 10, or None to leave it unset."),
        ("2", "Pass a whole number such as 10, or None to leave it unset."),
        (-1, "Pass 0, None, or a positive integer for limit."),
    ],
)
async def test_inspect_collection_refuses_invalid_limit(
    limit: Any, expected_hint: str
) -> None:
    async with init(MetricDocument, skip_search_indexes=True):
        await MetricDocument(score=1).insert()
        with pytest.raises(QueryError, match="limit") as caught:
            await MetricDocument.beanie_model.inspect_collection(limit=limit)
        assert caught.value.beanie_hint == expected_hint
        for valid in (None, 0, 1, 5):
            result = await MetricDocument.beanie_model.inspect_collection(
                limit=valid
            )
            assert result.status.name == "OK"


# ---- field validation errors (Link, BackLink, PydanticObjectId, IndexModel) -


def _refused_inner(call: Any) -> BeanieError:
    with pytest.raises(ValidationError) as caught:
        call()
    inner = caught.value.errors()[0]["ctx"]["error"]
    assert isinstance(inner, BeanieError)
    assert isinstance(inner, ValueError)
    return inner


async def test_link_and_back_link_refusals_raise_model_error() -> None:
    async with init(LinkTarget, OtherTarget, skip_search_indexes=True):
        ident = ObjectId()
        target_coll = LinkTarget.beanie_model.settings.name
        other_coll = OtherTarget.beanie_model.settings.name
        bad_links = [
            None,
            "not an id",
            5,
            PlainNotePart(),
            {"id": None, "collection": target_coll},
            {"id": ident, "collection": ""},
            {"id": ident, "collection": 5},
            {"id": ident, "collection": other_coll},
            DBRef(other_coll, ident),
            Link(DBRef(other_coll, ident), LinkTarget),
            {"id": "bad id", "collection": target_coll},
        ]
        for value in bad_links:
            error = _refused_inner(
                lambda v=value: LinkHolderPart.model_validate({"target": v})
            )
            assert isinstance(error, ModelError)
            assert (
                "Link" in str(error)
                or "collection" in str(error)
                or ("id" in str(error))
            )
            assert error.beanie_hint is not None
            assert len(error.beanie_hint) > 10

        json_err = _refused_inner(
            lambda: LinkHolderPart.model_validate_json('{"target": null}')
        )
        assert isinstance(json_err, ModelError)
        assert "Nothing to link to" in str(json_err)
        assert json_err.beanie_hint is not None
        assert len(json_err.beanie_hint) > 10

        for bad_back in (5, "text", b"x", [1]):
            back_err = _refused_inner(
                lambda v=bad_back: BackLinkHolderPart.model_validate(
                    {"back": v}
                )
            )
            assert isinstance(back_err, ModelError)
            assert "BackLink" in str(back_err) or "dict" in str(back_err)
            assert back_err.beanie_hint is not None
            assert len(back_err.beanie_hint) > 10

        for raw_json in ("5", "[1]", "null"):
            back_json_err = _refused_inner(
                lambda s=raw_json: BackLinkHolderPart.model_validate_json(
                    '{"back": ' + s + "}"
                )
            )
            assert isinstance(back_json_err, ModelError)
            assert "back link needs an object" in str(back_json_err)
            assert back_json_err.beanie_hint is not None
            assert len(back_json_err.beanie_hint) > 10

        for kind in (Link, BackLink):
            adapter = TypeAdapter(kind["UnregisteredTarget"])
            payload = DBRef("other", ObjectId()) if kind is Link else {}
            error = _refused_inner(
                lambda a=adapter, p=payload: a.validate_python(p)
            )
            assert isinstance(error, ModelError)
            assert "UnregisteredTarget" in str(error)
            assert error.beanie_hint is not None
            assert "init_beanie" in error.beanie_hint


def test_object_id_and_index_model_field_refusals_are_beanie_errors() -> None:
    oid_adapter = TypeAdapter(PydanticObjectId)
    bad_oids: list[Any] = [
        "short",
        "g" * 24,
        "a" * 23,
        "a" * 25,
        "",
        "a" * 24 + "\n",
        b"\xff" * 24,
        b"a" * 12,
        bytearray(b"a" * 24),
        5,
        [],
        {},
        None,
    ]
    for bad in bad_oids:
        err = _refused_inner(lambda v=bad: oid_adapter.validate_python(v))
        assert isinstance(err, ObjectIdError)
        assert isinstance(err, UsageError)
        assert (
            "ObjectId" in str(err) or "hex" in str(err) or "UTF-8" in str(err)
        )
        assert err.beanie_hint is not None
        assert "ObjectId" in err.beanie_hint or "24" in err.beanie_hint

    for raw in ('"short"', "5", "null", "[]", '{"$oid": "x"}'):
        err = _refused_inner(lambda s=raw: oid_adapter.validate_json(s))
        assert isinstance(err, ObjectIdError)
        assert "ObjectId" in str(err) or "hex" in str(err)
        assert err.beanie_hint is not None
        assert "ObjectId" in err.beanie_hint or "24" in err.beanie_hint

    index_adapter = TypeAdapter(IndexModelField)
    for bad in (None, 5, 1.5):
        idx_err = _refused_inner(
            lambda v=bad: index_adapter.validate_python(v)
        )
        assert isinstance(idx_err, UsageError)
        assert "IndexModel" in str(idx_err) or "index" in str(idx_err).lower()
        assert idx_err.beanie_hint is not None
        assert "IndexModel" in idx_err.beanie_hint

    made = index_adapter.validate_python(IndexModel("score"))
    made_err = _refused_inner(lambda: index_adapter.validate_python(made))
    assert isinstance(made_err, UsageError)
    assert "IndexModel" in str(made_err) or "index" in str(made_err).lower()
    assert made_err.beanie_hint is not None
    assert "IndexModel" in made_err.beanie_hint


@pytest.mark.parametrize(
    "relative_path",
    [
        "_odm/fields/link.py",
        "_odm/fields/indexed.py",
        "_odm/fields/object_id.py",
        "_odm/utils/typing.py",
    ],
)
def test_field_modules_raise_no_plain_builtin_errors_by_name(
    relative_path: str,
) -> None:
    plain = {"ValueError", "TypeError", "RuntimeError"}
    tree = ast.parse((BEANIE_ROOT / relative_path).read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or node.exc is None:
            continue
        target = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        if isinstance(target, ast.Name) and target.id in plain:
            found.append(node.lineno)
    assert found == []


# ---- write errors: delete without id, get bad id, revision rollback ---------


async def test_delete_without_id_raises_before_hooks_and_queues_nothing() -> (
    None
):
    events: list[str] = []

    class Article(Document):
        title: str = "draft"

        @before_event(Delete)
        def record_delete(self) -> None:
            events.append("before_delete")

    class SoftArticle(Document):
        title: str = "draft"

        @before_event(Delete)
        def record_delete(self) -> None:
            events.append("before_delete")

        class Settings:
            use_soft_delete = True

    async with init(Article, SoftArticle):
        with pytest.raises(DocumentNotSavedError) as caught:
            await Article().delete()
        assert events == []
        assert isinstance(caught.value, BeanieError)
        assert "Article" in str(caught.value)
        assert "delete()" in str(caught.value)
        assert (
            caught.value.beanie_hint
            == "Call insert() or save() first before calling delete()."
        )

        with pytest.raises(DocumentNotSavedError) as links_caught:
            await Article().delete(link_rule=DeleteRules.DELETE_LINKS)
        assert events == []
        assert (
            links_caught.value.beanie_hint
            == "Call insert() or save() first before calling delete()."
        )

        async with BulkWriter() as writer:
            with pytest.raises(DocumentNotSavedError) as bulk_caught:
                await Article().delete(bulk_writer=writer)
        assert events == []
        assert (
            bulk_caught.value.beanie_hint
            == "Call insert() or save() first before calling delete()."
        )

        with pytest.raises(DocumentNotSavedError) as soft_caught:
            await SoftArticle().delete()
        assert events == []
        assert (
            soft_caught.value.beanie_hint
            == "Call insert() or save() first before calling delete()."
        )

        saved = await Article().insert()
        await saved.delete()
        assert events == ["before_delete"]
        assert await Article.get(saved.id) is None


async def test_get_with_bad_id_raises_query_error_with_validation_cause() -> (
    None
):
    class Memo(Document):
        title: str = "draft"

    class NumberedMemo(Document):
        id: int
        title: str = "draft"

    async with init(Memo, NumberedMemo):
        with pytest.raises(QueryError) as caught:
            await Memo.get("not an id")
        error = caught.value
        assert isinstance(error, ValueError)
        assert isinstance(error, BeanieError)
        assert isinstance(error.__cause__, ValidationError)
        assert "Memo" in str(error)
        assert "does not fit the id" in str(error)
        assert error.beanie_hint == (
            "Pass a valid BeanieObjectId value to Memo.get()."
        )

        with pytest.raises(QueryError) as num_caught:
            await NumberedMemo.get("abc")
        assert num_caught.value.beanie_hint == (
            "Pass a valid int value to NumberedMemo.get()."
        )

        memo = await Memo().insert()
        loaded = await Memo.get(str(memo.id))
        assert loaded is not None
        assert loaded.id == memo.id

        numbered = await NumberedMemo(id=7).insert()
        loaded_num = await NumberedMemo.get("7")
        assert loaded_num is not None
        assert loaded_num.id == numbered.id


async def test_insert_assigns_id_before_hooks_and_preserves_given_id() -> None:
    seen_ids: list[object] = []

    class HookedNote(Document):
        title: str = "draft"

        @before_event(Insert, Save)
        def capture_id(self) -> None:
            seen_ids.append(self.id)

    async with init(HookedNote):
        note = HookedNote()
        assert note.id is None
        await note.insert()
        assert isinstance(seen_ids[0], ObjectId)
        assert seen_ids[0] == note.id

        seen_ids.clear()
        given = BeanieObjectId()
        explicit = await HookedNote(id=given).insert()
        assert seen_ids == [given]
        assert explicit.id == given

        seen_ids.clear()
        queued = HookedNote()
        async with BulkWriter() as writer:
            await HookedNote.insert_one(queued, bulk_writer=writer)
        assert isinstance(seen_ids[0], ObjectId)
        assert seen_ids[0] == queued.id

        seen_ids.clear()
        batch = [HookedNote(), HookedNote()]
        await HookedNote.insert_many(batch)
        assert [item.id for item in batch] == seen_ids


async def test_failed_writes_restore_revision_id_and_wrap_duplicate_keys() -> (
    None
):
    class RevisedEntry(Document):
        title: str = "draft"
        code: Annotated[str, Indexed(unique=True)] = "default"

        class Settings:
            use_revision = True

    async with init(RevisedEntry):
        first = await RevisedEntry(code="same").insert()
        assert isinstance(first.beanie_state.revision_id, UUID)

        second = RevisedEntry(code="same")
        before = second.beanie_state.revision_id
        with pytest.raises(DuplicateKeyError):
            await second.insert()
        assert isinstance(second.id, ObjectId)
        assert await RevisedEntry.get(second.id) is None
        assert second.beanie_state.revision_id == before

        old_rev = uuid4()
        preset = RevisedEntry(code="same", beanie_revision_id=old_rev)
        with pytest.raises(DuplicateKeyError):
            await preset.insert()
        assert preset.beanie_state.revision_id == old_rev

        batch_old = uuid4()
        batch = [
            RevisedEntry(code="fresh", beanie_revision_id=batch_old),
            RevisedEntry(code="same"),
        ]
        with pytest.raises(BulkWriteError):
            await RevisedEntry.insert_many(batch)
        assert batch[0].beanie_state.revision_id not in (batch_old, None)
        assert batch[1].beanie_state.revision_id is None

        ok_batch = [RevisedEntry(code="ok-1"), RevisedEntry(code="ok-2")]
        await RevisedEntry.insert_many(ok_batch)
        assert all(
            isinstance(item.beanie_state.revision_id, UUID)
            for item in ok_batch
        )

        other = await RevisedEntry(code="unique-b").insert()
        other_old = other.beanie_state.revision_id
        other.code = "same"
        with pytest.raises(DuplicateKeyError):
            await other.replace()
        assert other.beanie_state.revision_id == other_old

        other.beanie_revision_id = uuid4()
        wrong_rev = other.beanie_state.revision_id
        with pytest.raises(RevisionConflictError):
            await other.replace()
        assert other.beanie_state.revision_id == wrong_rev

        target = await RevisedEntry(code="unique-c").insert()
        with pytest.raises(DuplicateKeyError) as ignore_err:
            await target.update(Set({"code": "same"}), ignore_revision=True)
        assert isinstance(ignore_err.value, ExternalError)
        assert isinstance(ignore_err.value, BeanieError)
        assert isinstance(ignore_err.value.__cause__, DuplicateKeyError)
        assert not isinstance(ignore_err.value, RevisionConflictError)
        assert ignore_err.value.code == 11000

        with pytest.raises(ExternalError) as checked_err:
            await target.update(Set({"code": "same"}))
        assert isinstance(checked_err.value, DuplicateKeyError)
        assert not isinstance(checked_err.value, RevisionConflictError)


# ---- init rollback logging (_put_back_quietly) ------------------------------


def test_put_back_quietly_logs_exception_type_without_secret_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def failing_rollback() -> None:
        raise RuntimeError("secret text of the driver")

    with caplog.at_level(logging.DEBUG, logger="beanie.init"):
        _put_back_quietly(failing_rollback)
    assert "RuntimeError" in caplog.text
    assert "secret text" not in caplog.text


def test_put_back_quietly_runs_working_callback_and_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    completed: list[int] = []
    with caplog.at_level(logging.DEBUG, logger="beanie.init"):
        _put_back_quietly(lambda: completed.append(1))
    assert completed == [1]
    assert caplog.text == ""
