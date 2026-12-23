"""Contract: `scope_stages()` refuses uninitialized Document classes and
non-Document inputs with Beanie errors and hints."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import CollectionNotInitializedError, UsageError

pytestmark = pytest.mark.contract


class UninitializedSoftRecord(Document):
    label: str

    class Settings:
        use_soft_delete = True


class PlainPayload(BaseModel):
    label: str


def test_scope_stages_on_uninitialized_document_raises_with_hint():
    from beanie.queries import scope_stages

    with pytest.raises(CollectionNotInitializedError) as caught:
        scope_stages(UninitializedSoftRecord)
    assert "UninitializedSoftRecord" in str(caught.value)
    assert "init_beanie" in caught.value.beanie_hint


def test_scope_stages_on_non_document_raises_usage_error_with_hint():
    from beanie.queries import scope_stages

    bad_value: Any = "not_a_model"
    with pytest.raises(UsageError) as caught_str:
        scope_stages(bad_value)
    assert "Document" in str(caught_str.value)
    assert "Document" in caught_str.value.beanie_hint

    bad_model: Any = PlainPayload
    with pytest.raises(UsageError) as caught_model:
        scope_stages(bad_model)
    assert "Document" in str(caught_model.value)
    assert "Document" in caught_model.value.beanie_hint
