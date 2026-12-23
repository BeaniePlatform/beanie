"""A delete queued on a bulk writer takes only the driver arguments that the
queued operation takes; any other one is a `QueryError` with a hint when the
delete is awaited, with the driver error as its cause (docs/odm/delete.md,
"Options")."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, QueryError
from tests.support.database import init

pytestmark = pytest.mark.contract


class Plain(Document):
    number: int = 0


class Gone(Document):
    number: int = 0

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def models():
    async with init(Plain, Gone) as database:
        await Plain(number=1).insert()
        await Gone(number=1).insert()
        yield database


@pytest.mark.parametrize("model", [Plain, Gone])
@pytest.mark.parametrize("one", [False, True])
async def test_an_unknown_argument_is_wrapped_when_the_delete_is_awaited(
    models, model, one
):
    # no closed list of names: the driver refuses the name when the
    # operation is made, and it comes out as a QueryError
    async with BulkWriter() as bw:
        find = model.find_one if one else model.find
        with pytest.raises(QueryError, match="'comment'") as caught:
            await find(model.number == 1).delete(bulk_writer=bw, comment="x")
    assert isinstance(caught.value, BeanieError)
    assert isinstance(caught.value.__cause__, TypeError)
    assert "comment" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("model", [Plain, Gone])
async def test_the_arguments_a_queued_delete_takes_are_accepted(models, model):
    async with BulkWriter() as bw:
        await model.find(model.number == 1).delete(
            bulk_writer=bw, collation={"locale": "en"}
        )
    assert await model.find(model.number == 1).count() == 0


async def test_without_a_writer_the_option_still_works(models):
    result = await Plain.find(Plain.number == 1).delete(comment="x")
    assert result.deleted_count == 1


@pytest.mark.parametrize("model", [Plain, Gone])
async def test_the_hint_argument_is_accepted_too(models, model):
    async with BulkWriter() as bw:
        await model.find(model.number == 1).delete(bulk_writer=bw, hint="_id_")
    assert await model.find(model.number == 1).count() == 0
