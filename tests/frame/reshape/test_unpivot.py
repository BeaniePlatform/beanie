"""`unpivot` turns columns into rows with a variable and a value column
(docs/frame/reshape.md "unpivot")."""

import json

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tally(Document):
    """`increment` is the number i of the row, `integer` is i // 3."""

    increment: int
    integer: int
    string: str
    variable: str = ""


@pytest.fixture
async def database():
    async with init(Tally) as database:
        yield database


@pytest.fixture
async def tallies(database):
    for number in range(10):
        await Tally(
            increment=number,
            integer=number // 3,
            string=f"test_{number // 3}",
        ).insert()


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def test_unpivot_turns_columns_into_rows(database):
    frame = (
        Tally.find()
        .frame()
        .unpivot(on=["increment", "integer"], index=["string"])
    )
    assert stages(frame) == [
        {
            "$set": {
                "_unpivot": [
                    {"variable": "increment", "value": "$increment"},
                    {"variable": "integer", "value": "$integer"},
                ]
            }
        },
        {"$unwind": "$_unpivot"},
        {
            "$project": {
                "_id": 0,
                "string": 1,
                "variable": "$_unpivot.variable",
                "value": "$_unpivot.value",
            }
        },
    ]


def test_unpivot_takes_names_for_its_two_columns(database):
    frame = (
        Tally.find()
        .frame()
        .unpivot(on=[Tally.increment], variable_name="what", value_name="n")
    )
    project = stages(frame)[2]["$project"]
    assert project["what"] == "$_unpivot.what"
    assert project["n"] == "$_unpivot.n"


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"on": []}, "at least one field in on"),
        (
            {"on": ["increment"], "variable_name": "x", "value_name": "x"},
            "must differ",
        ),
        (
            {"on": ["increment"], "index": ["variable"]},
            "also a field of index",
        ),
    ],
)
def test_unpivot_refuses_bad_input(database, arguments, message):
    with pytest.raises(QueryError, match=message):
        Tally.find().frame().unpivot(**arguments)


async def test_unpivot_gives_one_row_per_column_and_row(tallies):
    rows = await (
        Tally.find()
        .frame()
        .unpivot(on=["increment", "integer"], index=["string"])
        .to_list()
    )
    assert len(rows) == 20
    assert set(rows[0]) == {"string", "variable", "value"}
    assert {r["variable"] for r in rows} == {"increment", "integer"}
    assert sum(r["value"] for r in rows if r["variable"] == "increment") == 45
