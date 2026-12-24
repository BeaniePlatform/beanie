"""Unit tests for shared init helpers in `beanie._odm.utils.init.shared`:
`PutBack`, `check_models_given`, `get_model`, `pipeline_dependencies`,
`unknown_settings`, and `settings_attributes`."""

import dataclasses

import pytest

from beanie import Document
from beanie._odm.utils.init.shared import (
    PutBack,
    check_models_given,
    get_model,
    pipeline_dependencies,
    settings_attributes,
    unknown_settings,
)
from beanie.exceptions import InitError, QueryError

pytestmark = pytest.mark.unit


class LedgerEntry(Document):
    title: str = ""


# PutBack


def test_put_back_calls_restore_and_exposes_cls():
    called: list[str] = []

    def restore() -> None:
        called.append("restored")

    put_back = PutBack(cls=LedgerEntry, restore=restore)
    assert put_back.cls is LedgerEntry
    put_back()
    assert called == ["restored"]


def test_put_back_is_frozen():
    put_back = PutBack(cls=LedgerEntry, restore=lambda: None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        put_back.cls = Document


# check_models_given


def test_check_models_given_accepts_non_empty_sequence():
    check_models_given([LedgerEntry], "needs models", "init_beanie")


def test_check_models_given_refuses_empty_sequence_with_code_and_hint():
    with pytest.raises(InitError, match="needs models") as caught:
        check_models_given([], "needs models", "init_beanie")

    assert caught.value.beanie_code == "no_models"
    assert "init_beanie(" in (caught.value.beanie_hint or "")


# get_model


def test_get_model_resolves_a_dotted_path_to_the_class():
    resolved = get_model(f"{__name__}.LedgerEntry")
    assert resolved is LedgerEntry


def test_get_model_raises_init_error_with_hint_without_a_dot():
    with pytest.raises(
        InitError, match=r"doesn't have a '\.' separating"
    ) as caught:
        get_model("NoDotsHere")

    assert caught.value.beanie_code == "model_path_without_dot"
    assert "list of models" in (caught.value.beanie_hint or "")


def test_get_model_raises_init_error_for_a_missing_class():
    with pytest.raises(
        InitError, match="no class called 'NotAClass'"
    ) as caught:
        get_model(f"{__name__}.NotAClass")

    assert caught.value.beanie_code == "model_class_missing"
    assert caught.value.beanie_hint


def test_get_model_raises_init_error_for_an_unimportable_module():
    with pytest.raises(InitError, match=r"not\.a\.real\.module") as caught:
        get_model("not.a.real.module.Thing")

    assert caught.value.beanie_code == "model_module_missing"
    assert "module" in (caught.value.beanie_hint or "")
    assert isinstance(caught.value.__cause__, ModuleNotFoundError)


# pipeline_dependencies


@pytest.mark.parametrize("stages", [None, "text", 5, 1.5, True, b"x"])
def test_pipeline_dependencies_of_non_pipeline_is_empty(stages):
    assert pipeline_dependencies(stages) == set()


def test_pipeline_dependencies_reads_lookup_and_graph_lookup_by_from():
    stages = [
        {
            "$lookup": {
                "from": "owners",
                "localField": "owner_id",
                "foreignField": "_id",
                "as": "owner",
            }
        },
        {
            "$graphLookup": {
                "from": "tree",
                "startWith": "$parent_id",
                "connectFromField": "parent_id",
                "connectToField": "_id",
                "as": "ancestors",
            }
        },
    ]
    assert pipeline_dependencies(stages) == {"owners", "tree"}


def test_pipeline_dependencies_reads_collection_of_object_from():
    stages = [
        {"$lookup": {"from": {"db": "other", "coll": "orders"}, "as": "out"}},
        {"$lookup": {"pipeline": [{"$documents": [{"x": 1}]}], "as": "empty"}},
    ]
    assert pipeline_dependencies(stages) == {"orders"}


def test_pipeline_dependencies_refuses_non_name_from():
    cases = [
        (
            {"$lookup": {"from": 5, "as": "out"}},
            "$lookup",
            "the collection is not a name",
        ),
        (
            {"$lookup": "not a mapping"},
            "$lookup",
            "its body is a str",
        ),
        (
            {"$graphLookup": ["not a mapping"]},
            "$graphLookup",
            "its body is a list",
        ),
    ]
    for stage, stage_name, reason in cases:
        with pytest.raises(QueryError) as caught:
            pipeline_dependencies([stage])
        text = str(caught.value)
        assert stage_name in text
        assert reason in text
        assert caught.value.beanie_hint


def test_pipeline_dependencies_reads_union_with_in_both_forms():
    stages = [
        {"$unionWith": "plain_form"},
        {"$unionWith": {"coll": "long_form", "pipeline": []}},
    ]
    assert pipeline_dependencies(stages) == {"plain_form", "long_form"}


def test_pipeline_dependencies_union_with_pipeline_and_no_collection():
    stages = [{"$unionWith": {"pipeline": [{"$documents": [{"count": 1}]}]}}]
    assert pipeline_dependencies(stages) == set()
    with pytest.raises(QueryError) as caught:
        pipeline_dependencies([{"$unionWith": {"coll": 7}}])
    text = str(caught.value)
    assert "$unionWith" in text
    assert "the collection is not a name" in text
    assert caught.value.beanie_hint


def test_pipeline_dependencies_looks_into_nested_pipelines():
    stages = [
        {
            "$lookup": {
                "from": "alpha",
                "as": "first",
                "pipeline": [{"$lookup": {"from": "beta", "as": "second"}}],
            }
        },
        {
            "$unionWith": {
                "coll": "gamma",
                "pipeline": [
                    {"$graphLookup": {"from": "delta", "as": "third"}}
                ],
            }
        },
        {
            "$facet": {
                "one": [{"$lookup": {"from": "epsilon", "as": "fourth"}}],
                "two": [{"$unionWith": "zeta"}],
            }
        },
    ]
    assert pipeline_dependencies(stages) == {
        "alpha",
        "beta",
        "gamma",
        "delta",
        "epsilon",
        "zeta",
    }


def test_pipeline_dependencies_ignores_plain_from_and_coll_keys():
    stages = [
        {"$match": {"from": "not_a_collection"}},
        {"$project": {"coll": 1, "from": 1}},
    ]
    assert pipeline_dependencies(stages) == set()


# unknown_settings and settings_attributes


def test_unknown_settings_ignores_private_and_known_names():
    found = unknown_settings(
        {"name": "books", "_helper": 1, "extra_flag": True, "typo": "x"},
        known={"name", "use_cache"},
    )
    assert found == ["extra_flag", "typo"]


def test_settings_attributes_reads_public_and_inherited_attributes():
    class BaseSettings:
        use_cache = True
        name = "base_items"
        _private_note = "kept"

    class ChildSettings(BaseSettings):
        name = "child_items"

    assert settings_attributes(None) == {}
    assert settings_attributes(ChildSettings) == {
        "_private_note": "kept",
        "name": "child_items",
        "use_cache": True,
    }
