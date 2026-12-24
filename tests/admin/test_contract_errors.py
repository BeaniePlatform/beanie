"""Contract tests for the admin error hierarchy and HTML/JSON error boundaries."""

from __future__ import annotations

import pickle
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import (
    AdminSettingsError,
    AnalysisError,
    AssistantError,
    BeanieError,
    ChartError,
    FilterError,
    FormError,
    ModelAdminError,
    ModelError,
    NotebookBusyError,
    NotebookError,
    PathError,
    QueryError,
    SecretError,
    StateError,
    UsageError,
)
from beanie.platform.access import Mode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._editing import read_json
from beanie.platform.admin._keys import Secret
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin.embedded import CallableAuth
from tests.support.admin import KEY, UNIT_TAG, open_admin_client
from tests.support.database import (
    dsn_with_database,
    init_on,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.contract


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (OrdersRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


@pytest.mark.parametrize(
    "error, base",
    [
        (AnalysisError, UsageError),
        (ChartError, UsageError),
        (AdminSettingsError, UsageError),
        (FormError, UsageError),
        (SecretError, UsageError),
        (AssistantError, StateError),
        (NotebookError, StateError),
        (NotebookBusyError, NotebookError),
        (ModelAdminError, ModelError),
        (FilterError, QueryError),
        (PathError, QueryError),
    ],
)
def test_every_admin_error_inherits_expected_base_and_beanie_error(
    error: type[Exception], base: type[Exception]
) -> None:
    assert issubclass(error, base)
    assert issubclass(error, BeanieError)


def test_builtin_compatibility_and_secret_pickle_refusal() -> None:
    with pytest.raises(FormError, match="not JSON") as json_err:
        read_json("{nope")
    assert isinstance(json_err.value, ValueError)
    assert "double quotes" in json_err.value.beanie_hint

    with pytest.raises(AdminSettingsError, match="at least 32") as auth_err:
        CallableAuth(lambda *_: None, "short", lambda *_: None, tag=UNIT_TAG)
    assert isinstance(auth_err.value, ValueError)
    assert "longer secret" in auth_err.value.beanie_hint

    with pytest.raises(SecretError, match="not copied or saved") as sec_err:
        pickle.dumps(Secret("sk-1234567890"))
    assert isinstance(sec_err.value, TypeError)
    assert "reveal()" in sec_err.value.beanie_hint

    assert issubclass(FilterError, QueryError)
    assert issubclass(FilterError, ValueError)
    assert issubclass(PathError, TypeError)


async def test_database_failure_on_the_document_route_renders_a_page_that_says_so() -> (
    None
):
    app_name = unique_app_name()
    db_name = unique_database_name("err_boundary")
    client_db: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name, appName=app_name)
    )
    try:
        db = client_db[db_name]
        await init_on(db, OrdersRow, skip_indexes=True)
        inserted = await db["orders"].insert_one({"n": 1, "total": 10.0})
        doc_id = str(inserted.inserted_id)
        async with (
            open_admin_client(db, models=[OrdersRow]) as http_client,
            failpoint(
                client_db,
                data={
                    "failCommands": ["find"],
                    "errorCode": 11600,
                    "appName": app_name,
                },
            ),
        ):
            reply = await http_client.get(f"/c/orders/d/{doc_id}")
        assert reply.status_code == 400, reply.text[:300]
        assert reply.headers["content-type"].startswith("text/html")
        assert "unexpected error" not in reply.text
        assert "The document cannot be read" in reply.text
    finally:
        await client_db.drop_database(db_name)
        await client_db.close()


async def test_database_failure_on_a_save_in_place_is_an_error_of_the_document() -> (
    None
):
    app_name = unique_app_name()
    db_name = unique_database_name("err_boundary")
    client_db: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name, appName=app_name)
    )
    try:
        db = client_db[db_name]
        await init_on(db, OrdersRow, skip_indexes=True)
        inserted = await db["orders"].insert_one({"n": 1, "total": 10.0})
        async with (
            open_admin_client(db, models=[OrdersRow]) as http_client,
            failpoint(
                client_db,
                data={
                    "failCommands": ["find"],
                    "errorCode": 11600,
                    "appName": app_name,
                },
            ),
        ):
            reply = await http_client.post(
                "/c/orders/inline",
                json={
                    "documents": [
                        {
                            "id": str(inserted.inserted_id),
                            "fields": [{"name": "n", "old": "1", "new": "2"}],
                        }
                    ]
                },
                headers=TOKEN,
            )
        assert reply.status_code == 200, reply.text[:300]
        assert reply.headers["content-type"].startswith("application/json")
        [result] = reply.json()["results"]
        assert result["status"] == "error"
        assert "unexpected error" not in reply.text
    finally:
        await client_db.drop_database(db_name)
        await client_db.close()


async def test_access_refusal_on_a_save_in_place_is_json_not_500(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    inserted = await scratch_db["orders"].insert_one({"n": 1, "total": 10.0})
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    reply = await client.post(
        "/c/orders/inline",
        json={"documents": [{"id": str(inserted.inserted_id), "fields": []}]},
        headers=TOKEN,
    )
    assert reply.status_code == 403
    assert reply.headers["content-type"].startswith("application/json")
    assert (
        "Change is not among the rights you hold" in reply.json()["error"]
    )
    assert "unexpected error" not in reply.text
