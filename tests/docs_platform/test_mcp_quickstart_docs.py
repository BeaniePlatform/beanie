"""The Python quick-start example in docs/batteries/mcp.md, executed for real
against a live MongoDB server."""

from __future__ import annotations

import re
import textwrap
import uuid
from typing import Any

from pymongo import AsyncMongoClient

from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

PAGE = (REPOSITORY / "docs" / "batteries" / "mcp.md").read_text("utf-8")


async def test_mcp_quickstart_python_block_runs_against_mongodb() -> None:
    match = re.search(
        r'=== "Python"\n\n    ```python\n(.*?)\n    ```',
        PAGE,
        re.S,
    )
    assert match is not None
    snippet = textwrap.dedent(match.group(1))
    assert "toolbox.describe(" not in snippet
    assert "myapp.models" not in snippet

    uri = server_dsn()
    db_name = f"test_mcp_quickstart_{uuid.uuid4().hex[:8]}"
    adapted = re.sub(r'uri = "[^"]+"', f"uri = {uri!r}", snippet)
    adapted = (
        adapted.replace('client["shop"]', f"client[{db_name!r}]")
        .replace('uri, "shop",', f"uri, {db_name!r},")
        .replace("asyncio.run(main())", "")
    )
    namespace: dict[str, Any] = {}
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(uri)
    try:
        exec(compile(adapted, "docs/batteries/mcp.md", "exec"), namespace)
        await namespace["main"]()
    finally:
        await client.drop_database(db_name)
        await client.close()
