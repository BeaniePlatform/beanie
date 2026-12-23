"""Contract: `Model.index_names()` and `Model.index_usage()` fail with
`CollectionNotInitializedError` and a hint when called on an uninitialized
Document class."""

import pytest

from beanie import Document
from beanie.exceptions import CollectionNotInitializedError

pytestmark = pytest.mark.contract


class UninitializedLedger(Document):
    account: str


async def test_index_names_on_uninitialized_model_raises_with_hint():
    with pytest.raises(CollectionNotInitializedError) as caught:
        await UninitializedLedger.index_names()
    assert "UninitializedLedger" in str(caught.value)
    assert "init_beanie" in caught.value.beanie_hint


async def test_index_usage_on_uninitialized_model_raises_with_hint():
    with pytest.raises(CollectionNotInitializedError) as caught:
        await UninitializedLedger.index_usage()
    assert "UninitializedLedger" in str(caught.value)
    assert "init_beanie" in caught.value.beanie_hint
