"""docs/odm/atomicity.md, the sentence about `project()` on a write with a
link criterion (BEANI-2362: Q-F33). It is run on a real server first and then
looked up in the page."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.operators import Set
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "atomicity.md"
MULTI_DOC_PAGE = REPOSITORY / "docs" / "odm" / "multi-doc-atomicity.md"

PROJECT_SENTENCE = (
    "`project()` with another model is refused, as for any write "
    "(`QueryError`, code `query_option_refused`); `project()` with the class "
    "of the query itself is accepted."
)


class Owner(Document):
    city: str

    class Settings:
        name = "doc_atomicity_sentences_owner"


class Order(Document):
    status: str
    owner: Link[Owner]

    class Settings:
        name = "doc_atomicity_sentences_order"


class OrderSlim(BaseModel):
    status: str


def text(page: Any = PAGE) -> str:
    return " ".join(page.read_text(encoding="utf8").split())


async def test_project_on_a_write_with_a_link_criterion(fresh: Any):
    await fresh(Owner, Order)
    oslo = await Owner(city="Oslo").insert()
    await Order(status="new", owner=oslo).insert()
    query = Order.find(Order.owner.city == "Oslo")
    for refused in (
        query.project(OrderSlim),
        Order.find(Order.owner.city == "Oslo", projection_model=OrderSlim),
    ):
        with pytest.raises(QueryError) as error:
            refused.update(Set({Order.status: "sent"}))
        assert error.value.beanie_code == "query_option_refused"
    result = await query.project(Order).update(Set({Order.status: "sent"}))
    assert result.modified_count == 1
    assert (await Order.find_one()).status == "sent"
    assert "does not narrow the rows" not in text(MULTI_DOC_PAGE)
    assert PROJECT_SENTENCE in text(MULTI_DOC_PAGE)


def test_revision_section_does_not_repeat_exception_name() -> None:
    page = text()
    assert "(also named `RevisionConflictError`)" not in page
    assert (
        "The second save raises `RevisionConflictError` instead of "
        "overwriting the first one."
    ) in page
