"""`response_type` takes a member of `UpdateResponse` or its text; anything
else is a Beanie error raised before a request is sent (docs/odm/update.md,
"Change one document")."""

import pytest

from beanie import Document
from beanie.bulk import WriterResult
from beanie.exceptions import BeanieError
from beanie.queries import UpdateResponse
from tests.support.database import init

pytestmark = pytest.mark.contract


class Counter(Document):
    name: str
    value: int


@pytest.fixture
async def counter():
    async with init(Counter) as database:
        await Counter(name="a", value=1).insert()
        yield database


TEXTS = ["UPDATE_RESULT", "OLD_DOCUMENT", "NEW_DOCUMENT"]
WRONG = ["old", "old_document", "Old_Document", "", 3, object(), 1.5, b"OLD"]


def _entry(kind, response_type):
    """Build the update query through one of the three entry points."""
    change = {"$set": {Counter.value: 2}}
    query = Counter.find_one(Counter.name == "a")
    if kind == "update":
        return query.update(change, response_type=response_type)
    if kind == "update_one":
        return query.update_one(change, response_type=response_type)
    return query.upsert(
        change,
        on_insert=Counter(name="a", value=99),
        response_type=response_type,
    )


KINDS = ["update", "update_one", "upsert"]


def _check_answer(member, answer):
    if member is UpdateResponse.UPDATE_RESULT:
        assert isinstance(answer, WriterResult)
        assert answer.matched_count == 1
    elif member is UpdateResponse.OLD_DOCUMENT:
        assert isinstance(answer, Counter)
        assert answer.value == 1
    else:
        assert isinstance(answer, Counter)
        assert answer.value == 2


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("text", TEXTS)
async def test_a_text_gives_what_its_member_gives(counter, kind, text):
    member = UpdateResponse(text)
    answer = await _entry(kind, text)
    _check_answer(member, answer)
    stored = await Counter.find_one(Counter.name == "a")
    assert stored is not None
    assert stored.value == 2


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("member", list(UpdateResponse))
async def test_a_member_works(counter, kind, member):
    answer = await _entry(kind, member)
    _check_answer(member, answer)
    stored = await Counter.find_one(Counter.name == "a")
    assert stored is not None
    assert stored.value == 2


@pytest.mark.parametrize("kind", KINDS)
async def test_none_gives_the_default_answer(counter, kind):
    answer = await _entry(kind, None)
    assert isinstance(answer, WriterResult)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "wrong",
    WRONG,
    # a plain object has an address in its repr that differs in every process
    ids=[
        "plain-object" if type(value) is object else repr(value)
        for value in WRONG
    ],
)
async def test_a_wrong_value_is_an_error_before_any_request(
    counter, kind, wrong
):
    with pytest.raises(BeanieError, match="response_type"):
        _entry(kind, wrong)
    stored = await Counter.find_one(Counter.name == "a")
    assert stored is not None
    assert stored.value == 1
    assert await Counter.find_all().count() == 1
