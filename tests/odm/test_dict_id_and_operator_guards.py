"""Regression tests for dict `_id` filter guards, operator guards, and agg.When literals.

Covers:
- Dict `_id` operator-key refusal (pure and mixed keys) across single-document
  writes, state-tracked `save_changes()`, deletes, reads, and sync bridge.
- Operator-value guard enforcement for plain dicts and Pydantic models
  (`RootModel`, `extra="allow"`, and `$`-aliased fields) across all comparison
  operators and `All`.
- Leading-`$` field-name refusal (direct and dotted paths) across find operators.
- `ElemMatch` keyword operator-value refusal and non-leaking both-forms error text.
- `agg.When` treating `$`-prefixed strings as literals across all condition
  operators while preserving field-to-field comparisons, and refusing operator
  dicts (top-level, nested, in lists, and Pydantic models).
- Leading-`$` field-name refusal in frame steps, agg functions, query
  aggregations, and `time_bucket` (field, `by`, and `timezone`).
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel

from beanie import Document, agg
from beanie.exceptions import (
    BeanieError,
    DocumentNotFoundError,
    OperatorValueError,
    QueryError,
)
from beanie.operators import (
    GT,
    GTE,
    LT,
    LTE,
    NE,
    All,
    ElemMatch,
    Eq,
    Exists,
    In,
    Mod,
    NotIn,
    RegEx,
    Size,
    Type,
)
from beanie.sync import run, stop
from tests.support.database import init

pytestmark = pytest.mark.feature


class StockEntry(Document):
    id: dict[str, Any]
    owner: str
    quantity: int


class RegionStockEntry(Document):
    id: dict[str, str]
    owner: str
    quantity: int


class PlainDictStockEntry(Document):
    id: dict
    owner: str
    quantity: int


class OptionalDictStockEntry(Document):
    id: dict[str, Any] | None = None
    owner: str
    quantity: int


class StatefulStockEntry(Document):
    id: dict[str, Any]
    owner: str
    quantity: int

    class Settings:
        use_state_management = True


class CredentialRecord(Document):
    username: str
    secret: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[Any] = Field(default_factory=list)


class FreeJsonPayload(RootModel[dict[str, Any]]):
    pass


class ScalarRootPayload(RootModel[str]):
    pass


class OpenRequestPayload(BaseModel):
    model_config = ConfigDict(extra="allow")


class AliasedOperatorPayload(BaseModel):
    op_value: str = Field(alias="$ne")


class CatalogEntry(Document):
    title: str
    internal_note: str


class ShoppingCart(Document):
    customer: str
    lines: list[dict[str, Any]]


class CouponLedger(Document):
    owner: str
    coupon: str
    secret_code: str
    amount: int
    zone: str
    created_at: datetime


def _assert_error(error: BeanieError, *expected_fragments: str) -> None:
    assert error.beanie_hint, f"missing beanie_hint on {error!r}"
    message = str(error)
    assert message, f"empty error message on {error!r}"
    for fragment in expected_fragments:
        assert fragment in message, (
            f"expected {fragment!r} in error message {message!r}"
        )


# ------------------------------------------------------------------ dict _id


async def test_normal_dict_id_full_lifecycle_works_and_isolates_siblings() -> (
    None
):
    async with init(StockEntry, PlainDictStockEntry):
        first_id = {"tenant": "acme", "seq": 1}
        second_id = {"tenant": "acme", "seq": 2}
        first = await StockEntry(
            id=first_id, owner="alice", quantity=10
        ).insert()
        await StockEntry(id=second_id, owner="bob", quantity=50).insert()

        loaded = await StockEntry.find_one({"_id": first_id})
        assert loaded is not None
        assert loaded.id == first_id
        assert loaded.owner == "alice"

        first.quantity = 15
        await first.save()

        first.owner = "alice-replaced"
        await first.replace()

        await first.set({StockEntry.quantity: 20})
        await first.inc({StockEntry.quantity: 5})
        await first.update({"$set": {"owner": "alice-updated"}})

        stale = StockEntry(id=first_id, owner="stale", quantity=0)
        await stale.refresh()
        assert stale.owner == "alice-updated"
        assert stale.quantity == 25

        await first.delete()
        assert await StockEntry.find_one({"_id": first_id}) is None

        with pytest.raises(DocumentNotFoundError) as exc_missing:
            await first.refresh()
        _assert_error(exc_missing.value)

        sibling = await StockEntry.find_one({"_id": second_id})
        assert sibling is not None
        assert sibling.owner == "bob"
        assert sibling.quantity == 50

        plain_id = {"tenant": "acme", "seq": 1}
        await PlainDictStockEntry(
            id=plain_id, owner="alice", quantity=10
        ).insert()
        plain_loaded = await PlainDictStockEntry.get(plain_id)
        assert plain_loaded is not None
        assert plain_loaded.owner == "alice"


async def test_update_on_unsaved_optional_dict_id_document_raises_not_found() -> (
    None
):
    async with init(OptionalDictStockEntry):
        unsaved = OptionalDictStockEntry(owner="draft", quantity=1)
        assert unsaved.id is None
        with pytest.raises(DocumentNotFoundError) as exc_missing:
            await unsaved.update({"$set": {"owner": "updated"}})
        _assert_error(exc_missing.value)


@pytest.mark.parametrize(
    "operator_id",
    [
        {"$ne": {"tenant": "nobody"}},
        {"$gt": {}},
        {"$exists": True},
        {"$nin": []},
        {"tenant": "acme", "$ne": "x"},
    ],
)
async def test_operator_dict_id_is_refused_by_every_single_document_operation(
    operator_id: dict[str, Any],
) -> None:
    async with init(StockEntry, PlainDictStockEntry):
        victim_id = {"tenant": "acme", "seq": 1}
        await StockEntry(id=victim_id, owner="victim", quantity=100).insert()
        await PlainDictStockEntry(
            id=victim_id, owner="victim", quantity=100
        ).insert()

        attacker = StockEntry.model_validate(
            {"_id": operator_id, "owner": "attacker", "quantity": 666}
        )

        with pytest.raises(OperatorValueError) as exc_save:
            await attacker.save()
        _assert_error(exc_save.value, "$")

        with pytest.raises(OperatorValueError) as exc_replace:
            await attacker.replace()
        _assert_error(exc_replace.value, "$")

        with pytest.raises(OperatorValueError) as exc_set:
            await attacker.set({StockEntry.owner: "attacker"})
        _assert_error(exc_set.value, "$")

        with pytest.raises(OperatorValueError) as exc_inc:
            await attacker.inc({StockEntry.quantity: 500})
        _assert_error(exc_inc.value, "$")

        with pytest.raises(OperatorValueError) as exc_update:
            await attacker.update({"$set": {"owner": "attacker"}})
        _assert_error(exc_update.value, "$")

        with pytest.raises(OperatorValueError) as exc_upsert:
            await attacker.update({"$set": {"owner": "attacker"}}, upsert=True)
        _assert_error(exc_upsert.value, "$")

        with pytest.raises(OperatorValueError) as exc_delete:
            await attacker.delete()
        _assert_error(exc_delete.value, "$")

        with pytest.raises(OperatorValueError) as exc_refresh:
            await attacker.refresh()
        _assert_error(exc_refresh.value, "$")
        assert attacker.owner == "attacker"
        assert attacker.quantity == 666

        with pytest.raises(OperatorValueError) as exc_get:
            await PlainDictStockEntry.get(operator_id)
        _assert_error(exc_get.value, "$")

        rows = await StockEntry.find_all().to_list()
        assert len(rows) == 1
        assert rows[0].id == victim_id
        assert rows[0].owner == "victim"
        assert rows[0].quantity == 100


async def test_operator_dict_id_is_refused_by_save_changes() -> None:
    async with init(StatefulStockEntry):
        victim_id = {"tenant": "acme", "seq": 1}
        await StatefulStockEntry(
            id=victim_id, owner="victim", quantity=100
        ).insert()

        tracked = await StatefulStockEntry(
            id={"tenant": "attacker", "seq": 9}, owner="attacker", quantity=1
        ).insert()
        tracked.id = {"$ne": {"tenant": "attacker"}}
        tracked.owner = "hijacked"

        with pytest.raises(OperatorValueError) as exc_save_changes:
            await tracked.save_changes()
        _assert_error(exc_save_changes.value, "$")

        victim = await StatefulStockEntry.find_one({"_id": victim_id})
        assert victim is not None
        assert victim.owner == "victim"
        assert victim.quantity == 100


async def test_operator_dict_id_is_refused_for_typed_str_dict_id() -> None:
    async with init(RegionStockEntry):
        victim_id = {"region": "eu"}
        await RegionStockEntry(
            id=victim_id, owner="victim", quantity=40
        ).insert()

        attacker = RegionStockEntry.model_validate(
            {"_id": {"$ne": "zzz"}, "owner": "attacker", "quantity": 999}
        )

        with pytest.raises(OperatorValueError) as exc_save:
            await attacker.save()
        _assert_error(exc_save.value, "$")

        with pytest.raises(OperatorValueError) as exc_delete:
            await attacker.delete()
        _assert_error(exc_delete.value, "$")

        rows = await RegionStockEntry.find_all().to_list()
        assert len(rows) == 1
        assert rows[0].owner == "victim"
        assert rows[0].quantity == 40


def test_operator_dict_id_is_refused_through_sync_bridge() -> None:
    async def _run_sync_checks() -> None:
        async with init(StockEntry, PlainDictStockEntry):
            victim_id = {"tenant": "acme", "seq": 1}
            await StockEntry(
                id=victim_id, owner="victim", quantity=100
            ).insert()
            await PlainDictStockEntry(
                id=victim_id, owner="victim", quantity=100
            ).insert()
            attacker = StockEntry.model_validate(
                {
                    "_id": {"$ne": {"tenant": "nobody"}},
                    "owner": "attacker",
                    "quantity": 666,
                }
            )
            with pytest.raises(OperatorValueError) as exc_save:
                await attacker.save()
            _assert_error(exc_save.value, "$")
            with pytest.raises(OperatorValueError) as exc_delete:
                await attacker.delete()
            _assert_error(exc_delete.value, "$")
            with pytest.raises(OperatorValueError) as exc_get:
                await PlainDictStockEntry.get({"$ne": {"tenant": "nobody"}})
            _assert_error(exc_get.value, "$")
            victim = await StockEntry.find_one({"_id": victim_id})
            assert victim is not None
            assert victim.owner == "victim"

    try:
        run(_run_sync_checks())
    finally:
        stop()


# ---------------------------------------------- Pydantic model operator guard


@pytest.mark.parametrize(
    "payload",
    [
        {"$ne": "wrong"},
        FreeJsonPayload({"$ne": "wrong"}),
        OpenRequestPayload.model_validate({"$ne": "wrong"}),
        AliasedOperatorPayload.model_validate({"$ne": "wrong"}),
    ],
)
async def test_operator_value_is_refused_for_dicts_and_pydantic_models(
    payload: Any,
) -> None:
    async with init(CredentialRecord):
        await CredentialRecord(
            username="admin", secret="s3cret", tags=["staff"]
        ).insert()

        for query_builder in (
            lambda: CredentialRecord.find_one(
                CredentialRecord.username == "admin",
                CredentialRecord.secret == payload,
            ),
            lambda: CredentialRecord.find_one(
                Eq(CredentialRecord.secret, payload)
            ),
            lambda: CredentialRecord.find_one(
                NE(CredentialRecord.secret, payload)
            ),
            lambda: CredentialRecord.find_one(
                GT(CredentialRecord.secret, payload)
            ),
            lambda: CredentialRecord.find_one(
                GTE(CredentialRecord.secret, payload)
            ),
            lambda: CredentialRecord.find_one(
                LT(CredentialRecord.secret, payload)
            ),
            lambda: CredentialRecord.find_one(
                LTE(CredentialRecord.secret, payload)
            ),
            lambda: CredentialRecord.find_one(
                All(CredentialRecord.tags, [payload])
            ),
        ):
            with pytest.raises(OperatorValueError) as exc_info:
                await query_builder()
            _assert_error(exc_info.value, "$")


async def test_pydantic_model_plain_value_without_dollar_keys_is_allowed() -> (
    None
):
    async with init(CredentialRecord):
        await CredentialRecord(
            username="admin", secret="s3cret", metadata={"region": "eu"}
        ).insert()

        by_root = await CredentialRecord.find_one(
            CredentialRecord.metadata == FreeJsonPayload({"region": "eu"})
        )
        assert by_root is not None
        assert by_root.username == "admin"

        by_open = await CredentialRecord.find_one(
            CredentialRecord.metadata
            == OpenRequestPayload.model_validate({"region": "eu"})
        )
        assert by_open is not None
        assert by_open.username == "admin"

        by_scalar_root = await CredentialRecord.find_one(
            CredentialRecord.secret == ScalarRootPayload("s3cret")
        )
        assert by_scalar_root is not None
        assert by_scalar_root.username == "admin"


# --------------------------------------- leading-$ field names in operators


async def test_find_operators_refuse_dollar_prefixed_field_names() -> None:
    async with init(CatalogEntry):
        await CatalogEntry(title="alpha", internal_note="top").insert()
        await CatalogEntry(title="beta", internal_note="low").insert()

        for builder in (
            lambda: Eq("$where", "this.internal_note == 'top'"),
            lambda: Eq("$expr", True),
            lambda: Eq("$where.nested", "probe"),
            lambda: NE("$comment", "probe"),
            lambda: GT("$expr.nested", 1),
            lambda: GTE("$where", 1),
            lambda: LT("$where", 1),
            lambda: LTE("$where", 1),
            lambda: In("$or", [{"title": "alpha"}]),
            lambda: NotIn("$nor", [{"title": "alpha"}]),
            lambda: All("$and", [{"title": "alpha"}]),
            lambda: Size("$where", 1),
            lambda: Exists("$where", True),
            lambda: Type("$where", "string"),
            lambda: Mod("$where", 2, 0),
            lambda: RegEx("$where", ".*"),
            lambda: ElemMatch("$where", sku="apple"),
        ):
            with pytest.raises(QueryError) as exc_info:
                builder()
            _assert_error(exc_info.value, "$")

        found = await CatalogEntry.find(Eq("title", "alpha")).to_list()
        assert [row.title for row in found] == ["alpha"]


# ---------------------------------------------- ElemMatch keyword safeguards


async def test_elemmatch_keyword_conditions_refuse_operator_values() -> None:
    async with init(ShoppingCart):
        await ShoppingCart(
            customer="alice", lines=[{"sku": "apple", "qty": 2}]
        ).insert()

        with pytest.raises(OperatorValueError) as exc_ne:
            ElemMatch(ShoppingCart.lines, sku={"$ne": "no-such-sku"})
        _assert_error(exc_ne.value, "$")

        with pytest.raises(OperatorValueError) as exc_regex:
            ElemMatch(ShoppingCart.lines, sku={"$regex": "^a"})
        _assert_error(exc_regex.value, "$")

        for payload in (
            FreeJsonPayload({"$ne": "no-such-sku"}),
            OpenRequestPayload.model_validate({"$ne": "no-such-sku"}),
            AliasedOperatorPayload.model_validate({"$ne": "no-such-sku"}),
        ):
            with pytest.raises(OperatorValueError) as exc_model:
                await ShoppingCart.find(
                    ElemMatch(ShoppingCart.lines, sku=payload)
                ).to_list()
            _assert_error(exc_model.value, "$")

        assert (
            await ShoppingCart.find(
                ElemMatch(ShoppingCart.lines, sku="apple")
            ).count()
            == 1
        )
        assert (
            await ShoppingCart.find(
                ElemMatch(
                    ShoppingCart.lines, {"sku": {"$ne": "no-such-sku"}}
                )
            ).count()
            == 1
        )


async def test_elemmatch_both_forms_refusal_does_not_leak_keyword_values() -> (
    None
):
    async with init(ShoppingCart):
        with pytest.raises(QueryError) as exc_short:
            ElemMatch(ShoppingCart.lines, {"sku": "apple"}, token="toksecret")
        short_message = str(exc_short.value)
        _assert_error(exc_short.value, "token")
        assert "toksecret" not in short_message
        assert "secret" not in short_message.lower()

        with pytest.raises(QueryError) as exc_long:
            ElemMatch(
                ShoppingCart.lines,
                {"sku": "apple"},
                token="secret-" + ("x" * 200),
            )
        long_message = str(exc_long.value)
        _assert_error(exc_long.value, "token")
        assert "secret" not in long_message.lower()
        assert "xxxx" not in long_message


# --------------------------------------------------------- agg.When literals


async def test_agg_when_dollar_string_is_literal_not_field_or_variable() -> (
    None
):
    async with init(CouponLedger):
        stamp = datetime(2026, 1, 1, tzinfo=UTC)
        # ASCII order: "" (0) < "$coupon"/"$secret_code" (36) < "aaa" (97) < "hidden" (104) < "zzz" (122)
        await CouponLedger(
            owner="alice",
            coupon="aaa",
            secret_code="zzz",
            amount=10,
            zone="UTC",
            created_at=stamp,
        ).insert()
        await CouponLedger(
            owner="bob",
            coupon="hidden-match",
            secret_code="hidden-match",
            amount=20,
            zone="UTC",
            created_at=stamp,
        ).insert()
        await CouponLedger(
            owner="carol",
            coupon="",
            secret_code="aaa",
            amount=30,
            zone="UTC",
            created_at=stamp,
        ).insert()
        await CouponLedger(
            owner="dave",
            coupon="$coupon",
            secret_code="bbb",
            amount=40,
            zone="UTC",
            created_at=stamp,
        ).insert()

        async def _eval_hits(condition: Any) -> list[int]:
            rows = (
                await CouponLedger.find()
                .frame()
                .sort("owner")
                .with_columns(hit=agg.When(condition, 1, 0))
                .to_list()
            )
            return [row["hit"] for row in rows]

        # Positive control: FieldRef-to-FieldRef still compares fields
        assert await _eval_hits(
            CouponLedger.coupon == CouponLedger.secret_code
        ) == [0, 1, 0, 0]

        # Equality and inequality with $-prefixed strings
        assert await _eval_hits(CouponLedger.coupon == "$coupon") == [
            0,
            0,
            0,
            1,
        ]
        assert await _eval_hits(CouponLedger.coupon == "$secret_code") == [
            0,
            0,
            0,
            0,
        ]
        assert await _eval_hits(CouponLedger.coupon == "$$ROOT") == [
            0,
            0,
            0,
            0,
        ]
        assert await _eval_hits({"coupon": "$coupon"}) == [0, 0, 0, 1]
        assert await _eval_hits({"coupon": "$secret_code"}) == [0, 0, 0, 0]
        assert await _eval_hits(NE(CouponLedger.coupon, "$coupon")) == [
            1,
            1,
            1,
            0,
        ]

        # Range comparisons: literal "$secret_code" (ASCII 36) vs field secret_code
        assert await _eval_hits(GT(CouponLedger.coupon, "$secret_code")) == [
            1,
            1,
            0,
            0,
        ]
        assert await _eval_hits(GTE(CouponLedger.coupon, "$secret_code")) == [
            1,
            1,
            0,
            0,
        ]
        assert await _eval_hits(LT(CouponLedger.coupon, "$secret_code")) == [
            0,
            0,
            1,
            1,
        ]
        assert await _eval_hits(LTE(CouponLedger.coupon, "$secret_code")) == [
            0,
            0,
            1,
            1,
        ]

        # Membership, regex, $not, $or, $and
        assert await _eval_hits(In(CouponLedger.coupon, ["$secret_code"])) == [
            0,
            0,
            0,
            0,
        ]
        assert await _eval_hits(NotIn(CouponLedger.coupon, ["$coupon"])) == [
            1,
            1,
            1,
            0,
        ]
        assert await _eval_hits(RegEx(CouponLedger.coupon, "$coupon")) == [
            0,
            0,
            0,
            0,
        ]
        assert await _eval_hits(RegEx(CouponLedger.coupon, "^AAA", "i")) == [
            1,
            0,
            0,
            0,
        ]
        assert await _eval_hits({"coupon": {"$not": {"$eq": "$coupon"}}}) == [
            1,
            1,
            1,
            0,
        ]
        assert await _eval_hits(
            {"$or": [{"coupon": "$coupon"}, {"coupon": "$secret_code"}]}
        ) == [0, 0, 0, 1]
        assert await _eval_hits(
            {"$and": [{"coupon": "$secret_code"}, {"owner": "bob"}]}
        ) == [0, 0, 0, 0]


async def test_agg_when_dict_value_is_refused_not_evaluated_as_operator() -> (
    None
):
    async with init(CouponLedger):
        for condition_builder in (
            lambda: {"coupon": {"$eq": {"$toLower": "SAVE10"}}},
            lambda: CouponLedger.coupon == {"$toLower": "SAVE10"},
            lambda: {"coupon": {"$eq": {"nested": {"$toLower": "SAVE10"}}}},
            lambda: {"coupon": {"$in": [{"$toLower": "SAVE10"}]}},
            lambda: NE(CouponLedger.coupon, {"$toLower": "SAVE10"}),
            lambda: GT(CouponLedger.coupon, {"$toLower": "SAVE10"}),
            lambda: {"coupon": FreeJsonPayload({"$toLower": "SAVE10"})},
            lambda: (
                CouponLedger.coupon == FreeJsonPayload({"$toLower": "SAVE10"})
            ),
            lambda: (
                CouponLedger.coupon
                == OpenRequestPayload.model_validate({"$toLower": "SAVE10"})
            ),
            lambda: (
                CouponLedger.coupon
                == AliasedOperatorPayload.model_validate({"$ne": "SAVE10"})
            ),
        ):
            with pytest.raises(OperatorValueError) as exc_info:
                agg.When(condition_builder(), 1, 0)
            _assert_error(exc_info.value, "$")


# ------------------------------- leading-$ field names in frame/agg/queries


async def test_dollar_field_names_refused_in_frame_agg_functions_and_query_aggregations() -> (
    None
):
    async with init(CouponLedger):
        stamp = datetime(2026, 1, 1, tzinfo=UTC)
        await CouponLedger(
            owner="alice",
            coupon="save10",
            secret_code="top-secret",
            amount=42,
            zone="UTC",
            created_at=stamp,
        ).insert()

        for sync_builder in (
            lambda: agg.Upper("$coupon"),
            lambda: agg.Upper("$"),
            lambda: agg.Upper("$$"),
            lambda: agg.Coalesce("$$ROOT", "fallback"),
            lambda: agg.Greatest("$$ROOT", "$$ROOT"),
            lambda: agg.Col("$coupon"),
            lambda: agg.Col("$$ROOT"),
            lambda: (
                CouponLedger.find()
                .frame()
                .group_by(group_key="$$ROOT")
                .agg(total=agg.Count())
            ),
            lambda: CouponLedger.find().frame().top(group_key="$$ROOT"),
            lambda: CouponLedger.find().frame().describe("$$ROOT"),
            lambda: (
                CouponLedger.find()
                .frame()
                .unpivot(on=["$$ROOT"], index=["owner"])
            ),
            lambda: (
                CouponLedger.find()
                .frame()
                .unpivot(on=["amount"], index=["$$ROOT"])
            ),
            lambda: (
                CouponLedger.find()
                .frame()
                .time_bucket("$created_at", "hour")
            ),
            lambda: (
                CouponLedger.find()
                .frame()
                .time_bucket("created_at", "hour", by="$owner")
            ),
            lambda: (
                CouponLedger.find()
                .frame()
                .time_bucket("created_at", "hour", timezone="$zone")
            ),
        ):
            with pytest.raises(QueryError) as exc_info:
                sync_builder()
            _assert_error(exc_info.value, "$")

        for method_name in ("max", "min", "sum", "avg"):
            method = getattr(CouponLedger.find(), method_name)
            with pytest.raises(QueryError) as exc_agg:
                await method("$ROOT")
            _assert_error(exc_agg.value, "$")

        with pytest.raises(QueryError) as exc_double_dollar:
            await CouponLedger.find().max("$$ROOT")
        _assert_error(exc_double_dollar.value, "$")

        # Positive controls: normal field names still work
        upper_rows = (
            await CouponLedger.find()
            .frame()
            .with_columns(upper_coupon=agg.Upper("coupon"))
            .to_list()
        )
        assert upper_rows[0]["upper_coupon"] == "SAVE10"

        grouped = (
            await CouponLedger.find()
            .frame()
            .group_by(group_key="owner")
            .agg(total=agg.Count())
            .to_list()
        )
        assert grouped == [{"group_key": "alice", "total": 1}]

        assert await CouponLedger.find().max("amount") == 42

        buckets = (
            await CouponLedger.find()
            .frame()
            .time_bucket("created_at", "hour", timezone="UTC")
            .agg()
            .to_list()
        )
        assert len(buckets) == 1
