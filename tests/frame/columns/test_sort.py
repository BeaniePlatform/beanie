"""`Frame.sort`, `clear_sort` and `sort(..., merge=True)` (docs/frame/columns.md
"One sort, `clear_sort()` and `merge`"): the calls that follow each other are
one sort, as in the find query. What the keys may be, which names are refused
and what the rows look like in the end."""

import pytest
from pydantic import ConfigDict, Field

from beanie import Document
from beanie.agg import Sum
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import SortDirection
from tests.support.database import init

pytestmark = pytest.mark.feature


class Ticket(Document):
    priority: int = 0
    severity: int = 0
    created: int = 0
    name: str = ""


class Aliased(Document):
    priority: int = 0
    full: str = Field(default="", alias="fn")


class OpenRecord(Document):
    model_config = ConfigDict(extra="allow")
    priority: int = 0


class Customer(Document):
    name: str = ""


class Order(Document):
    total: int = 0
    customer: Link[Customer] | None = None


class Animal(Document):
    kind: str = ""

    class Settings:
        is_root = True


class Dog(Animal):
    tricks: int = 0


@pytest.fixture
async def database():
    async with init(
        Ticket, Aliased, OpenRecord, Animal, Dog, Customer, Order
    ) as database:
        await Ticket.insert_many(
            [
                Ticket(priority=1, severity=2, created=3, name="x"),
                Ticket(priority=1, severity=1, created=1, name="y"),
                Ticket(priority=2, severity=1, created=2, name="z"),
                Ticket(priority=2, severity=2, created=4, name="w"),
            ]
        )
        yield database


def sorts(frame):
    """The keys of every $sort stage of the pipeline, in order."""
    return [
        list(stage["$sort"].items())
        for stage in frame.get_aggregation_pipeline()
        if "$sort" in stage
    ]


async def order(frame):
    return [
        (row["priority"], row["severity"]) for row in await frame.to_list()
    ]


# 3. what is one sort


def test_calls_that_follow_each_other_are_one_sort(database):
    frame = Ticket.find().frame().sort("-created").sort("name")
    assert sorts(frame) == [[("created", -1), ("name", 1)]]


def test_same_field_in_two_calls_is_an_error(database):
    frame = Ticket.find().frame().sort("priority")
    with pytest.raises(QueryError, match="'priority'"):
        frame.sort("priority")


def test_same_field_in_one_call_is_an_error(database):
    with pytest.raises(QueryError, match="'priority'"):
        Ticket.find().frame().sort("priority", "-priority")


def test_error_text_names_both_directions_and_the_way_out(database):
    frame = Ticket.find().frame().sort("priority")
    with pytest.raises(QueryError) as error:
        frame.sort("-priority")
    text = str(error.value)
    assert "ascending" in text
    assert "descending" in text
    assert "clear_sort()" in text
    assert "merge=True" in text


@pytest.mark.parametrize(
    "between",
    [
        lambda f: f.filter(Ticket.priority > 0),
        lambda f: f.limit(3),
        lambda f: f.skip(1),
        lambda f: f.select("priority", "severity"),
        lambda f: f.group_by("priority").agg(n=Sum("severity")),
    ],
)
def test_a_step_between_separates_the_calls(database, between):
    frame = Ticket.find().frame().sort("priority")
    result = between(frame).sort("priority")
    assert len(sorts(result)) == 2
    assert len(sorts(frame)) == 1


async def test_limit_between_sorts_the_rows_again(database):
    frame = Ticket.find().frame().sort("priority").limit(2).sort("-severity")
    rows = [(r["priority"], r["severity"]) for r in await frame.to_list()]
    assert sorted(rows) == [(1, 1), (1, 2)]
    assert rows[0][1] == 2


def test_reading_the_frame_does_not_separate(database):
    frame = Ticket.find().frame().sort("priority")
    assert frame.columns is not None
    frame.get_aggregation_pipeline()
    assert sorts(frame.sort("severity")) == [
        [("priority", 1), ("severity", 1)]
    ]
    assert sorts(frame) == [[("priority", 1)]]


def test_sort_returns_a_new_frame(database):
    frame = Ticket.find().frame()
    assert frame.sort("priority") is not frame
    assert frame.clear_sort() is not frame
    assert sorts(frame) == []


