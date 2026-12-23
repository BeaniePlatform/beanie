"""E2E process test: run a real FastAPI app with `beanie.fastapi` under uvicorn."""

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import httpx2

from tests.support.database import (
    dsn_with_database,
    unique_database_name,
    wait_for_no_connections,
)
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import LOCALHOST, closed_port

APP_SOURCE = textwrap.dedent(
    """
    import os
    from typing import Annotated

    from fastapi import Depends, FastAPI

    from beanie import Document
    from beanie.exceptions import DocumentNotFoundError
    from beanie.fastapi import (
        Pagination,
        add_beanie_error_handlers,
        beanie_lifespan,
        by_id,
        pagination,
    )
    from beanie.queries import Page


    class Book(Document):
        title: str
        pages: int


    app = FastAPI(
        lifespan=beanie_lifespan(
            connection_string=os.environ["MONGODB_DSN"],
            database=os.environ["BEANIE_E2E_DB"],
            document_models=[Book],
        )
    )
    add_beanie_error_handlers(app)


    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}


    @app.post("/books", status_code=201)
    async def create_book(title: str, pages: int) -> Book:
        return await Book(title=title, pages=pages).insert()


    @app.get("/books/missing-error")
    def missing_error() -> None:
        raise DocumentNotFoundError("book not found", hint="check the book id")


    @app.get("/books/{id}")
    async def read_book(
        book: Annotated[Book, Depends(by_id(Book))],
    ) -> Book:
        return book


    @app.get("/books", response_model=Page[Book])
    async def list_books(
        page: Annotated[Pagination, Depends(pagination(max_limit=2))],
    ):
        return await Book.find().sort("pages").paginate(**page.model_dump())
    """
)


async def wait_for_health(
    client: httpx2.AsyncClient,
    url: str,
    process: subprocess.Popen[str],
    deadline_seconds: float = 15.0,
) -> None:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            raise AssertionError(
                f"uvicorn exited early ({process.returncode}):\n"
                f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
            )
        try:
            response = await client.get(f"{url}/health")
            if response.status_code == 200:
                return
        except httpx2.HTTPError:
            pass
        await asyncio.sleep(0.1)
    raise AssertionError(
        f"uvicorn did not become healthy at {url} within {deadline_seconds}s"
    )


async def test_uvicorn_serves_fastapi_lifespan_by_id_pagination_and_errors(
    cli, tmp_path: Path
):
    database_name = unique_database_name("fastapi_e2e")
    app_name = unique_database_name("e2e_app")
    port = closed_port()
    base_url = f"http://{LOCALHOST}:{port}"
    (tmp_path / "server_app.py").write_text(APP_SOURCE, encoding="utf-8")

    env = environment_without_coverage()
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else str(REPOSITORY)
    )
    env["MONGODB_DSN"] = dsn_with_database(database_name, appName=app_name)
    env["BEANIE_E2E_DB"] = database_name

    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "server_app:app",
            "--host",
            LOCALHOST,
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        async with httpx2.AsyncClient(timeout=5.0) as http:
            await wait_for_health(http, base_url, process)

            created_ids: list[str] = []
            for title, pages in [
                ("Dune", 412),
                ("Solaris", 204),
                ("Foundation", 255),
            ]:
                created = await http.post(
                    f"{base_url}/books",
                    params={"title": title, "pages": pages},
                )
                assert created.status_code == 201
                created_ids.append(created.json()["_id"])

            fetched = await http.get(f"{base_url}/books/{created_ids[0]}")
            assert fetched.status_code == 200
            assert fetched.json()["title"] == "Dune"

            missing = await http.get(
                f"{base_url}/books/000000000000000000000000"
            )
            assert missing.status_code == 404
            assert missing.json() == {"detail": "Book not found"}

            malformed = await http.get(f"{base_url}/books/bad-id")
            assert malformed.status_code == 422

            page_one = (await http.get(f"{base_url}/books")).json()
            assert [book["title"] for book in page_one["items"]] == [
                "Solaris",
                "Foundation",
            ]
            assert page_one["total"] == 3

            page_two = (
                await http.get(
                    f"{base_url}/books", params={"cursor": page_one["next"]}
                )
            ).json()
            assert [book["title"] for book in page_two["items"]] == ["Dune"]

            error_response = await http.get(f"{base_url}/books/missing-error")
            assert error_response.status_code == 404
            assert error_response.json()["detail"] == {
                "message": "book not found",
                "hint": "check the book id",
                "code": "document_not_found",
            }

        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=15.0)
        assert process.returncode in (0, -signal.SIGTERM), (
            f"uvicorn shutdown failed ({process.returncode}):\n"
            f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
        )
        assert stderr == "", f"unexpected uvicorn stderr:\n{stderr}"
        await wait_for_no_connections(cli, app_name)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
        await cli.drop_database(database_name)
