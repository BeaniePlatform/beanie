"""Unit tests for query cost parsing, assessment, and full-scan refusal."""

import pytest

from beanie.exceptions import PolicyError
from beanie.platform.explore._cost import (
    CollectionScan,
    Cost,
    Plan,
    assess,
    evaluate_collection_scans,
    parse_collection_plans,
    parse_explain,
    plan_nodes,
    refuse_full_scan,
)

pytestmark = pytest.mark.unit

COLLSCAN = {
    "queryPlanner": {
        "winningPlan": {"stage": "COLLSCAN", "direction": "forward"}
    }
}
INDEXED = {
    "stages": [
        {
            "$cursor": {
                "queryPlanner": {
                    "winningPlan": {
                        "stage": "FETCH",
                        "inputStage": {
                            "stage": "IXSCAN",
                            "indexName": "plan_1",
                        },
                    }
                }
            }
        },
        {"$group": {}},
    ]
}
SLOT_BASED = {
    "queryPlanner": {
        "winningPlan": {
            "queryPlan": {
                "stage": "GROUP",
                "inputStage": {"stage": "COLLSCAN"},
            },
            "slotBasedPlan": {},
        }
    }
}
UNION = {
    "queryPlanner": {
        "winningPlan": {
            "stage": "OR",
            "inputStages": [
                {"stage": "IXSCAN", "indexName": "status_1"},
                {"stage": "IXSCAN", "indexName": "status_1"},
                {"stage": "COLLSCAN"},
            ],
        }
    }
}


def test_a_collection_scan_is_recognised():
    assert parse_explain(COLLSCAN) == Plan("collection", ())


def test_an_index_scan_is_recognised_in_a_pipeline_plan():
    assert parse_explain(INDEXED) == Plan("index", ("plan_1",))


def test_a_non_ixscan_stage_with_an_index_name_is_still_an_index_scan():
    count_scan = {
        "queryPlanner": {
            "winningPlan": {
                "stage": "COUNT_SCAN",
                "indexName": "plan_1",
            }
        }
    }
    assert parse_explain(count_scan) == Plan("index", ("plan_1",))


def test_the_slot_based_engine_layout_is_read():
    assert parse_explain(SLOT_BASED) == Plan("collection", ())


def test_any_collection_scan_wins_and_deduplicates_indexes():
    assert parse_explain(UNION) == Plan("collection", ("status_1",))


def test_an_unreadable_plan_is_unknown():
    assert parse_explain({}) == Plan("unknown", ())
    assert parse_explain({"ok": 1}) == Plan("unknown", ())


def test_big_scans_are_warned_about_with_sorted_available_indexes():
    cost = assess(
        parse_explain(COLLSCAN),
        documents=500_000,
        available=("plan_1", "created_at_1"),
        warn_at=100_000,
    )
    assert cost == Cost(
        scan="collection",
        indexes=(),
        documents=500_000,
        expensive=True,
        warnings=(
            "this reads all 500000 documents of the collection "
            "(no index is used); indexes available: created_at_1, plan_1",
        ),
    )


def test_assess_warning_threshold_is_inclusive():
    below = assess(
        parse_explain(COLLSCAN), documents=99, available=(), warn_at=100
    )
    at_limit = assess(
        parse_explain(COLLSCAN), documents=100, available=(), warn_at=100
    )
    assert not below.expensive
    assert below.warnings == ()
    assert at_limit.expensive
    assert at_limit.warnings == (
        "this reads all 100 documents of the collection (no index is used)",
    )


def test_an_expensive_scan_without_indexes_does_not_list_any():
    cost = assess(
        parse_explain(COLLSCAN), documents=500, available=(), warn_at=100
    )
    assert cost.expensive
    assert cost.warnings == (
        "this reads all 500 documents of the collection (no index is used)",
    )


def test_indexed_queries_are_fine_on_big_collections():
    cost = assess(
        parse_explain(INDEXED),
        documents=5_000_000,
        available=("plan_1",),
        warn_at=100_000,
    )
    assert cost == Cost(
        scan="index",
        indexes=("plan_1",),
        documents=5_000_000,
        expensive=False,
        warnings=(),
    )


def test_cost_describes_itself():
    cost = Cost(
        "collection",
        ("plan_1",),
        10,
        expensive=True,
        warnings=("full scan warning",),
    )
    assert cost.to_dict() == {
        "scan": "collection",
        "indexes": ["plan_1"],
        "documents": 10,
        "expensive": True,
        "warnings": ["full scan warning"],
    }


def test_plan_nodes_lists_every_object_before_the_ones_inside_it():
    plan = {
        "stage": "FETCH",
        "inputStage": {"stage": "IXSCAN", "indexName": "status_1"},
        "others": [{"stage": "COLLSCAN"}],
        "tuple_branch": ({"stage": "SORT"},),
    }
    names = [node.get("stage") for node in plan_nodes([plan])]
    assert names == ["FETCH", "IXSCAN", "COLLSCAN", "SORT"]


