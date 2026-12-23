"""Verify that `docs/odm/aggregate.md` (`scope_stages`) and `docs/odm/indexes.md`
(`index_names` and `index_usage`) document the public APIs and that their Python
code examples run against MongoDB."""

import re
from typing import Annotated, Any

import pytest

from beanie import Document
from beanie.fields import Indexed
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

DOCS = REPOSITORY / "docs" / "odm"


class Product(Document):
    name: str
    price: int

    class Settings:
        use_soft_delete = True


class Article(Document):
    slug: Annotated[str, Indexed(unique=True)]
    title: str


def _python_blocks(markdown: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", markdown, flags=re.DOTALL)


async def test_aggregate_doc_scope_stages_example_runs():
    text = (DOCS / "aggregate.md").read_text(encoding="utf-8")
    assert "scope_stages(" in text
    blocks = _python_blocks(text)
    snippet = next(b for b in blocks if "scope_stages(" in b)

    async with init(Product):
        await Product(name="Pen", price=3).insert()
        removed = await Product(name="Old Pen", price=1).insert()
        await removed.delete()

        namespace: dict[str, Any] = {"Product": Product}
        exec(compile(snippet, "docs/odm/aggregate.md", "exec"), namespace)
        lookup_pipeline = namespace["lookup_pipeline"]
        assert lookup_pipeline == [{"$match": {"_deleted_at": None}}]
        live_rows = await Product.aggregate(
            lookup_pipeline, with_deleted=True
        ).to_list()
        assert [row["name"] for row in live_rows] == ["Pen"]


async def test_indexes_doc_index_names_and_usage_example_runs():
    text = (DOCS / "indexes.md").read_text(encoding="utf-8")
    assert "Article.index_names(" in text
    assert "Article.index_usage(" in text
    blocks = _python_blocks(text)
    snippet = next(b for b in blocks if "Article.index_names(" in b)

    async with init(Article):
        await Article(slug="hello", title="Hello").insert()

        namespace: dict[str, Any] = {"Article": Article}
        code = (
            "async def _run():\n"
            + "\n".join(f"    {line}" for line in snippet.strip().splitlines())
            + "\n    return names, stats\n"
        )
        exec(compile(code, "docs/odm/indexes.md", "exec"), namespace)
        names, stats = await namespace["_run"]()
        assert isinstance(names, list)
        assert len(names) == 2
        assert set(names) == {"_id_", "slug_1"}
        assert isinstance(stats, list)
        assert {entry["name"] for entry in stats} == {"_id_", "slug_1"}
