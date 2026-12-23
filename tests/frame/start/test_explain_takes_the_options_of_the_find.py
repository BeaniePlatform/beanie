"""`explain()` turns a server error into a Beanie error that is still the driver
error, and it sends the collation, the hint and the time limit of the `find()`
the Frame was made from (docs/frame/index.md "Explain")."""

import pytest
from pymongo.collation import Collation
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.exceptions import BeanieError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(FrameProduct) as database:
        yield database


async def test_explain_of_a_pipeline_the_server_refuses_is_a_beanie_error(
    database,
):
    frame = FrameProduct.find().frame().filter({"$nope": 1})
    with pytest.raises(BeanieError) as error:
        await frame.explain()
    assert isinstance(error.value, OperationFailure)
    assert isinstance(error.value.__cause__, OperationFailure)
    assert "$nope" in str(error.value.__cause__)
    assert error.value.beanie_hint


async def test_explain_sends_the_collation_of_the_query(database):
    await FrameProduct(name="Ham", category="meat", price=5.0).insert()
    frame = (
        FrameProduct.find(collation=Collation("en", strength=2))
        .frame()
        .filter(FrameProduct.name == "ham")
    )
    plan = await frame.explain(verbosity="executionStats")
    assert plan["queryPlanner"]["collation"]["locale"] == "en"
    assert (await frame.count().value()) == 1


async def test_explain_sends_the_hint_of_the_query(database):
    # the server checks a hint only for a collection that exists; in a worker
    # database that no test has written to yet it does not
    await FrameProduct(name="Ham", category="meat", price=5.0).insert()
    frame = FrameProduct.find(hint=[("no_such_field", 1)]).frame()
    with pytest.raises(BeanieError) as error:
        await frame.explain()
    assert isinstance(error.value, OperationFailure)
    assert "hint" in str(error.value.__cause__)


async def test_explain_sends_the_max_time_of_the_query(database):
    frame = FrameProduct.find(max_time_ms=-1).frame()
    with pytest.raises(BeanieError) as error:
        await frame.explain()
    assert isinstance(error.value, OperationFailure)
    assert "maxtimems" in str(error.value.__cause__).lower()
