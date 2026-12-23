"""A Frame refuses a field of a model that is not its own, in every step that
takes a field (docs/frame/errors.md "Names")."""

import copy
import datetime
from typing import Any

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Sale(Document):
    title: str = ""
    amount: int = 0
    when: datetime.datetime | None = None


class Refund(Document):
    title: str = ""
    amount: int = 0
    when: datetime.datetime | None = None


class Voucher(Document):
    reason: str = ""
    value: int = 0


class Shop(Document):
    name: str = ""
    kind: str = ""

    class Settings:
        is_root = True


class BigShop(Shop):
    floors: int = 1


class Receipt(Document):
    code: str = ""
    shop: Link[Shop] | None = None


@pytest.fixture
async def database():
    async with init(Sale, Refund, Voucher, Shop, BigShop, Receipt) as database:
        yield database


def refuses(call):
    with pytest.raises(QueryError, match="belongs to"):
        call()


def test_a_field_of_the_own_model_is_accepted(database):
    assert (Frame(Sale).select(Sale.title)).get_aggregation_pipeline() == [
        {"$project": {"title": 1}}
    ]


def test_a_field_of_a_child_class_is_accepted_on_the_parent_frame(database):
    assert (Frame(Shop).select(BigShop.floors)).get_aggregation_pipeline() == [
        {"$project": {"floors": 1}}
    ]


def test_a_field_of_the_parent_is_accepted_on_the_child_frame(database):
    assert (Frame(BigShop).select(Shop.name)).get_aggregation_pipeline() == [
        {"$match": {"_class_id": {"$in": ["Shop.BigShop"]}}},
        {"$project": {"name": 1}},
    ]


def test_the_hint_names_both_models(database):
    with pytest.raises(QueryError, match=r"Refund.*Sale|Sale.*Refund"):
        Frame(Sale).select(Refund.title)


CALLS = {
    "select": lambda: Frame(Sale).select(Refund.title),
    "select_keyword": lambda: Frame(Sale).select(x=Refund.title),
    "filter": lambda: Frame(Sale).filter(Refund.amount > 1),
    "sort": lambda: Frame(Sale).sort(Refund.amount),
    "group_by": lambda: Frame(Sale).group_by(Refund.title),
    "agg": lambda: Frame(Sale).group_by("title").agg(n=agg.Sum(Refund.amount)),
    "with_columns": lambda: Frame(Sale).with_columns(x=Refund.amount),
    "unpivot": lambda: Frame(Sale).unpivot([Refund.amount]),
    "densify": lambda: Frame(Sale).densify(Refund.amount, step=1),
    "time_bucket": lambda: Frame(Sale).time_bucket(Refund.when, unit="day"),
}


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS.keys())
def test_a_field_of_an_unrelated_model_is_refused(database, call):
    refuses(call)


def test_a_field_of_a_model_brought_by_lookup_is_accepted(database):
    frame = Frame(Sale).lookup(Voucher, left_on="title", right_on="reason")
    assert (frame.select(Voucher.reason)).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Voucher",
                "localField": "title",
                "foreignField": "reason",
                "as": "voucher",
            }
        },
        {"$project": {"reason": 1}},
    ]


def test_a_field_of_a_model_brought_by_join_is_accepted(database):
    frame = Frame(Sale).join(Voucher, left_on="title", right_on="reason")
    assert (frame.select(Voucher.reason)).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Voucher",
                "localField": "title",
                "foreignField": "reason",
                "as": "voucher",
            }
        },
        {"$unwind": {"path": "$voucher", "preserveNullAndEmptyArrays": False}},
        {"$project": {"reason": 1}},
    ]


def test_a_field_of_the_other_model_after_concat_of_a_class_is_accepted(
    database,
):
    assert (
        Frame(Sale).concat(Refund).select(Refund.title)
    ).get_aggregation_pipeline() == [
        {"$unionWith": "Refund"},
        {"$project": {"title": 1}},
    ]


