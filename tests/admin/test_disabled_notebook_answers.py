"""Characterization: every route of a notebook that is turned off answers 403 with the reason (decision 755 A)."""

from __future__ import annotations

from collections.abc import Callable
from html import unescape
from typing import Any

import pytest

from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, AdminClient

pytestmark = pytest.mark.feature

REASON = (
    "The notebook is off. It was turned off in the config file "
    '(notebook = "off" in [admin]).'
)
ROUTES = [
    ("get", "/notebook"),
    ("post", "/notebook"),
    ("post", "/notebook/import"),
    ("get", "/notebook/abc"),
    ("post", "/notebook/abc/delete"),
    ("post", "/notebook/abc/cells"),
    ("post", "/notebook/abc/cells/def/run"),
    ("post", "/notebook/abc/stop"),
]


@pytest.mark.parametrize("method,path", ROUTES)
async def test_a_route_of_the_notebook_that_is_off_is_403_with_the_reason(
    make_client: Callable[..., Any], method: str, path: str
) -> None:
    off: AdminClient = await make_client(
        AdminConfig(key=KEY, notebook=NotebookMode.OFF)
    )
    answer = await getattr(off, method)(
        path, headers={"X-CSRF-Token": csrf_token(KEY)}
    )
    assert answer.status_code == 403, path
    assert REASON in unescape(answer.text)
    assert 'href="/notebook"' not in (await off.get("/")).text