async def test_tail_uses_the_keys_of_the_whole_run(database):
    frame = Ticket.find().frame().sort("priority").sort("severity").tail(1)
    assert [(r["priority"], r["severity"]) for r in await frame.to_list()] == [
        (2, 2)
    ]
    assert sorts(frame)[0] == [("priority", 1), ("severity", 1)]


def test_tail_separates_the_calls(database):
    frame = Ticket.find().frame().sort("priority").tail(2).sort("severity")
    assert len(sorts(frame)) == 4


# 3a. the sort of the find query starts the sort of the Frame


def test_query_sort_is_the_first_call(database):
    frame = Ticket.find().sort("-created").frame().sort("name")
    assert sorts(frame) == [[("created", -1), ("name", 1)]]


def test_query_sort_repeat_is_an_error(database):
    frame = Ticket.find().sort("priority").frame()
    with pytest.raises(QueryError):
        frame.sort("-priority")


def test_query_sort_merge_replaces(database):
    frame = Ticket.find().sort("priority").frame().sort("priority", merge=True)
    assert sorts(frame) == [[("priority", 1)]]


def test_clear_sort_clears_the_sort_of_the_query(database):
    frame = Ticket.find().sort("priority", "severity").frame().clear_sort()
    assert sorts(frame) == []


def test_filter_after_query_sort_makes_two_sorts(database):
    frame = (
        Ticket.find()
        .sort("priority")
        .frame()
        .filter(Ticket.severity > 0)
        .sort("priority")
    )
    assert len(sorts(frame)) == 2


def test_query_with_limit_then_sort_is_a_new_sort(database):
    frame = Ticket.find().sort("priority").limit(3).frame().sort("-priority")
    assert len(sorts(frame)) == 2


def test_query_without_sort_then_sort(database):
    frame = Ticket.find().frame().sort("priority")
    assert sorts(frame) == [[("priority", 1)]]


def test_clear_sort_after_a_limit_changes_nothing(database):
    frame = Ticket.find().sort("priority").limit(3).frame()
    assert sorts(frame.clear_sort()) == [[("priority", 1)]]
    assert sorts(frame) == [[("priority", 1)]]


# 4. merge and clear_sort on the last run


def test_merge_moves_a_field_to_the_end(database):
    frame = Ticket.find().frame().sort("-created", "name")
    merged = frame.sort("created", merge=True)
    assert sorts(merged) == [[("name", 1), ("created", 1)]]
    assert sorts(frame) == [[("created", -1), ("name", 1)]]


def test_merge_adds_a_new_field_at_the_end(database):
    frame = Ticket.find().frame().sort("-created", "name")
    merged = frame.sort("priority", merge=True)
    assert sorts(merged) == [[("created", -1), ("name", 1), ("priority", 1)]]


def test_repeat_inside_a_call_stays_an_error_with_merge(database):
    frame = Ticket.find().frame().sort("priority")
    with pytest.raises(QueryError):
        frame.sort("severity", "severity", merge=True)
    assert sorts(frame) == [[("priority", 1)]]


def test_frame_is_left_as_it_was_after_an_error(database):
    frame = Ticket.find().frame().sort("priority", "-severity")
    before = frame.get_aggregation_pipeline()
    with pytest.raises(QueryError):
        frame.sort("severity")
    with pytest.raises(QueryError):
        frame.sort("zzz")
    assert frame.get_aggregation_pipeline() == before


def test_clear_sort_removes_the_last_run(database):
    frame = Ticket.find().frame().sort("priority", "-severity").clear_sort()
    assert sorts(frame) == []
    assert frame.get_aggregation_pipeline() == []


def test_clear_sort_then_sort_is_exactly_the_new_sort(database):
    frame = (
        Ticket.find()
        .frame()
        .sort("priority", "-severity")
        .clear_sort()
        .sort("-created")
    )
    assert sorts(frame) == [[("created", -1)]]


def test_clear_sort_after_a_filter_changes_nothing(database):
    frame = Ticket.find().frame().sort("priority").filter(Ticket.severity > 0)
    assert sorts(frame.clear_sort()) == [[("priority", 1)]]
    assert sorts(frame) == [[("priority", 1)]]


