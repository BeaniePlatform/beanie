"""A Frame (and PipelineBuilder) reads data and never runs server-side
JavaScript or writes data: the compiled output pipeline of
`get_aggregation_pipeline()` enforces this invariant regardless of which step
or expression introduced the operator (docs/frame/reference.md "Raw stages")."""

from typing import Any

import pytest
from bson import Code

from beanie import Document, agg
from beanie._odm.queries.pipeline import PipelineBuilder
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class LedgerEntry(Document):
    account: str
    amount: float


class _RawPipelineExpr(agg.AggExpr):
    """Subclass bypassing `AggExpr.__init__` so tests prove the compiled
    output pipeline check in `get_aggregation_pipeline()` runs on its own."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.expr = payload


@pytest.fixture
async def database():
    async with init(LedgerEntry) as database:
        yield database


_JS_FUNC = {
    "$function": {
        "body": "function(){return true}",
        "args": [],
        "lang": "js",
    }
}
_JS_FUNC_MIXED = {
    "$Function": {
        "body": "function(){return true}",
        "args": [],
        "lang": "js",
    }
}


@pytest.mark.parametrize(
    "build, expected",
    [
        (
            lambda: Frame(LedgerEntry).filter(agg.AggExpr(_JS_FUNC)),
            "$function",
        ),
        (
            lambda: Frame(LedgerEntry).filter(
                agg.AggExpr({"$where": "this.amount > 0"})
            ),
            "$where",
        ),
        (
            lambda: Frame(LedgerEntry).filter(
                agg.AggExpr({"$WHERE": "this.amount > 0"})
            ),
            "$WHERE",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                computed=agg.AggExpr(_JS_FUNC)
            ),
            "$function",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                computed=agg.AggExpr(_JS_FUNC_MIXED)
            ),
            "$Function",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                acc=agg.AggExpr({"$accumulator": {"init": "function(){}"}})
            ),
            "$accumulator",
        ),
        (
            lambda: Frame(LedgerEntry).select(bad=agg.AggExpr(_JS_FUNC)),
            "$function",
        ),
        (
            lambda: (
                Frame(LedgerEntry)
                .group_by("account")
                .agg(total=agg.Sum(agg.AggExpr(_JS_FUNC)))
            ),
            "$function",
        ),
        (
            lambda: Frame(LedgerEntry).facet(
                branch=lambda f: f.with_columns(x=agg.AggExpr(_JS_FUNC))
            ),
            "$function",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                branch=agg.When(
                    LedgerEntry.amount > 0,
                    agg.AggExpr(_JS_FUNC),
                    otherwise=0,
                )
            ),
            "$function",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                branch=agg.When(agg.AggExpr(_JS_FUNC), 1, otherwise=0)
            ),
            "$function",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                abs_val=agg.Abs(agg.AggExpr(_JS_FUNC))
            ),
            "$function",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                bypass=_RawPipelineExpr(_JS_FUNC)
            ),
            "$function",
        ),
    ],
    ids=[
        "filter_agg_expr_function",
        "filter_agg_expr_where",
        "filter_agg_expr_where_upper",
        "with_columns_agg_expr_function",
        "with_columns_agg_expr_function_mixed",
        "with_columns_agg_expr_accumulator",
        "select_agg_expr_function",
        "group_by_agg_function",
        "facet_branch_function",
        "when_then_function",
        "when_condition_function",
        "abs_field_ref_function",
        "custom_expr_bypassing_init",
    ],
)
def test_output_pipeline_refuses_javascript_from_any_step(
    database, build, expected
):
    with pytest.raises(QueryError) as caught:
        build().get_aggregation_pipeline()
    assert expected in str(caught.value)
    assert "JavaScript" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "aggregate()" in hint or "driver" in hint


@pytest.mark.parametrize(
    "build, expected",
    [
        (
            lambda: Frame(LedgerEntry).with_columns(
                sneaked=agg.AggExpr({"$out": "stolen"})
            ),
            "$out",
        ),
        (
            lambda: Frame(LedgerEntry).filter(
                agg.AggExpr({"$merge": {"into": "stolen"}})
            ),
            "$merge",
        ),
        (
            lambda: Frame(LedgerEntry).select(
                sneaked=agg.Op("$out", "stolen")
            ),
            "$out",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                sneaked=agg.Op("$merge", {"into": "stolen"})
            ),
            "$merge",
        ),
        (
            lambda: Frame(LedgerEntry).facet(
                branch=lambda f: f.with_columns(x=agg.Op("$out", "stolen"))
            ),
            "$out",
        ),
        (
            lambda: Frame(LedgerEntry).raw_stage({"$OUT": "stolen"}),
            "$OUT",
        ),
        (
            lambda: Frame(LedgerEntry).raw_stage(
                {"$Merge": {"into": "stolen"}}
            ),
            "$Merge",
        ),
        (
            lambda: Frame(LedgerEntry).with_columns(
                bypass=_RawPipelineExpr({"$out": "stolen"})
            ),
            "$out",
        ),
    ],
    ids=[
        "with_columns_agg_expr_out",
        "filter_agg_expr_merge",
        "select_op_out",
        "with_columns_op_merge",
        "facet_branch_op_out",
        "raw_stage_out_upper",
        "raw_stage_merge_mixed",
        "custom_expr_out_bypassing_init",
    ],
)
def test_output_pipeline_refuses_write_stages_from_any_step(
    database, build, expected
):
    with pytest.raises(QueryError) as caught:
        build().get_aggregation_pipeline()
    assert expected in str(caught.value)
    assert "writes data" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "aggregate()" in hint


@pytest.mark.parametrize(
    "build",
    [
        lambda: Frame(LedgerEntry).filter({"account": Code("function(){}")}),
        lambda: Frame(LedgerEntry).filter({"account": [Code("function(){}")]}),
        lambda: Frame(LedgerEntry).raw_stage(
            {"$match": {"account": {"nested": Code("function(){}")}}}
        ),
        lambda: Frame(LedgerEntry).with_columns(x=Code("function(){}")),
        lambda: Frame(LedgerEntry).with_columns(
            x={"fn": [Code("function(){}")]}
        ),
        lambda: Frame(LedgerEntry).with_columns(
            x=agg.Lit(Code("function(){}"))
        ),
        lambda: Frame(LedgerEntry).with_columns(
            x=agg.Abs(Code("function(){}"))
        ),
        lambda: Frame(LedgerEntry).with_columns(
            x=agg.Coalesce(LedgerEntry.account, Code("function(){}"))
        ),
        lambda: Frame(LedgerEntry).with_columns(x=[Code("function(){}")]),
        lambda: Frame(LedgerEntry).with_columns(
            x=agg.Abs([Code("function(){}")])
        ),
    ],
    ids=[
        "filter_bson_code",
        "filter_nested_list_bson_code",
        "raw_stage_nested_dict_bson_code",
        "with_columns_bson_code",
        "with_columns_nested_bson_code",
        "lit_bson_code",
        "abs_field_ref_bson_code",
        "coalesce_value_ref_bson_code",
        "with_columns_list_bson_code",
        "abs_list_safe_value_bson_code",
    ],
)
def test_output_pipeline_refuses_bson_code(database, build):
    with pytest.raises(QueryError) as caught:
        build().get_aggregation_pipeline()
    message = str(caught.value)
    assert "JavaScript" in message
    assert "Code" in message
    hint = caught.value.beanie_hint or ""
    assert "aggregate()" in hint or "driver" in hint


@pytest.mark.parametrize(
    "operator, arg",
    [
        ("$FUNCTION", {"body": "f", "args": [], "lang": "js"}),
        ("$Accumulator", {"init": "f"}),
        ("$WHERE", "true"),
    ],
    ids=["op_function_upper", "op_accumulator_mixed", "op_where_upper"],
)
def test_op_refuses_javascript_operators_case_insensitively(operator, arg):
    with pytest.raises(QueryError) as caught:
        agg.Op(operator, arg)
    assert operator in str(caught.value)
    assert "JavaScript" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "JavaScript" in hint


@pytest.mark.parametrize(
    "build, expected_word",
    [
        (
            lambda: PipelineBuilder().filter(_RawPipelineExpr(_JS_FUNC)),
            "$function",
        ),
        (
            lambda: PipelineBuilder().with_columns(
                x=_RawPipelineExpr({"$out": "copy"})
            ),
            "$out",
        ),
        (
            lambda: PipelineBuilder().with_columns(x=Code("function(){}")),
            "Code",
        ),
    ],
    ids=["builder_js", "builder_write_stage", "builder_bson_code"],
)
def test_pipeline_builder_output_enforces_guard_directly(build, expected_word):
    with pytest.raises(QueryError) as caught:
        build().get_aggregation_pipeline()
    assert expected_word in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "aggregate()" in hint or "driver" in hint


def test_output_pipeline_allows_safe_read_frame(database):
    pipeline = (
        Frame(LedgerEntry)
        .filter(LedgerEntry.amount > 0)
        .with_columns(doubled=agg.Abs(LedgerEntry.amount) * 2)
        .get_aggregation_pipeline()
    )
    assert pipeline[0] == {"$match": {"amount": {"$gt": 0}}}
    assert pipeline[1] == {
        "$set": {"doubled": {"$multiply": [{"$abs": "$amount"}, 2]}}
    }
