import pytest

from beanie import Document, init_beanie
from beanie.exceptions import CollectionNotInitializedError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Parcel(Document):
    tracking_code: str


async def test_cleared_collection_binding_raises_not_initialized() -> None:
    async with scratch_database("binding") as database:
        result = await init_beanie(database=database, document_models=[Parcel])
        try:
            Parcel.beanie_model.settings.bind_collection(None)
            with pytest.raises(CollectionNotInitializedError):
                Parcel.get_pymongo_collection()
        finally:
            await result.close()
