"""Two admin models with the same class name stop the start of the panel:
the assistant and the pages name a model by its class name."""

from __future__ import annotations

import pytest

from beanie import Document
from beanie.exceptions import ModelAdminError
from beanie.platform.admin._models import ModelCatalog
from tests.support.database import scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.feature


def _item(collection: str) -> type[Document]:
    class Item(Document):
        label: str = ""

        class Settings:
            name = collection

    return Item


class Other(Document):
    label: str = ""

    class Settings:
        name = "same_name_other"


def test_two_models_with_one_class_name_refuse_the_start() -> None:
    with pytest.raises(ModelAdminError, match="Item") as refused:
        ModelCatalog.build([_item("same_name_a"), _item("same_name_b")])
    assert __name__ in str(refused.value)
    assert refused.value.beanie_hint == ("Give the classes different names.")


def test_models_with_different_class_names_start() -> None:
    catalog = ModelCatalog.build([_item("same_name_a"), Other])
    assert set(catalog.views) == {"same_name_a", "same_name_other"}


async def test_the_mcp_server_refuses_two_models_with_one_class_name() -> None:
    async with scratch_database("same_class_name_mcp") as db:
        with pytest.raises(ModelAdminError, match="Item") as refused:
            LocalAssistant(
                db,
                "same_name_a:view",
                models=[_item("same_name_a"), _item("same_name_b")],
            )
    assert refused.value.beanie_hint == "Give the classes different names."