def test_merge_after_a_step_that_is_not_a_sort_is_a_new_sort(database):
    frame = Ticket.find().frame().sort("priority").filter(Ticket.severity > 0)
    assert len(sorts(frame.sort("priority", merge=True))) == 2


def test_clear_sort_clears_only_the_last_run(database):
    frame = (
        Ticket.find()
        .frame()
        .sort("priority")
        .filter(Ticket.severity > 0)
        .sort("priority")
        .clear_sort()
    )
    assert sorts(frame) == [[("priority", 1)]]


def test_clear_sort_twice_changes_nothing_more(database):
    frame = Ticket.find().frame().sort("priority").clear_sort().clear_sort()
    assert sorts(frame) == []


# 5. the keys of one call


def test_a_key_may_be_a_text_a_pair_or_a_field(database):
    frame = (
        Ticket.find()
        .frame()
        .sort("+priority", ("severity", -1), -Ticket.created)
    )
    assert sorts(frame) == [
        [("priority", 1), ("severity", -1), ("created", -1)]
    ]
    other = (
        Ticket.find()
        .frame()
        .sort(("priority", SortDirection.DESCENDING), Ticket.severity)
    )
    assert sorts(other) == [[("priority", -1), ("severity", 1)]]


def test_a_list_of_keys_is_read_in_order(database):
    frame = (
        Ticket.find().frame().sort(["priority", ("severity", -1)], "created")
    )
    assert sorts(frame) == [
        [("priority", 1), ("severity", -1), ("created", 1)]
    ]


def test_an_empty_list_next_to_a_good_key_adds_nothing(database):
    frame = Ticket.find().frame().sort([], "priority")
    assert sorts(frame) == [[("priority", 1)]]


@pytest.mark.parametrize(
    "args",
    [
        (),
        ([],),
        (None,),
        (["priority", None],),
        ([["priority"]],),
        ("priority", None),
    ],
)
def test_no_key_none_and_nested_lists_are_errors(database, args):
    with pytest.raises(QueryError):
        Ticket.find().frame().sort(*args)


def test_no_keys_text_says_at_least_one_field(database):
    with pytest.raises(QueryError, match="at least one"):
        Ticket.find().frame().sort()


@pytest.mark.parametrize(
    "key",
    [
        ("priority",),
        ("priority", 1, 2),
        ("priority", 5),
        ("priority", "asc"),
        ("priority", True),
        "",
        "-",
        "+",
    ],
)
def test_bad_keys_are_errors(database, key):
    with pytest.raises(QueryError):
        Ticket.find().frame().sort(key)


def test_bad_pair_text_names_the_pair(database):
    with pytest.raises(QueryError, match="a sort tuple is"):
        Ticket.find().frame().sort(("priority", 5))


# 6. names are checked against the columns


def test_unknown_name_is_an_error_with_a_hint(database):
    with pytest.raises(QueryError, match="did you mean 'name'"):
        Ticket.find().frame().sort("nmae")


def test_id_is_refused_and_says_the_stored_name(database):
    with pytest.raises(QueryError, match="_id"):
        Ticket.find().frame().sort("id")


def test_python_name_of_an_alias_is_refused(database):
    with pytest.raises(QueryError, match="fn"):
        Aliased.find().frame().sort("full")


def test_stored_names_work(database):
    assert sorts(Aliased.find().frame().sort("fn")) == [[("fn", 1)]]
    assert sorts(Aliased.find().frame().sort(Aliased.full)) == [[("fn", 1)]]
    assert sorts(Ticket.find().frame().sort("_id")) == [[("_id", 1)]]
    assert sorts(Ticket.find().frame().sort(Ticket.id)) == [[("_id", 1)]]


def test_a_made_column_works_even_with_the_name_id(database):
    frame = Ticket.find().frame().with_columns(id=Ticket.priority)
    assert sorts(frame.sort("id")) == [[("id", 1)]]
    named = Aliased.find().frame().with_columns(full=Aliased.priority)
    assert sorts(named.sort("full")) == [[("full", 1)]]


