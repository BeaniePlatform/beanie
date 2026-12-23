"""Feature tests for `add_beanie_error_handlers` on FastAPI and Starlette apps."""

import logging

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.applications import Starlette
from starlette.routing import Route

from beanie import Document
from beanie.auth.starlette import (
    add_beanie_error_handlers as add_starlette_handlers,
)
from beanie.exceptions import (
    AuthServiceUnavailableError,
    BeanieError,
    DocumentNotFoundError,
    RevisionConflictError,
    TooManyAttemptsError,
)
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature


class Counter(Document):
    total: int = 0

    class Settings:
        use_revision = True


class CustomDomainError(BeanieError):
    beanie_code = "custom_domain"


class SpecialNotFoundError(DocumentNotFoundError):
    beanie_code = "special_not_found"


def make_app() -> FastAPI:
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.get("/stale")
    async def stale():
        first = await Counter(total=1).insert()
        copy = await Counter.get(first.id)
        assert copy is not None
        first.total = 2
        await first.save()
        copy.total = 3
        await copy.save()

    @app.get("/gone")
    async def gone():
        doc = await Counter(total=1).insert()
        await doc.delete()
        await doc.replace()

    @app.get("/wait")
    def wait():
        raise TooManyAttemptsError(12.4)

    @app.get("/unavailable")
    def unavailable():
        raise AuthServiceUnavailableError(
            "internal idp host 10.0.0.5 timed out",
            retry_after=9.2,
        )

    @app.get("/boom")
    def boom():
        raise BeanieError("secret detail 12345", hint="a hint", code="boomed")

    @app.get("/caused-not-found")
    def caused_not_found():
        cause = ValueError("secret-db-value-999")
        raise DocumentNotFoundError(
            "document missing", hint="check the id"
        ) from cause

    @app.get("/caused-boom")
    def caused_boom():
        cause = RuntimeError("secret-db-value-888")
        raise BeanieError(
            "internal failure", hint="check logs", code="internal_boom"
        ) from cause

    @app.get("/custom")
    def custom():
        raise CustomDomainError("custom")

    @app.get("/special")
    def special():
        raise SpecialNotFoundError("special")

    return app


@pytest.fixture
async def client_and_app():
    async with init(Counter):
        app = make_app()
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as http:
            yield http, app


def detail(response: httpx2.Response) -> dict:
    return response.json()["detail"]


async def test_revision_conflict_returns_409(client_and_app):
    client, _ = client_and_app
    response = await client.get("/stale")
    assert response.status_code == 409
    body = detail(response)
    assert set(body) == {"message", "hint", "code"}
    assert body["code"] == RevisionConflictError.beanie_code
    assert body["hint"]


async def test_missing_document_returns_404(client_and_app):
    client, _ = client_and_app
    response = await client.get("/gone")
    assert response.status_code == 404
    body = detail(response)
    assert body["code"] == DocumentNotFoundError.beanie_code
    assert body["hint"]


async def test_too_many_attempts_returns_429_with_retry_after(client_and_app):
    client, _ = client_and_app
    response = await client.get("/wait")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "13"
    body = detail(response)
    assert body["code"] == "too_many_attempts"
    assert body["hint"]


async def test_auth_service_unavailable_returns_503_with_public_text(
    client_and_app,
):
    client, _ = client_and_app
    response = await client.get("/unavailable")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "10"
    assert "10.0.0.5" not in response.text
    body = detail(response)
    assert body["message"] == AuthServiceUnavailableError.public_text
    assert body["hint"] == AuthServiceUnavailableError.public_hint
    assert body["code"] == AuthServiceUnavailableError.beanie_code


async def test_unlisted_beanie_error_returns_500_without_leaking_text(
    client_and_app, caplog
):
    client, _ = client_and_app
    with caplog.at_level(logging.ERROR, logger="beanie.web"):
        response = await client.get("/boom")
    assert response.status_code == 500
    assert "secret detail" not in response.text
    assert "12345" not in response.text
    assert detail(response)["code"] == "boomed"
    assert "secret detail 12345" in caplog.text


async def test_error_cause_is_never_leaked_in_response_body(client_and_app):
    client, _ = client_and_app
    not_found = await client.get("/caused-not-found")
    assert not_found.status_code == 404
    assert "secret-db-value-999" not in not_found.text

    boom = await client.get("/caused-boom")
    assert boom.status_code == 500
    assert "secret-db-value-888" not in boom.text


async def test_user_handler_for_more_exact_class_wins(client_and_app):
    client, app = client_and_app

    def handle_custom(request, error):
        return JSONResponse({"custom": True}, status_code=418)

    app.add_exception_handler(CustomDomainError, handle_custom)
    assert (await client.get("/custom")).status_code == 418
    assert (await client.get("/wait")).status_code == 429


async def test_subclass_of_handled_error_keeps_status_and_own_code(
    client_and_app,
):
    client, _ = client_and_app
    response = await client.get("/special")
    assert response.status_code == 404
    assert detail(response)["code"] == "special_not_found"


async def test_standard_fastapi_404_is_unchanged(client_and_app):
    client, _ = client_and_app
    response = await client.get("/nothing-here")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


async def test_add_beanie_error_handlers_works_on_bare_starlette_app():
    def missing(request):
        raise DocumentNotFoundError("no such item", hint="verify id")

    def unavailable(request):
        raise AuthServiceUnavailableError("backend unreachable", retry_after=4)

    app = Starlette(
        routes=[
            Route("/missing", missing),
            Route("/unavailable", unavailable),
        ]
    )
    add_starlette_handlers(app)

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as http:
        not_found = await http.get("/missing")
        assert not_found.status_code == 404
        assert detail(not_found) == {
            "message": "no such item",
            "hint": "verify id",
            "code": DocumentNotFoundError.beanie_code,
        }

        service_down = await http.get("/unavailable")
        assert service_down.status_code == 503
        assert service_down.headers["retry-after"] == "4"
        assert "backend unreachable" not in service_down.text
        assert (
            detail(service_down)["code"]
            == AuthServiceUnavailableError.beanie_code
        )