def test_a_full_scan_over_the_limit_is_refused_with_the_indexes_to_use():
    cost = Cost("collection", (), 500, expensive=True, warnings=())
    with pytest.raises(
        PolicyError,
        match=(
            r"the query reads all 500 documents of 'events', "
            r"more than the 100 this policy allows for a full scan"
        ),
    ) as refused:
        refuse_full_scan(
            cost,
            max_docs=100,
            collection="events",
            indexes=("seq_1", "kind_1"),
            action="the query",
            way_out="or sample the data",
        )
    assert (
        refused.value.beanie_hint
        == "Filter on an indexed field first (kind_1, seq_1), or sample the data."
    )


def test_the_hint_without_indexes_names_none():
    cost = Cost("collection", (), 500, expensive=True, warnings=())
    with pytest.raises(
        PolicyError,
        match=(
            r"the filter reads all 500 documents of 'events', "
            r"more than the 100 this policy allows for a full scan"
        ),
    ) as refused:
        refuse_full_scan(
            cost,
            max_docs=100,
            collection="events",
            indexes=(),
            action="the filter",
            way_out="or narrow it",
        )
    assert (
        refused.value.beanie_hint
        == "Filter on an indexed field first, or narrow it."
    )


@pytest.mark.parametrize(
    "cost",
    [
        Cost("index", ("kind_1",), 10_000, expensive=False, warnings=()),
        Cost("collection", (), 100, expensive=True, warnings=()),
        Cost("collection", (), 50, expensive=False, warnings=()),
    ],
)
def test_a_scan_within_the_limit_or_an_index_is_not_refused(cost: Cost):
    refuse_full_scan(
        cost,
        max_docs=100,
        collection="events",
        indexes=(),
        action="the query",
        way_out="or sample the data",
    )
    refuse_full_scan(
        Cost("collection", (), 10**9, expensive=True, warnings=()),
        max_docs=None,
        collection="events",
        indexes=(),
        action="the query",
        way_out="or sample the data",
    )


def test_parse_collection_plans_handles_edge_shapes_and_bounds():
    assert parse_collection_plans(
        {"queryPlanner": {"winningPlan": {"stage": "COLLSCAN"}}},
        primary="events",
    ) == (CollectionScan("events", "collection", (), None),)

    assert (
        parse_collection_plans(
            {"queryPlanner": {"namespace": "db.events", "winningPlan": None}},
            primary="events",
        )
        == ()
    )

    assert parse_collection_plans(
        {
            "queryPlanner": {
                "namespace": "db.events",
                "winningPlan": {"stage": "EOF"},
            }
        },
        primary="events",
    ) == (CollectionScan("events", "unknown", (), None),)

    assert parse_collection_plans(
        {
            "queryPlanner": {
                "namespace": "db.events",
                "winningPlan": {
                    "stage": "OR",
                    "inputStages": [
                        {"stage": "IXSCAN", "indexName": "k_1"},
                        {"stage": "COLLSCAN"},
                    ],
                },
            }
        },
        primary="events",
    ) == (CollectionScan("events", "collection", ("k_1",), None),)

    assert parse_collection_plans(
        {
            "queryPlanner": {
                "namespace": "db.events",
                "winningPlan": {
                    "stage": "LIMIT",
                    "limitAmount": -1,
                    "inputStage": {"stage": "COLLSCAN"},
                },
            }
        },
        primary="events",
    ) == (CollectionScan("events", "collection", (), None),)

    assert parse_collection_plans(
        {
            "queryPlanner": {
                "namespace": "db.events",
                "winningPlan": {
                    "stage": "SKIP",
                    "skipAmount": 10,
                    "inputStage": {"stage": "COLLSCAN"},
                },
            }
        },
        primary="events",
    ) == (CollectionScan("events", "collection", (), None),)

    assert parse_collection_plans(
        {
            "queryPlanner": {
                "namespace": "db.events",
                "winningPlan": {
                    "stage": "EQ_LOOKUP",
                    "foreignCollection": "",
                    "inputStage": {"stage": "COLLSCAN"},
                },
            }
        },
        primary="events",
    ) == (CollectionScan("events", "collection", (), None),)


def test_evaluate_collection_scans_reports_foreign_warnings_and_fallbacks():
    foreign_warned = evaluate_collection_scans(
        [
            CollectionScan("big", "index", ("code_1",)),
            CollectionScan("other", "collection"),
        ],
        primary="big",
        documents={"big": 200, "other": 25},
        available={"big": ("code_1",), "other": ()},
        warn_at=10,
        max_docs=50,
        action="the query",
        way_out="or sample the data",
    )
    assert foreign_warned.scan == "index"
    assert foreign_warned.expensive is True
    assert len(foreign_warned.warnings) == 1
    assert "25 documents" in foreign_warned.warnings[0]

    missing_primary = evaluate_collection_scans(
        [CollectionScan("other", "index", ("code_1",))],
        primary="big",
        documents={"big": 200, "other": 25},
        available={"big": ("code_1",), "other": ("code_1",)},
        warn_at=10,
        max_docs=50,
        action="the query",
        way_out="or sample the data",
    )
    assert missing_primary.scan == "unknown"
    assert missing_primary.documents == 200
    assert missing_primary.expensive is False
