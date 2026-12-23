"""Feature tests: `auth=` is only for the embedded run mode (BEANI-1401)."""

from __future__ import annotations

from typing import Any

import pytest

from beanie.exceptions import AdminSettingsError
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._principal import Principal
from tests.support.admin import EMBEDDED_SECRET
from tests.support.database import dsn_with_database
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

HINT = "Give AdminConfig(run=RunMode.EMBEDDED, secret=...) with auth."


def _who(request: Any) -> Principal:
    return Principal(name="ann", user_id="ann")


@pytest.mark.parametrize("run", [RunMode.LOCAL, RunMode.SERVER])
def test_auth_with_another_run_mode_is_refused_with_the_fix(
    run: RunMode,
) -> None:
    config = AdminConfig(run=run, secret=EMBEDDED_SECRET, key="k" * 32)
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(
            config, uri=dsn_with_database("auth_embedded"), auth=_who
        )
    assert str(caught.value).startswith('auth= is for run="embedded"')
    assert caught.value.beanie_hint == HINT


def test_auth_with_the_embedded_run_mode_makes_the_app() -> None:
    config = AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET)
    app = create_admin_app(
        config, uri=dsn_with_database("auth_embedded"), auth=_who
    )
    assert app is not None


def test_the_docs_say_auth_is_for_the_embedded_run() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert (
        'with any other `run` raises `AdminSettingsError` with `auth= is for run="embedded"`'
        in page
    )
    assert f"the hint `{HINT}`" in page
