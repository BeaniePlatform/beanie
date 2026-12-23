"""Field-name contract table in `docs/odm/find.md`: every `(method, key)` cell
is executed against real MongoDB so the table cannot drift from runtime
behavior.

Covers methods (`find`, `find_one`, `distinct`, `sort`, `Frame`, `sum`) across
an aliased Python field name (`price`, stored as `pr`), `id` (stored as `_id`),
the stored names (`pr`, `_id`), and an unknown field name (`zzz`).
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = (REPOSITORY / "docs" / "odm" / "find.md").read_text(encoding="utf-8")
HEADING = "### Which name to write: the Python name or the stored name"
KEYS = ("price", "id", "pr", "_id", "zzz")
METHODS = ("find", "find_one", "distinct", "sort", "Frame", "sum")
STORED = {"price": "pr", "id": "_id"}


def _section() -> str:
    assert HEADING in PAGE, f"Missing section {HEADING!r} in docs/odm/find.md"
    return PAGE.split(HEADING, 1)[1].split("\n#", 1)[0]


def _parse_table() -> tuple[tuple[str, ...], dict[str, dict[str, str]]]:
    """Parse header keys and `method -> key -> cell` from docs/odm/find.md."""
    table_lines = [
        line.strip()
        for line in _section().splitlines()
        if line.startswith("|")
    ]
    assert len(table_lines) >= 3, (
        "Field-name contract table is missing or empty"
    )
    header = tuple(
        cell.strip().strip("`")
        for cell in table_lines[0].strip("|").split("|")
    )
    assert header[0] == "Method"
    columns = header[1:]
    rows: dict[str, dict[str, str]] = {}
    for line in table_lines[2:]:
        cells = [
            cell.strip().strip("`") for cell in line.strip("|").split("|")
        ]
        method = cells[0]
        assert method not in rows, f"Duplicate table row for method {method!r}"
        rows[method] = dict(zip(columns, cells[1:], strict=True))
    return columns, rows


class CatalogItem(Document):
    price: int = Field(alias="pr")


class NumberedCatalogItem(Document):
    id: int
    price: int = Field(alias="pr")


@pytest.fixture
async def seeded() -> AsyncIterator[list[Any]]:
    async with init(CatalogItem, NumberedCatalogItem):
        ids = [
            (await CatalogItem(price=value).insert()).id for value in (3, 1, 2)
        ]
        for ident, value in ((10, 3), (20, 1), (30, 2)):
            await NumberedCatalogItem(id=ident, price=value).insert()
        yield ids


async def _run(method: str, key: str, ids: list[Any]) -> Any:
    if method == "find":
        value = ids[0] if key in ("id", "_id") else 3
        return await CatalogItem.find({key: value}).count()
    if method == "find_one":
        value = ids[0] if key in ("id", "_id") else 3
        found = await CatalogItem.find_one({key: value})
        return found.price if found is not None else None
    if method == "distinct":
        return await CatalogItem.find_all().distinct(key)
    if method == "sort":
        docs = await CatalogItem.find_all().sort(key).to_list()
        return [doc.price for doc in docs]
    if method == "Frame":
        return await Frame(CatalogItem).select(key).to_list()
    if method == "sum":
        return await NumberedCatalogItem.find_all().sum(key)
    raise AssertionError(f"Unexpected method: {method!r}")


async def _classify(
    method: str, key: str, ids: list[Any]
) -> tuple[str, str | None, str | None]:
    """Execute `(method, key)` and return `(contract_label, message, hint)`."""
    try:
        got = await _run(method, key, ids)
    except QueryError as error:
        return "refused", str(error), error.beanie_hint
    stored = STORED.get(key)
    if stored is not None:
        stored_result = await _run(method, stored, ids)
        unknown_result = await _run(method, "zzz", ids)
        if got == stored_result and got != unknown_result:
            return "translated", None, None
    return "as written", None, None


def test_table_has_exact_expected_methods_and_columns() -> None:
    columns, rows = _parse_table()
    assert columns == KEYS
    assert tuple(rows) == METHODS


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("key", KEYS)
async def test_every_cell_matches_actual_mongodb_behavior(
    seeded: list[Any], method: str, key: str
) -> None:
    _, rows = _parse_table()
    actual, message, hint = await _classify(method, key, seeded)
    assert actual == rows[method][key], (method, key)
    if actual == "refused":
        assert message, f"Refusal for ({method!r}, {key!r}) must have text"
        assert key in message, (
            f"Refusal text for ({method!r}, {key!r}) must name {key!r}: "
            f"{message!r}"
        )
        assert hint, f"Refusal for ({method!r}, {key!r}) must include a hint"
        if key in STORED:
            assert STORED[key] in hint, (
                f"Hint for ({method!r}, {key!r}) must name stored field "
                f"{STORED[key]!r}: {hint!r}"
            )


@pytest.mark.parametrize("key", KEYS)
async def test_frame_filter_and_sort_match_frame_contract(
    seeded: list[Any], key: str
) -> None:
    _, rows = _parse_table()
    expected = rows["Frame"][key]
    value = seeded[0] if key in ("id", "_id") else 3

    if expected == "refused":
        for op_name, call in (
            (
                "filter",
                lambda: Frame(CatalogItem).filter({key: value}).to_list(),
            ),
            (
                "sort",
                lambda: Frame(CatalogItem).sort(key).to_list(),
            ),
        ):
            with pytest.raises(QueryError) as caught:
                await call()
            error_text = str(caught.value)
            assert error_text
            assert key in error_text, (
                f"Frame.{op_name}({key!r}) error text must name {key!r}: "
                f"{error_text!r}"
            )
            assert caught.value.beanie_hint, (
                f"Frame.{op_name}({key!r}) refusal must include a hint"
            )
            if key in STORED:
                assert STORED[key] in caught.value.beanie_hint
    else:
        assert expected == "as written"
        filtered = await Frame(CatalogItem).filter({key: value}).to_list()
        assert len(filtered) == 1
        assert filtered[0]["pr"] == 3
        assert filtered[0]["_id"] == seeded[0]

        sorted_rows = await Frame(CatalogItem).sort(key).to_list()
        if key == "pr":
            assert [row["pr"] for row in sorted_rows] == [1, 2, 3]
        else:
            assert key == "_id"
            assert [row["_id"] for row in sorted_rows] == sorted(seeded)


async def test_dict_update_writes_keys_as_written(seeded: list[Any]) -> None:
    await CatalogItem.find_all().update({"$set": {"price": 6}})
    raw = await CatalogItem.beanie_model.pymongo_collection().find_one()
    assert raw is not None
    assert raw["price"] == 6
    assert raw["pr"] in (1, 2, 3)


def test_page_explains_dict_keys_not_checked_and_field_refs() -> None:
    section = _section()
    assert (
        "A dict filter uses stored names. "
        "Mongo does not refuse an unknown name, and Beanie does not either."
    ) in section
    assert "not checked" in section
    assert "Model.price == 5" in section


async def test_field_reference_uses_stored_name_everywhere(
    seeded: list[Any],
) -> None:
    assert await CatalogItem.find(CatalogItem.price == 3).count() == 1
    found = await CatalogItem.find_one(CatalogItem.price == 3)
    assert found is not None
    assert found.price == 3
    sorted_prices = [
        doc.price
        for doc in await CatalogItem.find_all()
        .sort(CatalogItem.price)
        .to_list()
    ]
    assert sorted_prices == [1, 2, 3]
    assert sorted(
        await CatalogItem.find_all().distinct(CatalogItem.price)
    ) == [
        1,
        2,
        3,
    ]
    frame_rows = await Frame(CatalogItem).select(CatalogItem.price).to_list()
    assert sorted(row["pr"] for row in frame_rows) == [1, 2, 3]
    assert (
        await NumberedCatalogItem.find_all().sum(NumberedCatalogItem.price)
        == 6
    )


NOTHING: dict[str, Any] = {
    "find": 0,
    "find_one": None,
    "distinct": [],
    "sum": 0,
}


@pytest.mark.parametrize(
    "method, key",
    [
        ("find", "price"),
        ("find", "id"),
        ("find", "zzz"),
        ("find_one", "price"),
        ("find_one", "id"),
        ("find_one", "zzz"),
        ("distinct", "zzz"),
        ("sum", "zzz"),
    ],
)
async def test_as_written_on_missing_field_finds_nothing(
    seeded: list[Any], method: str, key: str
) -> None:
    _, rows = _parse_table()
    assert rows[method][key] == "as written"
    assert await _run(method, key, seeded) == NOTHING[method]


@pytest.mark.parametrize("method", ["find", "find_one", "distinct", "sum"])
@pytest.mark.parametrize("key", ["pr", "_id"])
async def test_stored_names_find_the_data(
    seeded: list[Any], method: str, key: str
) -> None:
    assert await _run(method, key, seeded) != NOTHING[method]


@pytest.mark.parametrize(
    "name, expected_price, expected_id",
    [
        ("min", 1, 10),
        ("max", 3, 30),
        ("avg", 2.0, 20.0),
    ],
)
async def test_min_max_and_avg_match_sum_contract(
    seeded: list[Any],
    name: str,
    expected_price: int | float,
    expected_id: int | float,
) -> None:
    run = getattr(NumberedCatalogItem.find_all(), name)
    assert await run("price") == expected_price
    assert await run("pr") == expected_price
    assert await run("id") == expected_id
    assert await run("_id") == expected_id
    assert await run("zzz") is None


async def test_raw_pipeline_reads_names_as_written(seeded: list[Any]) -> None:
    async def total(path: str) -> Any:
        rows = (
            await CatalogItem.find_all()
            .aggregate([{"$group": {"_id": None, "total": {"$sum": path}}}])
            .to_list()
        )
        return rows[0]["total"]

    assert await total("$price") == 0
    assert await total("$pr") == 6
