"""`delete()`, `delete_many`, `delete_one` and `delete_all` of a find query
(docs/odm/delete.md): the documents it removes, the result, the session and the
driver names."""

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import DeleteMany
from tests.support.database import init
from tests.support.discard import discard

pytestmark = pytest.mark.feature


class Sent(monitoring.CommandListener):
    """The delete commands of the running test (a real driver listener)."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.deletes: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "delete"
        ):
            self.deletes.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


sent = Sent()
monitoring.register(sent)


class Sample(Document):
    number: int
    mark: str | None = None


@pytest.fixture
async def database():
    async with init(Sample) as database:
        sent.database = database.name
        sent.deletes.clear()
        for number in range(10):
            await Sample(
                number=number, mark="x" if number % 3 == 0 else None
            ).insert()
        yield database


def selection():
    return Sample.find_many(Sample.number > 1).find_many(Sample.mark == None)


async def test_delete_many_removes_every_match_of_the_chained_filters(
    database,
):
    matching = await selection().count()

    result = await selection().delete()

    assert result.deleted_count == matching == 5
    assert await Sample.count() == 10 - matching
    assert isinstance(discard(selection().delete_many()), DeleteMany)


async def test_delete_all_removes_every_document(database):
    result = await Sample.delete_all()

    assert result.deleted_count == 10
    assert await Sample.count() == 0


async def test_delete_one_removes_the_first_match_only(database):
    query = Sample.find_one(Sample.number > 1).find_one(Sample.mark == None)

    first = await query.delete()
    second = await query.delete_one()

    assert (first.deleted_count, second.deleted_count) == (1, 1)
    assert await Sample.count() == 8


async def test_delete_many_with_a_session(database):
    async with database.client.start_session() as session:
        with_kwarg = discard(selection().delete(session=session))
        assert with_kwarg.session == session

        via_set_session = discard(
            selection().delete().set_session(session=session)
        )
        assert via_set_session.session == session

        result = await via_set_session

    assert result.deleted_count == 5


async def test_a_driver_hint_is_accepted_by_delete_and_find_one_delete(
    database,
):
    many = await Sample.find_many(Sample.number > 4).delete(hint="_id_")
    one = await Sample.find_one(Sample.number >= 0).delete(hint="_id_")

    assert many.deleted_count == 5
    assert one.deleted_count == 1


async def test_an_unknown_driver_name_is_a_query_error_at_the_await(database):
    query = Sample.find_many(Sample.number > 4).delete(wrong="integer_1")

    with pytest.raises(QueryError, match="'wrong'") as caught:
        await query

    assert isinstance(caught.value.__cause__, TypeError)
    assert await Sample.count() == 10


async def test_delete_many_is_one_command(database):
    await Sample.find(Sample.mark == None).delete()

    (command,) = sent.deletes
    assert command["deletes"][0]["limit"] == 0
    assert command["deletes"][0]["q"] == {"mark": None}
