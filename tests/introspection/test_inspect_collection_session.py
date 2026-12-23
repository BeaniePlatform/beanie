import pytest

from beanie import Document
from beanie._odm.enums import InspectionStatuses
from tests.support.database import init

pytestmark = pytest.mark.feature


class LedgerEntry(Document):
    account: str
    amount: int


async def test_inspect_collection_accepts_client_session() -> None:
    async with init(LedgerEntry):
        await LedgerEntry(account="cash", amount=100).insert()
        await LedgerEntry(account="revenue", amount=250).insert()
        await LedgerEntry(account="expenses", amount=40).insert()

        client = LedgerEntry.get_pymongo_collection().database.client
        async with client.start_session() as session:
            result = await LedgerEntry.beanie_model.inspect_collection(
                session=session
            )

        assert result.status == InspectionStatuses.OK
        assert result.errors == []
