"""Write verb refusal timing (BEANI-2362, 1089 A): wrong types, refused
options, and `bulk_writer` with a selection fail AT THE CALL across all write
verbs and chain orders; missing `.where(...)` array filters fail at `await`
because a later chained `.update(array_filters=...)` can still supply them."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError, UpdateError, UsageError
from beanie.fields import where
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.contract


class Widget(Document):
    sku: str = ""
    qty: int = 0
    items: list[dict[str, int]] = []


class OtherWidget(Document):
    name: str = ""


class WidgetProjection(BaseModel):
    sku: str


@pytest.fixture
async def widgets():
    async with init(Widget, OtherWidget) as database:
        await Widget(sku="a", qty=1, items=[{"n": 1}, {"n": 5}]).insert()
        await Widget(sku="b", qty=2, items=[{"n": 2}]).insert()
        yield database


@pytest.mark.parametrize(
    "build, exc_type, match, hint_fragment",
    [
        pytest.param(
            lambda: Widget.find_one(Widget.sku == "a").replace_one(
                OtherWidget()
            ),
            QueryError,
            "OtherWidget",
            "Pass an instance of Widget",
            id="replace_one-wrong-document-type",
        ),
        pytest.param(
            lambda: Widget.find_one(Widget.sku == "a").replace_one(5),
            QueryError,
            "int",
            "Pass an instance of Widget",
            id="replace_one-non-document-type",
        ),
        pytest.param(
            lambda: Widget.find_one(
                Widget.sku == "a", max_time_ms=100
            ).replace_one(Widget(sku="a")),
            QueryError,
            "max_time_ms",
            "Leave max_time_ms out of find()",
            id="replace_one-max_time_ms",
        ),
        pytest.param(
            lambda: Widget.find_one(
                Widget.sku == "a", projection_model=WidgetProjection
            ).replace_one(Widget(sku="a")),
            QueryError,
            "projection_model",
            "Leave projection_model out of find()",
            id="replace_one-projection-kwarg",
        ),
        pytest.param(
            lambda: (
                Widget.find_one(Widget.sku == "a")
                .project(WidgetProjection)
                .replace_one(Widget(sku="a"))
            ),
            QueryError,
            "projection_model",
            "Leave projection_model out of find()",
            id="replace_one-projection-chained",
        ),
        pytest.param(
            lambda: Widget.find_one(
                Widget.sku == "a", ignore_cache=True
            ).replace_one(Widget(sku="a")),
            QueryError,
            "ignore_cache",
            "Leave ignore_cache out",
            id="replace_one-ignore_cache-query",
        ),
        pytest.param(
            lambda: Widget.find_one(Widget.sku == "a").replace_one(
                Widget(sku="a"), ignore_cache=True
            ),
            QueryError,
            "ignore_cache",
            "Leave ignore_cache out",
            id="replace_one-ignore_cache-call",
        ),
        pytest.param(
            lambda: Widget.find_one(Widget.sku == "a").replace_one(
                Widget(sku="a"), on_conflict="x"
            ),
            UsageError,
            "on_conflict",
            "Remove on_conflict from the call.",
            id="replace_one-on_conflict",
        ),
        pytest.param(
            lambda: Widget.find_one(Widget.sku == "a").replace_one(
                Widget(sku="a"), session="not-a-session"
            ),
            UsageError,
            "session=",
            "start_session",
            id="replace_one-bad-session",
        ),
        pytest.param(
            lambda: Widget.find_one(Widget.qty > 0, sort="-qty").replace_one(
                Widget(sku="x"), bulk_writer=BulkWriter()
            ),
            QueryError,
            "bulk_writer",
            "bulk_writer",
            id="replace_one-bulk_writer-sort-kwarg",
        ),
        pytest.param(
            lambda: (
                Widget.find_one(Widget.qty > 0)
                .find_one(sort="-qty")
                .replace_one(Widget(sku="x"), bulk_writer=BulkWriter())
            ),
            QueryError,
            "bulk_writer",
            "bulk_writer",
            id="replace_one-bulk_writer-sort-chained",
        ),
        pytest.param(
            lambda: (
                Widget.find(Widget.qty > 0)
                .sort("-qty")
                .update(Set({Widget.qty: 2}))
                .update(Set({Widget.sku: "x"}), bulk_writer=BulkWriter())
            ),
            QueryError,
            "bulk_writer",
            "bulk_writer",
            id="update_many-chained-bulk_writer-with-selection",
        ),
        pytest.param(
            lambda: (
                Widget.find_one(Widget.qty > 0, sort="-qty")
                .update(Set({Widget.qty: 2}))
                .update(Set({Widget.sku: "x"}), bulk_writer=BulkWriter())
            ),
            QueryError,
            "bulk_writer",
            "bulk_writer",
            id="update_one-chained-bulk_writer-with-selection",
        ),
        pytest.param(
            lambda: (
                Widget.find(Widget.qty > 0)
                .update(Set({Widget.qty: 2}))
                .update(Set({Widget.sku: "x"}), on_conflict="x")
            ),
            UsageError,
            "on_conflict",
            "Remove on_conflict from the call.",
            id="update-chained-on_conflict",
        ),
        pytest.param(
            lambda: (
                Widget.find(Widget.qty > 0)
                .update(Set({Widget.qty: 2}))
                .update(Set({Widget.sku: "x"}), ignore_cache=True)
            ),
            QueryError,
            "ignore_cache",
            "Leave ignore_cache out",
            id="update-chained-ignore_cache",
        ),
    ],
)
def test_bad_write_call_is_refused_at_the_call(
    widgets, build, exc_type, match, hint_fragment
):
    with pytest.raises(exc_type, match=match) as caught:
        build()

    assert hint_fragment in (caught.value.beanie_hint or "")


async def test_where_array_filter_fails_at_await_and_can_be_supplied_later(
    widgets,
):
    # Not refused at the call: a later chained update() may supply array_filters
    pending = Widget.find(Widget.sku == "a").update(
        Set({where(Widget.items, "el")["n"]: 9})
    )
    with pytest.raises(UpdateError, match="el") as caught:
        await pending
    assert "array_filters" in (caught.value.beanie_hint or "")

    # Supplying array_filters in a later chain step succeeds
    await (
        Widget.find(Widget.sku == "a")
        .update(Set({where(Widget.items, "el")["n"]: 9}))
        .update(Set({Widget.qty: 10}), array_filters=[{"el.n": {"$gt": 2}}])
    )
    stored = await Widget.find_one(Widget.sku == "a")
    assert stored.qty == 10
    assert stored.items == [{"n": 1}, {"n": 9}]
