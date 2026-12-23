"""docs/odm/query-options.md: what the page says about the refusals, as the
code does it (BEANI-1976). The pairs of the table of neutral options are
proven on a real server by the matrix of the options."""

import re
from typing import Any

import pytest

from beanie import Document
from beanie._odm.queries.find.base import WRITE_REFUSALS
from beanie.exceptions import QueryError
from beanie.operators import Set
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "query-options.md"


class QoProduct(Document):
    name: str
    price: float

    class Settings:
        name = "doc_qo_product"


@pytest.fixture
async def products(fresh: Any) -> None:
    await fresh(QoProduct)
    await QoProduct.insert_many(
        [QoProduct(name=f"p{i}", price=float(i)) for i in range(5)]
    )


def section(heading: str) -> str:
    text = PAGE.read_text(encoding="utf8")
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def test_every_option_a_write_refuses_is_in_the_table_of_the_page() -> None:
    table = section("## Options a write refuses")
    for refusal in WRITE_REFUSALS:
        assert f"`{refusal.option}`" in table, refusal.option
    assert "a search stage" in table


def test_the_table_of_the_page_has_no_option_that_a_write_accepts() -> None:
    table = section("## Options a write refuses")
    named = set(re.findall(r"^\| `(\w+)`", table, flags=re.MULTILINE))
    assert named == {refusal.option for refusal in WRITE_REFUSALS}


async def test_the_example_of_the_page_refuses_ignore_cache_in_a_write(
    products: None,
) -> None:
    query = QoProduct.find(QoProduct.price > 3, ignore_cache=True)
    with pytest.raises(QueryError) as error:
        query.update(Set({QoProduct.price: 4}))
    assert str(error.value) == (
        "update() does not take ignore_cache from the query: a write does "
        "not read the query cache."
    )
    assert error.value.beanie_hint
    assert await QoProduct.find(QoProduct.price == 4).count() == 1


async def test_the_page_says_what_distinct_says_about_a_wrong_filter(
    products: None,
) -> None:
    with pytest.raises(QueryError) as error:
        await QoProduct.distinct("name", filter=["a"])
    assert str(error.value) == (
        "distinct filter must be a mapping or a Beanie expression, got list"
    )
    assert "distinct filter must be a mapping" in PAGE.read_text(
        encoding="utf8"
    )


def test_the_page_counts_its_neutral_pairs() -> None:
    table = section("## Options that the answer does not depend on")
    rows = re.findall(r"^\| `[\w.]+` \| `\w+` \|", table, flags=re.MULTILINE)
    after = table.split("`paginate.after`", 1)[1]
    exceptions = after.split("except ", 1)[1].split(": there", 1)[0]
    kept = len(re.findall(r"`[\w.]+` with `\w+`", exceptions)) + len(
        re.findall(r"`\w+` with `\w+` and `(\w+)`", exceptions)
    )
    assert f"The table has {len(rows)} pairs" in table
    assert (
        f"give {len(rows) - kept} more, so {2 * len(rows) - kept} pairs"
        in table
    )


def test_the_page_says_that_paginate_takes_the_last_call() -> None:
    text = PAGE.read_text(encoding="utf8")
    assert "last call wins" in text
    assert "`skip().limit().skip()`" in text
    # BEANI-1992 (decision 680): the page window replaces them, nothing is refused
    assert "with `paginate(after=)`" not in text
    assert "refuses a query that has `skip` or `limit`" not in text


async def test_the_example_of_the_free_driver_names_gives_a_query_error(
    products: None,
) -> None:
    with pytest.raises(QueryError) as error:
        await QoProduct.find(QoProduct.price > 3, foo=1).to_list()
    assert "the driver does not take the argument 'foo' of find()" in str(
        error.value
    )
    assert isinstance(error.value.__cause__, TypeError)
    page = section("## Driver arguments have free names")
    assert "the driver does not take the argument 'foo' of find()" in page
