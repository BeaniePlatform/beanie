"""`update()` on a find query, `update_many`, `update_all`, `update_one` and
the method forms `set`, `inc`, `current_date` (docs/odm/update.md, "Change many
documents"): the documents it changes, the update as it is sent, the session
and the driver names."""

import datetime as dt

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import QueryError, UpdateError
from beanie.operators import Max, Set
from beanie.queries import UpdateMany, UpdateOne, UpdateResponse
from tests.support.database import init
from tests.support.discard import discard

pytestmark = pytest.mark.feature


class Sent(monitoring.CommandListener):
    """The write commands of the running test (a real driver listener)."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.writes: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in {
            "update",
            "findAndModify",
        }:
            self.writes.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


sent = Sent()
monitoring.register(sent)


class Sample(Document):
    number: int
    integer: int
    mark: str | None = None
    stamp: dt.datetime | None = None


@pytest.fixture
async def database():
    async with init(Sample) as database:
        sent.database = database.name
        sent.writes.clear()
        for number in range(10):
            await Sample(
                number=number,
                integer=number,
                mark="x" if number % 3 == 0 else None,
            ).insert()
        yield database


async def test_update_many_changes_every_match_of_the_chained_filters(
    database,
):
    await (
        Sample.find_many(Sample.number > 4)
        .find_many(Sample.mark == None)
        .update(Set({Sample.number: 100}))
    )

    result = await Sample.find_many(Sample.number == 100).to_list()
    assert sorted(sample.integer for sample in result) == [5, 7, 8]


async def test_update_many_is_the_same_as_update(database):
    await (
        Sample.find_many(Sample.number > 4)
        .find_many(Sample.mark == None)
        .update_many(Set({Sample.number: 100}))
    )

    result = await Sample.find_many(Sample.number == 100).to_list()
    assert sorted(sample.integer for sample in result) == [5, 7, 8]


async def test_update_all_changes_every_document(database):
    await Sample.update_all(Set({Sample.integer: 100}))
    assert {s.integer for s in await Sample.find_all().to_list()} == {100}

    await Sample.find_all().update(Set({Sample.integer: 101}))
    assert {s.integer for s in await Sample.find_all().to_list()} == {101}


async def test_update_one_is_the_same_as_update_of_find_one(database):
    await Sample.find_one(Sample.integer == 1).update(
        Set({Sample.integer: 100})
    )
    result = await Sample.find_many(Sample.integer == 100).to_list()
    assert [sample.number for sample in result] == [1]

    await Sample.find_one(Sample.integer == 2).update_one(
        Set({Sample.integer: 101})
    )
    result = await Sample.find_many(Sample.integer == 101).to_list()
    assert [sample.number for sample in result] == [2]


async def test_the_answer_of_a_query_update_counts_the_rows(database):
    query = Sample.find(Sample.number > 5)

    first = await query.update(Set({Sample.integer: 0}))
    second = await query.update(Set({Sample.integer: 0}))
    nothing = await Sample.find(Sample.number == 99).update(
        Set({Sample.integer: 1})
    )

    assert (first.matched_count, first.modified_count) == (4, 4)
    assert first.upserted_id is None
    assert (second.matched_count, second.modified_count) == (4, 0)
    assert (nothing.matched_count, nothing.modified_count) == (0, 0)


async def test_a_query_update_is_one_command_with_the_filter_of_the_query(
    database,
):
    await Sample.find(Sample.number > 5).update(Set({Sample.integer: 0}))

    (command,) = sent.writes
    assert command["updates"] == [
        {
            "q": {"number": {"$gt": 5}},
            "u": {"$set": {"integer": 0}},
            "multi": True,
            "upsert": False,
        }
    ]


async def test_find_one_update_is_one_command_for_one_document(database):
    await Sample.find_one(Sample.number == 1).update(Set({Sample.integer: 0}))

    (command,) = sent.writes
    assert command["updates"][0]["multi"] is False
    assert command["updates"][0]["q"] == {"number": 1}


async def test_the_options_of_the_write_call_go_to_the_write_only(database):
    await (
        Sample.find(Sample.number > 5)
        .limit(2)
        .update(Set({Sample.integer: 0}), comment="w1")
    )

    assert [w["comment"] for w in sent.writes if "comment" in w] == ["w1"]


async def test_method_forms_set_inc_and_current_date(database):
    query = Sample.find(Sample.number == 1)
    await query.set({Sample.integer: 5})
    await query.inc({Sample.integer: 1})
    await query.current_date({Sample.stamp: True})

    stored = await Sample.find_one(Sample.number == 1)
    assert stored.integer == 6
    assert isinstance(stored.stamp, dt.datetime)


def test_the_method_forms_are_update_queries_of_the_same_kind(database):
    many = discard(Sample.find(Sample.number == 1).set({Sample.integer: 1}))
    one = discard(Sample.find_one(Sample.number == 1).inc({Sample.integer: 1}))
    chained = discard(Sample.find_many().update(Set({Sample.integer: 1})))

    assert isinstance(many, UpdateMany)
    assert isinstance(one, UpdateOne)
    assert isinstance(chained, UpdateMany)


async def test_the_method_forms_keep_the_session_and_add_to_the_update(
    database,
):
    async with database.client.start_session() as session:
        for method, expected in [
            (
                "set",
                {"$max": {"integer": 10}, "$set": {"integer": 100}},
            ),
            (
                "inc",
                {"$max": {"integer": 10}, "$inc": {"integer": 100}},
            ),
        ]:
            alone = discard(
                getattr(Sample.find_many(Sample.number == 1), method)(
                    {Sample.integer: 100}, session=session
                )
            )
            assert alone.session == session
            chained = discard(
                getattr(
                    Sample.find_many(Sample.number == 1).update(
                        Max({Sample.integer: 10})
                    ),
                    method,
                )({Sample.integer: 100})
            )
            assert chained.update_query == expected
        stamped = discard(
            Sample.find_many(Sample.number == 1).current_date(
                {Sample.stamp: "timestamp"}, session=session
            )
        )
        assert stamped.session == session
        assert stamped.update_query == {"$currentDate": {"stamp": "timestamp"}}


async def test_a_query_update_keeps_the_session_in_every_form(database):
    async with database.client.start_session() as session:
        base = Sample.find_many(Sample.number > 4)
        forms = [
            base.update(Set({Sample.number: 100})).set_session(session),
            base.update(Set({Sample.number: 100}), session=session),
            base.find_many(Sample.mark == None, session=session).update(
                Set({Sample.number: 100})
            ),
        ]
        for query in forms:
            assert discard(query).session == session
        result = (
            await Sample.find_many(Sample.number > 4)
            .find_many(
                Sample.mark == None,
                session=session,
            )
            .update(Set({Sample.number: 100}))
        )
        assert result.modified_count == 3


async def test_a_driver_hint_is_accepted_by_update_many_and_update_one(
    database,
):
    await Sample.find_many(Sample.number > 4).update(
        Set({Sample.number: 100}), hint="_id_"
    )
    await Sample.find_one(Sample.number == 1).update(
        Set({Sample.number: 100}), hint="_id_"
    )

    assert await Sample.find(Sample.number == 100).count() == 6


async def test_an_unknown_driver_name_is_a_query_error_at_the_await(
    database,
):
    query = Sample.find_many(Sample.number > 4).update(
        Set({Sample.number: 100}), wrong="integer_1"
    )
    with pytest.raises(QueryError, match="'wrong'") as caught:
        await query
    assert isinstance(caught.value.__cause__, TypeError)
    assert await Sample.find(Sample.number == 100).count() == 0


async def test_old_document_comes_back_from_update_one(database):
    result = await Sample.find_one(Sample.integer == 1).update_one(
        Set({Sample.integer: 100}),
        response_type=UpdateResponse.OLD_DOCUMENT,
    )

    assert isinstance(result, Sample)
    assert result.integer == 1
    assert await Sample.find_many(Sample.integer == 100).count() == 1


def test_a_body_that_is_no_update_is_refused_at_the_call(database):
    with pytest.raises(UpdateError):
        Sample.find_many(Sample.integer == 1).update(40)