def test_a_field_of_the_other_model_after_union_of_a_class_is_accepted(
    database,
):
    assert (
        Frame(Sale).union(Refund).select(Refund.title)
    ).get_aggregation_pipeline() == [
        {"$unionWith": "Refund"},
        {"$project": {"title": 1}},
    ]


def test_a_field_of_the_models_of_a_concat_frame_is_accepted(database):
    assert (
        Frame(Sale).concat(Frame(Refund)).select(Refund.title)
    ).get_aggregation_pipeline() == [
        {"$unionWith": "Refund"},
        {"$project": {"title": 1}},
    ]


def test_the_frame_before_the_concat_still_refuses(database):
    before = Frame(Sale)
    assert (before.concat(Refund)).get_aggregation_pipeline() == [
        {"$unionWith": "Refund"}
    ]
    refuses(lambda: before.select(Refund.title))


def test_a_nested_field_of_a_link_keeps_its_owner(database):
    link: Any = Receipt.shop  # typed as a Link, it is a field at run time
    assert (Frame(Receipt).select(link.name)).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Shop",
                "localField": "shop.$id",
                "foreignField": "_id",
                "as": "_link_shop",
            }
        },
        {
            "$unwind": {
                "path": "$_link_shop",
                "preserveNullAndEmptyArrays": True,
            }
        },
        {
            "$addFields": {
                "shop": {
                    "$cond": {
                        "if": {"$ifNull": ["$_link_shop", False]},
                        "then": "$_link_shop",
                        "else": "$shop",
                    }
                }
            }
        },
        {"$project": {"_link_shop": 0}},
        {"$project": {"shop.name": 1}},
    ]
    refuses(lambda: Frame(Sale).select(link.name))


def test_a_text_that_is_the_name_of_the_other_models_field_is_accepted(
    database,
):
    assert (Frame(Sale).select("title")).get_aggregation_pipeline() == [
        {"$project": {"title": 1}}
    ]


def test_find_is_not_checked(database):
    assert Sale.find(Refund.title == "x").get_filter_query() == {"title": "x"}


def test_a_field_survives_a_deepcopy(database):
    field = copy.deepcopy(Sale.title)
    assert (Frame(Sale).select(field)).get_aggregation_pipeline() == [
        {"$project": {"title": 1}}
    ]
    refuses(lambda: Frame(Refund).select(field))


def test_join_takes_the_field_of_the_joined_class_as_right_on(database):
    assert (
        Frame(Sale).join(Refund, left_on=Sale.title, right_on=Refund.title)
    ).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Refund",
                "localField": "title",
                "foreignField": "title",
                "as": "refund",
            }
        },
        {"$unwind": {"path": "$refund", "preserveNullAndEmptyArrays": False}},
    ]


def test_lookup_takes_the_field_of_the_joined_class_as_right_on(database):
    assert (
        Frame(Sale).lookup(Refund, left_on=Sale.title, right_on=Refund.title)
    ).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Refund",
                "localField": "title",
                "foreignField": "title",
                "as": "refund",
            }
        }
    ]


def test_the_same_list_twice_in_the_arguments_is_checked(database):
    refuses(lambda: Frame(Sale).select([Refund.title], [Refund.title]))


def test_a_list_that_holds_itself_is_checked(database):
    wrong: list[Any] = [Refund.title]
    wrong.append(wrong)
    refuses(lambda: Frame(Sale).select(wrong))


def test_a_list_that_holds_itself_in_a_filter_is_refused(database):
    cyclic: list[Any] = [Sale.title]
    cyclic.append(cyclic)
    with pytest.raises(QueryError) as caught:
        Frame(Sale).filter({"title": {"$in": cyclic}})
    assert str(caught.value) == (
        "a value that holds itself cannot be sent to the database"
    )
    assert caught.value.beanie_hint


def test_a_class_given_to_a_step_that_does_not_join_brings_nothing(database):
    refuses(lambda: Frame(Sale).select(Refund.title, Refund))
