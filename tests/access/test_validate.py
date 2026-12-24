"""Adversarial tests for filter and aggregation pipeline validation.

Every query reaching the data service passes through `validate_filter` or
`validate_pipeline`:
- server-side JavaScript is never allowed, at any depth, in any mode,
- only known aggregation stages are allowed; `$out` and `$merge` need FULL mode
  and may only be the last top-level stage,
- joins and write targets cannot reach denied collections or another database,
- size, depth, and stage limits hold.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from bson import Code, Regex

from beanie._modes import Mode
from beanie._rights_patterns import Name
from beanie.exceptions import PolicyError
from beanie.platform.access._policy import Policy
from beanie.platform.access._validate import (
    validate_filter,
    validate_pipeline,
)

pytestmark = pytest.mark.unit

READ = Policy(mode=Mode.READ_ONLY)
FULL = Policy(mode=Mode.FULL)


def _rejected(call: Any, *args: Any, match: str, **kwargs: Any) -> None:
    with pytest.raises(PolicyError, match=match):
        call(*args, **kwargs)


# ------------------------------------------------------------------ filters


@pytest.mark.parametrize(
    "query",
    [
        {},
        {"count": 1},
        {"count": {"$gt": 1, "$lt": 5}},
        {"$or": [{"count": 1}, {"code": {"$in": [1, 2]}}]},
        {"meta.nested.flag": {"$exists": True}},
        {"tags": {"$elemMatch": {"key": "x", "val": {"$gte": 2}}}},
        {"$expr": {"$gt": ["$count", {"$add": ["$limit", 1]}]}},
        {"name": {"$regex": "^a", "$options": "i"}},
        {"label": "$where"},
    ],
)
def test_ordinary_filters_pass(query: dict[str, Any]) -> None:
    assert validate_filter(query, READ) == ()


@pytest.mark.parametrize("operator", ["$where", "$function", "$accumulator"])
def test_javascript_operators_are_rejected(operator: str) -> None:
    _rejected(
        validate_filter, {operator: "x"}, READ, match=re.escape(operator)
    )


@pytest.mark.parametrize(
    "query",
    [
        {"$where": "this.count > 1"},
        {"$or": [{"count": 1}, {"$where": "true"}]},
        {"$and": [{"$or": [{"code": 1}, {"$and": [{"$where": "1"}]}]}]},
        {"$expr": {"$function": {"body": "x", "args": [], "lang": "js"}}},
        {"$expr": {"$gt": [{"$function": {"body": "x"}}, 1]}},
        {"tags": {"$elemMatch": {"$where": "1"}}},
        {"items": [{"$where": "1"}]},
    ],
)
def test_javascript_is_found_at_any_depth(query: dict[str, Any]) -> None:
    _rejected(
        validate_filter, query, READ, match=r"JavaScript|\$where|\$function"
    )


def test_javascript_error_names_operator_path_and_has_hint() -> None:
    with pytest.raises(PolicyError) as error:
        validate_filter({"$or": [{"count": 1}, {"$where": "1"}]}, FULL)
    text = str(error.value)
    assert "$where" in text
    assert "$or" in text
    assert error.value.beanie_hint


def test_javascript_is_rejected_even_in_full_mode() -> None:
    _rejected(validate_filter, {"$where": "1"}, FULL, match=r"\$where")


def test_filter_depth_limit() -> None:
    deep: dict[str, Any] = {"count": 1}
    for _ in range(40):
        deep = {"$and": [deep]}
    _rejected(validate_filter, deep, READ, match="deep")
    assert validate_filter(deep, Policy(max_filter_depth=100)) == ()


def test_regex_can_be_switched_off() -> None:
    policy = Policy(allow_regex=False)
    for query in (
        {"name": {"$regex": "x"}},
        {"$expr": {"$regexMatch": {"input": "$name", "regex": "x"}}},
        {"$or": [{"name": {"$regex": "x"}}]},
    ):
        _rejected(validate_filter, query, policy, match="regex")
    assert validate_filter({"name": "exact"}, policy) == ()


@pytest.mark.parametrize(
    "pattern", [Regex("^a"), Regex("^a", "i"), re.compile(r"^a")]
)
def test_regex_values_are_refused_when_regex_is_switched_off(
    pattern: Regex[str] | re.Pattern[str],
) -> None:
    policy = Policy(allow_regex=False)
    for query in (
        {"name": pattern},
        {"name": {"$in": [pattern, "other"]}},
        {"$or": [{"name": pattern}]},
        {"outer": {"mid": [{"leaf": pattern}]}},
    ):
        _rejected(validate_filter, query, policy, match="regex")
    _rejected(
        validate_pipeline,
        [{"$match": {"name": pattern}}],
        policy,
        match="regex",
    )
    assert validate_filter({"name": pattern}, READ) == ()


@pytest.mark.parametrize("policy", [READ, FULL])
def test_javascript_code_values_are_refused(policy: Policy) -> None:
    for query in (
        {"script": Code("this.count > 1")},
        {"items": [{"script": Code("1")}]},
    ):
        _rejected(validate_filter, query, policy, match="JavaScript")


def test_unknown_fields_give_warnings_with_suggestions() -> None:
    known = {"customer_id", "status", "total", "items", "_id"}
    warnings = validate_filter({"custmer_id": 1}, READ, known_fields=known)
    assert len(warnings) == 1
    assert "custmer_id" in warnings[0]
    assert "customer_id" in warnings[0]


def test_known_and_dotted_fields_do_not_warn() -> None:
    known = {"customer_id", "items"}
    assert (
        validate_filter(
            {"customer_id": 1, "items.sku": "a", "$or": [{"items": 1}]},
            READ,
            known_fields=known,
        )
        == ()
    )


def test_warnings_look_into_logical_operators() -> None:
    warnings = validate_filter(
        {"$or": [{"statuss": 1}, {"total": 2}]},
        READ,
        known_fields={"status", "total"},
    )
    assert len(warnings) == 1
    assert "status" in warnings[0]


def test_unknown_fields_are_warnings_never_errors() -> None:
    warnings = validate_filter({"nonsense": 1}, READ, known_fields={"status"})
    assert len(warnings) == 1
    assert "nonsense" in warnings[0]


# ---------------------------------------------------------------- pipelines


@pytest.mark.parametrize(
    "pipeline",
    [
        [],
        [{"$match": {"count": 1}}],
        [
            {"$match": {"status": "paid"}},
            {"$group": {"_id": "$customer_id", "total": {"$sum": 1}}},
            {"$sort": {"total": -1}},
            {"$limit": 10},
        ],
        [
            {
                "$lookup": {
                    "from": "customers",
                    "localField": "cid",
                    "foreignField": "_id",
                    "as": "customer",
                }
            },
            {"$unwind": "$customer"},
        ],
        [{"$facet": {"counts": [{"$count": "n"}], "top": [{"$limit": 3}]}}],
        [{"$bucketAuto": {"groupBy": "$total", "buckets": 5}}],
        [
            {
                "$setWindowFields": {
                    "sortBy": {"ts": 1},
                    "output": {
                        "running": {
                            "$sum": "$amount",
                            "window": {"documents": ["unbounded", "current"]},
                        }
                    },
                }
            }
        ],
        [{"$sample": {"size": 10}}],
        [
            {
                "$unionWith": {
                    "coll": "archive",
                    "pipeline": [{"$match": {"count": 1}}],
                }
            }
        ],
        [
            {
                "$graphLookup": {
                    "from": "orgs",
                    "startWith": "$boss",
                    "connectFromField": "boss",
                    "connectToField": "_id",
                    "as": "chain",
                }
            }
        ],
        [
            {
                "$vectorSearch": {
                    "index": "vec",
                    "path": "embedding",
                    "queryVector": [1],
                    "limit": 3,
                    "numCandidates": 10,
                }
            }
        ],
        [{"$search": {"text": {"query": "x", "path": "title"}}}],
    ],
)
def test_ordinary_pipelines_pass(pipeline: list[dict[str, Any]]) -> None:
    assert validate_pipeline(pipeline, READ) == ()


@pytest.mark.parametrize(
    "pipeline",
    [
        [{"$match": {"$where": "1"}}],
        [
            {
                "$addFields": {
                    "calc": {
                        "$function": {"body": "x", "args": [], "lang": "js"}
                    }
                }
            }
        ],
        [{"$group": {"_id": None, "calc": {"$accumulator": {"init": "x"}}}}],
        [{"$facet": {"branch": [{"$match": {"$where": "1"}}]}}],
        [
            {
                "$lookup": {
                    "from": "orders",
                    "as": "joined",
                    "pipeline": [
                        {"$match": {"$expr": {"$function": {"body": "1"}}}}
                    ],
                }
            }
        ],
        [
            {
                "$unionWith": {
                    "coll": "orders",
                    "pipeline": [{"$match": {"$where": "1"}}],
                }
            }
        ],
        [
            {
                "$project": {
                    "calc": {"$cond": [True, {"$function": {"body": "1"}}, 0]}
                }
            }
        ],
    ],
)
def test_javascript_is_found_in_every_part_of_a_pipeline(
    pipeline: list[dict[str, Any]],
) -> None:
    _rejected(
        validate_pipeline,
        pipeline,
        FULL,
        match=r"JavaScript|\$where|\$function|\$accumulator",
    )


@pytest.mark.parametrize(
    "stage",
    [
        "$currentOp",
        "$listSessions",
        "$listLocalSessions",
        "$planCacheStats",
        "$shardedDataDistribution",
        "$changeStream",
    ],
)
def test_administrative_stages_are_never_allowed(stage: str) -> None:
    _rejected(
        validate_pipeline, [{stage: {}}], FULL, match=stage.replace("$", r"\$")
    )


def test_unknown_stages_are_rejected_not_passed_through() -> None:
    _rejected(
        validate_pipeline,
        [{"$notAStage": {}}],
        FULL,
        match="unknown|not allowed",
    )


def test_stage_shape_is_checked() -> None:
    _rejected(
        validate_pipeline, [{"$match": {}, "$limit": 1}], READ, match="one"
    )
    not_dict_stage: Any = ["$match"]
    _rejected(validate_pipeline, not_dict_stage, READ, match="stage")
    _rejected(validate_pipeline, [{}], READ, match="stage")
    not_list_pipeline: Any = {"$match": {}}
    _rejected(validate_pipeline, not_list_pipeline, READ, match="list")


@pytest.mark.parametrize("stage", ["$out", "$merge"])
def test_write_stages_are_refused_in_every_mode_and_place(stage: str) -> None:
    spec: Any = "target" if stage == "$out" else {"into": "target"}
    pipelines: list[list[dict[str, Any]]] = [
        [{"$match": {}}, {stage: spec}],
        [{stage: spec}, {"$match": {}}],
        [{"$facet": {"branch": [{stage: spec}]}}],
        [{"$unionWith": {"coll": "orders", "pipeline": [{stage: spec}]}}],
    ]
    for policy in (READ, Policy(mode=Mode.NO_DELETE), FULL):
        for pipeline in pipelines:
            with pytest.raises(PolicyError) as caught:
                validate_pipeline(pipeline, policy)
            assert "not allowed in a read" in str(caught.value)
            assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "stage",
    [
        {
            "$lookup": {
                "from": "secret",
                "localField": "cid",
                "foreignField": "_id",
                "as": "joined",
            }
        },
        {"$unionWith": "secret"},
        {"$unionWith": {"coll": "secret"}},
        {
            "$graphLookup": {
                "from": "secret",
                "startWith": "$parent",
                "connectFromField": "parent",
                "connectToField": "_id",
                "as": "chain",
            }
        },
    ],
)
def test_joins_cannot_reach_denied_collections(stage: dict[str, Any]) -> None:
    policy = Policy(collections_deny=(Name("secret"),))
    _rejected(validate_pipeline, [stage], policy, match="secret")


def test_joins_inside_sub_pipelines_are_checked_too() -> None:
    policy = Policy(collections_deny=(Name("secret"),))
    pipeline = [
        {
            "$facet": {
                "branch": [
                    {
                        "$lookup": {
                            "from": "secret",
                            "as": "joined",
                            "localField": "cid",
                            "foreignField": "_id",
                        }
                    }
                ]
            }
        }
    ]
    _rejected(validate_pipeline, pipeline, policy, match="secret")


def test_stage_count_limit() -> None:
    pipeline: list[dict[str, Any]] = [{"$match": {}}] * 30
    _rejected(
        validate_pipeline,
        pipeline,
        Policy(max_pipeline_stages=25),
        match="stages",
    )
    assert validate_pipeline(pipeline, Policy(max_pipeline_stages=30)) == ()


def test_stages_in_sub_pipelines_count_towards_the_limit() -> None:
    pipeline: list[dict[str, Any]] = [
        {"$facet": {"branch": [{"$match": {}}] * 30}}
    ]
    _rejected(
        validate_pipeline,
        pipeline,
        Policy(max_pipeline_stages=25),
        match="stages",
    )


def test_nesting_depth_limit() -> None:
    inner: list[dict[str, Any]] = [{"$match": {}}]
    for _ in range(20):
        inner = [{"$facet": {"branch": inner}}]
    _rejected(
        validate_pipeline, inner, Policy(max_filter_depth=8), match="deep"
    )


def test_regex_switch_applies_to_pipelines() -> None:
    policy = Policy(allow_regex=False)
    _rejected(
        validate_pipeline,
        [{"$match": {"name": {"$regex": "x"}}}],
        policy,
        match="regex",
    )


def test_match_stages_warn_about_unknown_fields() -> None:
    warnings = validate_pipeline(
        [{"$match": {"custmer_id": 1}}],
        READ,
        known_fields={"customer_id", "_id"},
    )
    assert any("customer_id" in warning for warning in warnings)


def test_lookup_subpipeline_uses_target_collection_schema() -> None:
    pipeline = [
        {
            "$lookup": {
                "from": "orders",
                "localField": "_id",
                "foreignField": "customer_id",
                "pipeline": [{"$match": {"_deleted_at": None}}],
                "as": "order",
            }
        },
        {"$match": {"order.status": "paid"}},
    ]
    warnings = validate_pipeline(
        pipeline,
        READ,
        known_fields={"_id", "name"},
        known_for=lambda coll: {"_id", "customer_id", "status", "_deleted_at"}
        if coll == "orders"
        else None,
    )
    assert warnings == ()

    typo_pipeline = [
        {
            "$lookup": {
                "from": "orders",
                "localField": "_id",
                "foreignField": "customer_id",
                "pipeline": [{"$match": {"stauts": "paid"}}],
                "as": "order",
            }
        }
    ]
    typo_warnings = validate_pipeline(
        typo_pipeline,
        READ,
        known_fields={"_id", "name"},
        known_for=lambda coll: {"_id", "customer_id", "status", "_deleted_at"}
        if coll == "orders"
        else None,
    )
    assert any("status" in warning for warning in typo_warnings)


def test_validation_never_mutates_its_input() -> None:
    pipeline: list[dict[str, Any]] = [
        {"$match": {"count": {"$in": [1, 2]}}},
        {"$limit": 5},
    ]
    before = repr(pipeline)
    validate_pipeline(pipeline, READ)
    assert repr(pipeline) == before


def _same_database(stage: dict[str, Any]) -> dict[str, Any]:
    ((_, spec),) = stage.items()
    copied = dict(spec)
    target = copied.get("from", copied)
    if "from" in copied:
        copied["from"] = {"db": "shop", "coll": target["coll"]}
        return copied
    return {"db": "shop", "coll": target["coll"]}


@pytest.mark.parametrize(
    "stage",
    [
        {"$lookup": {"from": {"db": "other", "coll": "orders"}, "as": "j"}},
        {"$unionWith": {"db": "other", "coll": "orders"}},
        {"$graphLookup": {"from": {"db": "other", "coll": "orders"}}},
    ],
)
def test_joins_cannot_reach_another_database(stage: dict[str, Any]) -> None:
    _rejected(
        validate_pipeline, [stage], READ, database="shop", match="database"
    )
    assert (
        validate_pipeline(
            [{next(iter(stage)): _same_database(stage)}],
            READ,
            database="shop",
        )
        == ()
    )


# ------------------------------------------------------------ query size limit


def test_huge_filter_is_refused_before_walk() -> None:
    wide = {"$or": [{"num": idx} for idx in range(30_000)]}
    with pytest.raises(PolicyError, match="too large"):
        validate_filter(wide, Policy())


def test_huge_pipeline_is_refused_too() -> None:
    pipeline = [{"$match": {"$or": [{"num": idx} for idx in range(30_000)]}}]
    with pytest.raises(PolicyError, match="too large"):
        validate_pipeline(pipeline, Policy())


def test_ordinary_queries_are_well_below_size_limit() -> None:
    assert (
        validate_filter(
            {"$or": [{"num": idx} for idx in range(500)]}, Policy()
        )
        == ()
    )


# ------------------------------------------- unknown fields in $group & $sort


def test_group_warns_on_unknown_fields_in_id_and_accumulators() -> None:
    warnings = validate_pipeline(
        [
            {
                "$group": {
                    "_id": "$regin",
                    "revenue": {"$sum": "$revenue"},
                    "avg_line": {"$avg": {"$multiply": ["$total", "$qtyy"]}},
                }
            }
        ],
        READ,
        known_fields={"region", "total", "qty"},
    )
    assert any(
        "regin" in w and "did you mean 'region'?" in w for w in warnings
    )
    assert any("revenue" in w for w in warnings)
    assert any("qtyy" in w and "did you mean 'qty'?" in w for w in warnings)


def test_group_ignores_system_variables_and_literals() -> None:
    warnings = validate_pipeline(
        [
            {
                "$group": {
                    "_id": "$region",
                    "docs": {"$push": "$$ROOT"},
                    "tag": {"$first": {"$literal": "$not_a_field"}},
                    "count": {"$sum": 1},
                }
            }
        ],
        READ,
        known_fields={"region", "total"},
    )
    assert warnings == ()


def test_sort_warns_on_unknown_fields_before_group_and_respects_group_outputs() -> (
    None
):
    before_group = validate_pipeline(
        [{"$sort": {"total_amount": -1, "totl": 1}}],
        READ,
        known_fields={"region", "total"},
    )
    assert any("total_amount" in w for w in before_group)
    assert any(
        "totl" in w and "did you mean 'total'?" in w for w in before_group
    )

    after_group_valid = validate_pipeline(
        [
            {"$group": {"_id": "$region", "revenue": {"$sum": "$total"}}},
            {"$sort": {"revenue": -1}},
        ],
        READ,
        known_fields={"region", "total"},
    )
    assert after_group_valid == ()

    after_group_typo = validate_pipeline(
        [
            {"$group": {"_id": "$region", "revenue": {"$sum": "$total"}}},
            {"$sort": {"revenu": -1}},
        ],
        READ,
        known_fields={"region", "total"},
    )
    assert any(
        "revenu" in w and "did you mean 'revenue'?" in w
        for w in after_group_typo
    )


def test_sort_respects_add_fields_and_project() -> None:
    after_add_fields = validate_pipeline(
        [
            {"$addFields": {"total_with_tax": {"$multiply": ["$total", 1.1]}}},
            {"$sort": {"total_with_tax": -1}},
        ],
        READ,
        known_fields={"region", "total"},
    )
    assert after_add_fields == ()

    after_project = validate_pipeline(
        [
            {"$project": {"grand_total": "$total"}},
            {"$sort": {"grand_total": -1}},
        ],
        READ,
        known_fields={"region", "total"},
    )
    assert after_project == ()
