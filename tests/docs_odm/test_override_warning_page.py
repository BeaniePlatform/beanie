"""docs/odm/relations.md, "Overriding save, insert, replace, delete or restore": the warning
text that the page shows is the text that init_beanie gives."""

import re

import pytest

from beanie import Document, DocumentConfig
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "relations.md"


class OwChild(Document):
    name: str

    beanie_config = DocumentConfig(name="doc_ow_child")

    async def save(self, *args, **kwargs):
        return await super().save(*args, **kwargs)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


async def test_the_page_shows_the_text_of_the_warning():
    with pytest.warns(UserWarning, match="overrides save") as record:
        async with init(OwChild):
            pass
    real = _flat(str(record[0].message)).replace("OwChild", "Child")
    page = _flat(PAGE.read_text(encoding="utf-8"))
    assert real in page
