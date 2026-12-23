"""Verify that `docs/odm/find.md` (`estimated_count`) and
`docs/odm/aggregate.md` (`AggregationQuery.explain`) document the public APIs
and that their code examples run against MongoDB."""

import re
from typing import Any

import pytest

from beanie import Document
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

DOCS = REPOSITORY / "docs" / "odm"


class Product(Document):
    name: str
    price: int


def _python_blocks(markdown: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", markdown, flags=re.DOTALL)


async def test_find_doc_estimated_count_example_runs():
    text = (DOCS / "find.md").read_text(encoding="utf-8")
    assert "Product.estimated_count(" in text
    blocks = _python_blocks(text)
    snippet = next(b for b in blocks if "Product.estimated_count(" in b)

    async with init(Product):
        await Product.insert_many(
            [Product(name="Pen", price=3), Product(name="Book", price=12)]
        )
        namespace: dict[str, Any] = {"Product": Product}
        code = (
            "async def _run():\n"
            + "\n".join(f"    {line}" for line in snippet.strip().splitlines())
            + "\n    return approx\n"
        )
        exec(compile(code, "docs/odm/find.md", "exec"), namespace)
        result = await namespace["_run"]()
        assert result == 2


async def test_aggregate_doc_explain_example_runs():
    text = (DOCS / "aggregate.md").read_text(encoding="utf-8")
    assert ".explain(verbosity=" in text
    blocks = _python_blocks(text)
    snippet = next(b for b in blocks if ".explain(" in b)

    async with init(Product):
        await Product(name="Pen", price=3).insert()
        namespace: dict[str, Any] = {"Product": Product}
        code = (
            "async def _run():\n"
            + "\n".join(f"    {line}" for line in snippet.strip().splitlines())
            + "\n    return plan\n"
        )
        exec(compile(code, "docs/odm/aggregate.md", "exec"), namespace)
        result = await namespace["_run"]()
        assert isinstance(result, dict)
        assert result["ok"] == 1.0
