"""Unit tests for pure error-formatting helpers in `beanie.executors._common`."""

from __future__ import annotations

import asyncio

import click
import pytest
from pymongo.errors import OperationFailure, PyMongoError

from beanie import Document
from beanie._odm.utils.error_text import with_hint
from beanie.exceptions import AccessError, JournalError, NotFoundError
from beanie.executors._common import (
    app_models,
    guarded,
    missing_package_text,
    open_client,
)

pytestmark = pytest.mark.unit


class SampleNote(Document):
    title: str


SECRET_URI = "://".join(("mongodb", "alice:s3cr3tpass@db.example/app"))


def test_guarded_returns_action_result_on_success() -> None:
    assert guarded(lambda: 42) == 42


def test_guarded_turns_operation_failure_code_13_into_permission_message() -> (
    None
):
    def fail() -> None:
        raise OperationFailure("not authorized on app", code=13)

    with pytest.raises(click.ClickException) as caught:
        guarded(fail)
    assert caught.value.message == (
        "the database user may not do this; the service collection "
        "needs the right to read and write"
    )


def test_guarded_scrubs_credentials_from_other_operation_failures() -> None:
    def fail() -> None:
        raise OperationFailure(f"bad value at {SECRET_URI}", code=2)

    with pytest.raises(click.ClickException) as caught:
        guarded(fail)
    assert "s3cr3tpass" not in caught.value.message
    assert "bad value" in caught.value.message
    assert "<redacted-uri>" in caught.value.message


def test_guarded_scrubs_credentials_from_pymongo_error() -> None:
    def fail() -> None:
        raise PyMongoError(f"cannot reach {SECRET_URI}")

    with pytest.raises(click.ClickException) as caught:
        guarded(fail)
    assert "s3cr3tpass" not in caught.value.message
    assert "cannot reach" in caught.value.message
    assert "<redacted-uri>" in caught.value.message


def test_guarded_scrubs_credentials_from_access_error() -> None:
    def fail() -> None:
        raise AccessError(f"denied for {SECRET_URI}", hint="Check the role.")

    with pytest.raises(click.ClickException) as caught:
        guarded(fail)
    assert "s3cr3tpass" not in caught.value.message
    assert "denied for" in caught.value.message
    assert "<redacted-uri>" in caught.value.message


@pytest.mark.parametrize(
    "message, hint",
    [
        ("the role viewer already exists", "Add --replace to change it."),
        ("the role viewer already exists.", "Add --replace to change it."),
        ("the role viewer already exists", None),
    ],
)
def test_guarded_formats_access_error_with_with_hint(
    message: str, hint: str | None
) -> None:
    error = AccessError(message, hint=hint)

    def fail() -> None:
        raise error

    with pytest.raises(click.ClickException) as caught:
        guarded(fail)
    assert caught.value.message == with_hint(error)


def test_guarded_formats_not_found_error_with_hint_and_scrubs_credentials() -> (
    None
):
    def fail() -> None:
        raise NotFoundError(
            f"missing account at {SECRET_URI}",
            hint="Create the user first.",
        )

    with pytest.raises(click.ClickException) as caught:
        guarded(fail)
    assert "s3cr3tpass" not in caught.value.message
    assert "missing account" in caught.value.message
    assert "Create the user first." in caught.value.message


def test_guarded_formats_journal_error_with_hint_and_scrubs_credentials() -> (
    None
):
    def fail() -> None:
        raise JournalError(
            f"cannot write journal at {SECRET_URI}",
            hint="Check write permissions on the journal collection.",
        )

    with pytest.raises(click.ClickException) as caught:
        guarded(fail)
    assert "s3cr3tpass" not in caught.value.message
    assert "cannot write journal" in caught.value.message
    assert "Check write permissions on the journal collection." in (
        caught.value.message
    )


def test_guarded_handles_keyboard_interrupt_quietly() -> None:
    def interrupt() -> str:
        raise KeyboardInterrupt

    assert guarded(interrupt) is None


@pytest.mark.parametrize(
    "module_name, expected_extra",
    [
        ("mcp", "mcp"),
        ("mcp.server", "mcp"),
        ("jinja2", "admin"),
        ("docker", "notebook"),
    ],
)
def test_missing_package_text_names_optional_extra(
    module_name: str, expected_extra: str
) -> None:
    error = ModuleNotFoundError(
        f"No module named '{module_name}'", name=module_name
    )
    text = missing_package_text(error)
    assert f"beanie[{expected_extra}]" in text
    assert module_name.split(".")[0] in text

    with pytest.raises(click.ClickException) as caught:
        guarded(lambda: (_ for _ in ()).throw(error))
    assert caught.value.message == text


def test_missing_package_text_preserves_user_module_import_error() -> None:
    user_error = ModuleNotFoundError(
        "No module named 'myapp.models'", name="myapp.models"
    )
    assert missing_package_text(user_error) == "No module named 'myapp.models'"

    plain_error = ImportError("cannot import name 'Thing' from 'myapp'")
    assert (
        missing_package_text(plain_error)
        == "cannot import name 'Thing' from 'myapp'"
    )

    with pytest.raises(click.ClickException) as caught:
        guarded(lambda: (_ for _ in ()).throw(user_error))
    assert caught.value.message == "No module named 'myapp.models'"


def test_open_client_accepts_valid_uri_with_and_without_timeout() -> None:
    async def check() -> None:
        first = open_client(SECRET_URI)
        second = open_client(SECRET_URI, timeout_ms=500)
        try:
            assert first.options.server_selection_timeout == 30.0
            assert second.options.server_selection_timeout == 0.5
        finally:
            await first.close()
            await second.close()

    asyncio.run(check())


def test_app_models_uses_open_client_and_hides_bad_uri_details() -> None:
    bad_uri = "://".join(("mongodb", "u:pa/sswordtail@dbhost/app"))

    async def check() -> None:
        async with app_models(bad_uri, None, [SampleNote], timeout_ms=500):
            pass

    with pytest.raises(click.ClickException) as caught:
        asyncio.run(check())
    assert "the connection string cannot be read" in caught.value.message
    assert "quote_plus" in caught.value.message
    assert "sswordtail" not in caught.value.message