def test_names_after_a_group_are_its_keys_and_results(database):
    frame = Ticket.find().frame().group_by("priority").agg(n=Sum("severity"))
    assert sorts(frame.sort("n", "priority")) == [[("n", 1), ("priority", 1)]]
    for name in ("id", "_id"):
        grouped = (
            Ticket.find().frame().group_by("priority").agg(n=Sum("severity"))
        )
        with pytest.raises(QueryError):
            grouped.sort(name)


def test_a_column_that_select_dropped_is_refused(database):
    frame = Aliased.find().frame().select("priority")
    with pytest.raises(QueryError):
        frame.sort("fn")


def test_unknown_columns_accept_anything(database):
    frame = OpenRecord.find().frame()
    assert sorts(frame.sort("zzz", "id")) == [[("zzz", 1), ("id", 1)]]
    raw = Ticket.find().frame().raw_stage({"$match": {}})
    assert sorts(raw.sort("zzz")) == [[("zzz", 1)]]


def test_a_model_with_child_models_takes_the_fields_of_its_children(database):
    frame = Animal.find().frame()
    assert sorts(frame.sort("tricks", "kind")) == [
        [("tricks", 1), ("kind", 1)]
    ]


def test_a_model_with_child_models_refuses_id_as_a_model_without_children_does(
    database,
):
    for frame in (Animal.find().frame(), Ticket.find().frame()):
        with pytest.raises(QueryError, match="'_id'") as caught:
            frame.sort("id")
        assert "the field is stored as '_id'" in str(caught.value)
        assert caught.value.beanie_hint == (
            "Write the stored name '_id' or the model field itself, "
            "for example Model.id."
        )


def test_a_model_with_child_models_refuses_id_in_a_group_too(database):
    with pytest.raises(QueryError, match="'_id'"):
        Animal.find().frame().group_by("id")


# a key with a path inside a link


def test_a_key_inside_a_link_opens_it_before_the_sort(database):
    frame = Order.find().frame().sort("total").sort("customer.name")
    pipeline = frame.get_aggregation_pipeline()
    names = [next(iter(stage)) for stage in pipeline]
    assert names.count("$sort") == 1
    assert names.index("$lookup") < names.index("$sort")
    assert sorts(frame) == [[("total", 1), ("customer.name", 1)]]


def test_a_failed_call_does_not_leave_the_link_open(database):
    frame = Order.find().frame().sort("total")
    before = frame.get_aggregation_pipeline()
    with pytest.raises(QueryError):
        frame.sort("customer.name", "zzz")
    assert frame.get_aggregation_pipeline() == before
    assert sorts(frame.sort("customer.name")) == [
        [("total", 1), ("customer.name", 1)]
    ]


# the sort of a find query that names a field by its Python name


def test_query_sort_by_the_python_name_of_an_alias_fails_at_frame(database):
    query = Aliased.find().sort("full")
    with pytest.raises(QueryError, match="fn"):
        query.frame()


def test_query_sort_by_the_stored_name_or_the_field_works(database):
    assert sorts(Aliased.find().sort("fn").frame()) == [[("fn", 1)]]
    assert sorts(Aliased.find().sort(Aliased.full).frame()) == [[("fn", 1)]]


# 7. examples with data


async def test_one_call_sorts_the_rows(database):
    frame = Ticket.find().frame().sort("priority", "-severity")
    assert await order(frame) == [(1, 2), (1, 1), (2, 2), (2, 1)]


async def test_two_calls_sort_the_rows_as_one_sort(database):
    frame = Ticket.find().frame().sort("priority").sort("severity")
    assert await order(frame) == [(1, 1), (1, 2), (2, 1), (2, 2)]


async def test_merge_changes_the_order_of_the_rows(database):
    frame = (
        Ticket.find()
        .frame()
        .sort("priority", "severity")
        .sort("priority", merge=True)
    )
    assert await order(frame) == [(1, 1), (2, 1), (1, 2), (2, 2)]


async def test_a_sort_after_a_limit_orders_the_kept_rows(database):
    frame = Ticket.find().frame().sort("priority").limit(2).sort("-severity")
    assert [r["severity"] for r in await frame.to_list()] == [2, 1]
