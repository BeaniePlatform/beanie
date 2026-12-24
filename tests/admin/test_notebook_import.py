"""Feature tests for notebook .ipynb upload page, body/upload/compressed/parallel limits, and import notices."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import zlib
from pathlib import Path
from typing import Any

import click
import httpx2
import pytest
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import NotebookError
from beanie.executors._admin_server import CONFIG_SPEC, admin_command
from beanie.executors._config import config_value, read_config
from beanie.notebook import NotebookLimits
from beanie.notebook._kernel.values import cut
from beanie.notebook._limits import LIMITS
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._notebook_ipynb import read_ipynb
from beanie.platform.admin._security import (
    MAX_BODY,
    Guard,
    Protection,
    body_limit,
    csrf_token,
    import_body,
)
from tests.support.admin import KEY
from tests.support.database import init_on, server_dsn
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

MIB = 1024 * 1024
TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
DOCS = REPOSITORY / "docs" / "batteries"
PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwAD"
    "hgGAWjR9awAAAABJRU5ErkJggg=="
)


class Pet(Document):
    name: str
    legs: int = 4


def _local_config(**updates: Any) -> AdminConfig:
    return AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        **updates,
    )


@pytest.fixture
async def options(
    scratch_db: AsyncDatabase[Any],
) -> dict[str, Any]:
    await init_on(scratch_db, Pet)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [Pet],
    }


def _notebook_file(*cells: Any, title: str = "Sales") -> bytes:
    return json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {"beanie": {"format_version": 1, "title": title}},
            "cells": list(cells),
        }
    ).encode()


def _code(
    source: str, outputs: Any = (), cell_id: str = "a"
) -> dict[str, Any]:
    return {
        "cell_type": "code",
        "id": cell_id,
        "execution_count": None,
        "metadata": {},
        "source": source,
        "outputs": list(outputs),
    }


def _upload(
    client: Any, raw: bytes, headers: dict[str, str] | None = None
) -> Any:
    return client.post(
        "/notebook/import",
        files={"file": ("book.ipynb", raw, "application/json")},
        headers=TOKEN if headers is None else headers,
    )


async def _imported_page(client: Any, raw: bytes) -> str:
    reply = await _upload(client, raw)
    assert reply.status_code == 303
    return (await client.get(reply.headers["location"])).text


def _big_notebook(index: int) -> bytes:
    return json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {"filler": "x" * 3_000_000, "n": index},
            "cells": [_code("1")],
        }
    ).encode()


def _picture_book(picture: str) -> str:
    return json.dumps(
        {
            "nbformat": 4,
            "metadata": {},
            "cells": [
                _code(
                    "1",
                    [
                        {
                            "output_type": "display_data",
                            "metadata": {},
                            "data": {"image/png": picture},
                        }
                    ],
                )
            ],
        }
    )


def _png_bytes(size: int) -> str:
    head = (
        bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10]) + bytes(4) + b"IHDR"
    )
    return base64.b64encode(head + bytes(size)).decode()


# ------------------------------------------------------ import page flows


async def test_an_uploaded_file_becomes_a_notebook_with_its_cells(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)
    reply = await _upload(client, _notebook_file(_code("x = 41 + 1")))
    assert reply.status_code == 303
    page = await client.get(reply.headers["location"])
    assert page.status_code == 200
    assert "x = 41 + 1" in page.text
    assert "Sales" in page.text


async def test_the_page_says_the_import_changed_nothing_when_it_did_not(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)
    text = await _imported_page(client, _notebook_file(_code("1")))
    assert "Imported." in text
    assert "Changed by the import" not in text


async def test_a_foreign_output_is_removed_and_the_cell_says_so(
    make_client: Any, options: dict[str, Any]
) -> None:
    html = {
        "output_type": "display_data",
        "metadata": {},
        "data": {"text/html": "<script>alert(1)</script><b>x</b>"},
    }
    client = await make_client(_local_config(), **options)
    text = await _imported_page(client, _notebook_file(_code("1", [html])))
    assert "output removed: the type is not supported" in text
    assert "<script>alert(1)" not in text
    assert "Changed by the import: outputs removed: 1" in text


async def test_an_output_that_was_cut_is_said_in_the_notice_and_the_cell(
    make_client: Any, options: dict[str, Any]
) -> None:
    big = {
        "output_type": "execute_result",
        "execution_count": 1,
        "metadata": {},
        "data": {"text/plain": "x" * (LIMITS.max_cell_output + 10)},
    }
    client = await make_client(_local_config(), **options)
    text = await _imported_page(client, _notebook_file(_code("1", [big])))
    assert "Changed by the import: outputs cut: 1" in text
    assert "characters (limit" in text


async def test_a_file_that_is_not_a_notebook_is_refused_with_the_reason(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)
    reply = await _upload(client, b"not a notebook")
    assert reply.status_code == 303
    assert "flash=format" in reply.headers["location"]
    page = await client.get(reply.headers["location"])
    assert "not a notebook of format 4" in page.text


async def test_a_file_with_too_many_cells_is_refused_and_nothing_is_made(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)
    cells = [
        _code(str(i), cell_id=f"c{i}") for i in range(LIMITS.max_cells + 1)
    ]
    reply = await _upload(client, _notebook_file(*cells))
    page = await client.get(reply.headers["location"])
    assert f"at most {LIMITS.max_cells} cells" in page.text
    assert "No notebooks yet" in page.text


async def test_a_file_over_the_upload_limit_is_refused(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)
    reply = await _upload(client, b" " * (LIMITS.max_upload + 1))
    page = await client.get(reply.headers["location"])
    assert "max_upload is 64 MB" in page.text


async def test_the_upload_needs_the_token_and_list_has_the_form(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)
    reply = await _upload(client, _notebook_file(_code("1")), headers={})
    assert reply.status_code == 403

    await client.get("/notebook")
    page = await client.get("/notebook")
    assert 'action="/notebook/import"' in page.text
    assert 'enctype="multipart/form-data"' in page.text
    assert 'accept=".ipynb"' in page.text
    assert 'type="file"' in page.text


# -------------------------------------------- body & upload & compressed limits


def test_import_limit_defaults_and_derived_body_limit() -> None:
    limits = NotebookLimits()
    assert limits.max_upload == 64 * MIB
    assert import_body(limits) == 65 * MIB
    assert limits.max_file_compressed == 8 * MIB
    assert import_body(LIMITS) == LIMITS.max_upload + MIB
    assert import_body(LIMITS) > LIMITS.max_upload > MAX_BODY
    small = NotebookLimits(max_upload=5 * MIB)
    assert import_body(small) == 6 * MIB


def test_the_guard_takes_the_body_limit_from_the_limits() -> None:
    limits = NotebookLimits(max_upload=3 * MIB)
    scope = {"method": "POST", "path": "/notebook/import", "root_path": ""}
    assert body_limit(scope, limits) == 4 * MIB
    other = {"method": "POST", "path": "/notebook", "root_path": ""}
    assert body_limit(other, limits) == 2 * MIB


@pytest.mark.parametrize(
    "method,path,root,expected",
    [
        ("POST", "/notebook/import", "", import_body(LIMITS)),
        ("POST", "/admin/notebook/import", "/admin", import_body(LIMITS)),
        ("POST", "/x/y/notebook/import", "", MAX_BODY),
        ("POST", "/x/notebook/import", "/admin", MAX_BODY),
        ("GET", "/notebook/import", "", MAX_BODY),
        ("POST", "/notebook/import/more", "", MAX_BODY),
        ("POST", "/notebook", "", MAX_BODY),
    ],
)
def test_the_wide_limit_is_for_the_import_path_alone(
    method: str, path: str, root: str, expected: int
) -> None:
    scope = {"method": method, "path": path, "root_path": root}
    assert body_limit(scope, LIMITS) == expected


def test_guard_and_protection_require_limits() -> None:
    guard_cls: Any = Guard
    protection_cls: Any = Protection
    with pytest.raises(TypeError, match="limits"):
        guard_cls(object(), object())
    with pytest.raises(TypeError, match="limits"):
        protection_cls(object(), "key")


async def test_custom_max_upload_and_derived_413_limits(
    make_client: Any, options: dict[str, Any]
) -> None:
    cfg = _local_config(notebook_limits=NotebookLimits(max_upload=3 * MIB))
    client = await make_client(cfg, **options)

    over = await _upload(client, b" " * (3 * MIB + 1))
    assert over.status_code == 303
    over_page = await client.get(over.headers["location"])
    assert "max_upload" in over_page.text
    assert "3 MB" in over_page.text
    assert "No notebooks yet" in over_page.text

    exact = await _upload(client, b" " * (3 * MIB))
    assert exact.status_code == 303
    exact_page = await client.get(exact.headers["location"])
    assert "max_upload" not in exact_page.text
    assert "not a notebook" in exact_page.text

    too_wide = await _upload(client, b" " * (4 * MIB + 1))
    assert too_wide.status_code == 413


async def test_body_limit_checks_other_routes_auth_csrf_and_notebook_off(
    make_client: Any, options: dict[str, Any]
) -> None:
    opts = options
    client = await make_client(_local_config(), **opts)

    over_default = await _upload(client, b" " * (import_body(LIMITS) + 1))
    assert over_default.status_code == 413
    assert "the request is too large" in over_default.text

    other_route = await client.post(
        "/notebook",
        data={"title": "x" * (MAX_BODY + 1)},
        headers=TOKEN,
    )
    assert other_route.status_code == 413

    no_token = await _upload(client, b" " * (MAX_BODY + 1), headers={})
    assert no_token.status_code == 403

    bad_path = await client.post(
        "/x/notebook/import",
        files={"file": ("a.ipynb", b" " * (MAX_BODY + 1000), "text/plain")},
        headers=TOKEN,
    )
    assert bad_path.status_code == 413

    anon = await make_client(_local_config(), signed_in=False, **opts)
    anon_reply = await _upload(anon, b" " * (MAX_BODY + 1))
    assert anon_reply.status_code in (303, 401, 403)
    assert anon_reply.status_code != 413

    off_client = await make_client(
        AdminConfig(key=KEY, notebook=NotebookMode.OFF), **opts
    )
    seen: list[int] = []

    async def counting(scope: Any, receive: Any, send: Any) -> None:
        async def counted() -> dict[str, Any]:
            message = await receive()
            if message["type"] == "http.request":
                seen.append(len(message.get("body", b"")))
            return message

        await off_client.app(scope, counted, send)

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=counting),
        base_url="http://testserver",
        headers=off_client.headers,
    ) as spy:
        off_reply = await _upload(spy, b" " * (MAX_BODY + 1000), headers=TOKEN)
    assert off_reply.status_code == 403
    assert sum(seen) <= MAX_BODY


async def test_the_compressed_ceiling_names_its_limit(
    make_client: Any, options: dict[str, Any]
) -> None:
    cfg = _local_config(
        notebook_limits=NotebookLimits(max_file_compressed=1000)
    )
    client = await make_client(cfg, **options)
    raw = _notebook_file(_code("x = '" + secrets.token_hex(2500) + "'"))
    reply = await _upload(client, raw)
    page = await client.get(reply.headers["location"])
    assert "max_file_compressed" in page.text
    assert "1000 bytes" in page.text


def test_the_boundary_of_the_compressed_ceiling_is_exact() -> None:
    book = json.dumps(
        {
            "nbformat": 4,
            "metadata": {"pad": secrets.token_hex(400)},
            "cells": [],
        }
    )
    size = len(zlib.compress(book.encode()))
    assert (
        read_ipynb(book, NotebookLimits(max_file_compressed=size)) is not None
    )
    with pytest.raises(NotebookError, match="max_file_compressed") as caught:
        read_ipynb(book, NotebookLimits(max_file_compressed=size - 1))
    assert str(size - 1) in str(caught.value)


def test_reader_enforces_cell_output_title_and_compressed_limits() -> None:
    book = {
        "nbformat": 4,
        "metadata": {},
        "cells": [
            _code(
                "1",
                [
                    {
                        "output_type": "execute_result",
                        "execution_count": 1,
                        "metadata": {},
                        "data": {"text/plain": "x" * 50},
                    }
                ],
            )
        ],
    }
    got = read_ipynb(json.dumps(book), NotebookLimits(max_cell_output=10))
    text = got.cells[0].outputs[0]["text"]
    assert text.endswith("(limit 10, max_cell_output)]")
    assert "[text shown 10 of 50 characters" in text
    assert cut(text, 10) == text
    assert got.report.truncated == 1

    titled = {
        "nbformat": 4,
        "metadata": {"beanie": {"title": "T" * 30}},
        "cells": [],
    }
    got_title = read_ipynb(
        json.dumps(titled), NotebookLimits(max_import_title=5)
    )
    assert got_title.title == "TTTTT"
    assert got_title.report.title_cut == 1

    pic_got = read_ipynb(
        _picture_book(_png_bytes(3000)), NotebookLimits(max_cell_output=100)
    )
    note = pic_got.cells[0].outputs[0]["text"]
    assert "max_cell_output" in note
    assert "100 characters" in note

    multi = json.loads(_picture_book("x"))
    first = {
        "output_type": "execute_result",
        "execution_count": 1,
        "metadata": {},
        "data": {"text/plain": "x" * 20},
    }
    multi["cells"][0]["outputs"] = [first, dict(first), dict(first)]
    multi_got = read_ipynb(
        json.dumps(multi), NotebookLimits(max_cell_output=10)
    )
    last = multi_got.cells[0].outputs[-1]["text"]
    assert "max_cell_output" in last
    assert "10 characters" in last


def test_bounds_keep_eight_imports_within_two_gigabytes() -> None:
    top = NotebookLimits(max_upload=256 * MIB)
    assert 8 * top.max_upload == 2048 * MIB
    with pytest.raises(ValidationError, match="max_upload"):
        NotebookLimits(max_upload=256 * MIB + 1)
    NotebookLimits(notebook_import_parallel=8)
    with pytest.raises(ValidationError, match="notebook_import_parallel"):
        NotebookLimits(notebook_import_parallel=9)


# ------------------------------------------------------- parallel imports


def test_parallel_import_setting_config_and_docs(tmp_path: Path) -> None:
    assert NotebookLimits().notebook_import_parallel == 4
    config_cls: Any = AdminConfig
    with pytest.raises(ValidationError, match="notebook_import_parallel"):
        config_cls(notebook_import_parallel=3)

    good = tmp_path / "panel.toml"
    good.write_text(
        "[admin.notebook_limits]\nnotebook_import_parallel = 3\n",
        encoding="utf-8",
    )
    ctx = click.Context(admin_command)
    read_config(ctx, str(good), CONFIG_SPEC)
    assert config_value(ctx, "notebook_import_parallel") == 3
    assert "notebook_import_parallel" not in (ctx.default_map or {})

    old = tmp_path / "old.toml"
    old.write_text("[admin]\nnotebook_import_parallel = 3\n", encoding="utf-8")
    with pytest.raises(click.ClickException, match="notebook_import_parallel"):
        read_config(click.Context(admin_command), str(old), CONFIG_SPEC)

    text = " ".join(
        (DOCS / "admin-config.md").read_text(encoding="utf-8").split()
    )
    assert "`notebook_import_parallel`" in text
    start = text.index("[admin.notebook_limits]")
    assert "notebook_import_parallel" in text[start : start + 1500]
    found = re.search(
        r"notebook_import_parallel\s*=\s*\d+\s*#\s*default\s+(\d+)", text
    )
    assert found is not None
    assert int(found[1]) == NotebookLimits().notebook_import_parallel


@pytest.mark.parametrize("bad", [0, -1, 9])
def test_parallel_import_out_of_bounds_is_refused(bad: int) -> None:
    with pytest.raises(ValidationError, match="notebook_import_parallel"):
        NotebookLimits(notebook_import_parallel=bad)


async def test_parallel_import_limit_refuses_excess_and_frees_slots(
    make_client: Any, options: dict[str, Any]
) -> None:
    opts = options

    one_cfg = _local_config(
        notebook_limits=NotebookLimits(notebook_import_parallel=1)
    )
    client = await make_client(one_cfg, **opts)
    replies = await asyncio.gather(
        *(_upload(client, _big_notebook(i)) for i in range(2))
    )
    assert sorted(r.status_code for r in replies) == [303, 503]
    busy = [r for r in replies if r.status_code == 503][0]
    assert "import busy, try again" in busy.text

    listing = await client.get("/notebook")
    assert listing.text.count('href="/notebook/') == 1

    again = await _upload(client, _big_notebook(9))
    assert again.status_code == 303

    default_client = await make_client(_local_config(), **opts)
    five = await asyncio.gather(
        *(_upload(default_client, _big_notebook(i)) for i in range(5))
    )
    assert sorted(r.status_code for r in five) == [303, 303, 303, 303, 503]


# ---------------------------------------------- pictures & import notices


async def test_picture_rendering_and_invalid_png_rejection(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)

    valid = {
        "output_type": "display_data",
        "metadata": {},
        "data": {"image/png": PNG},
    }
    text = await _imported_page(client, _notebook_file(_code("1", [valid])))
    cells = text.split('class="nb-cells"')[-1]
    assert f'<img class="nb-img" src="data:image/png;base64,{PNG}"' in cells
    assert 'alt="picture output"' in cells
    assert "picture, not shown yet" not in text
    assert "Changed by the import" not in text

    invalid = {
        "output_type": "display_data",
        "metadata": {},
        "data": {"image/png": "not a picture"},
    }
    bad_text = await _imported_page(
        client, _notebook_file(_code("1", [invalid]))
    )
    assert "<img" not in bad_text.split('class="nb-cells"')[-1]
    assert "data:image" not in bad_text


async def test_all_import_report_changes_appear_in_notice(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)

    title_text = await _imported_page(
        client, _notebook_file(_code("1"), title="T" * 300)
    )
    assert "Changed by the import: title cut: 1" in title_text

    cell_text = await _imported_page(
        client, _notebook_file(_code("1"), "not a cell")
    )
    assert (
        "Changed by the import: items of the file that are not cells "
        "skipped: 1"
    ) in cell_text

    out_text = await _imported_page(
        client, _notebook_file(_code("1", ["not an output"]))
    )
    assert (
        "Changed by the import: items that are not outputs skipped: 1"
        in out_text
    )

    error = {
        "output_type": "error",
        "ename": "E",
        "evalue": "v",
        "traceback": ["t"],
    }
    err_text = await _imported_page(
        client, _notebook_file(_code("1", [error, error]))
    )
    assert (
        "Changed by the import: errors replaced (a cell keeps one): 1"
        in err_text
    )

    html = {
        "output_type": "display_data",
        "metadata": {},
        "data": {"text/html": "<b>x</b>"},
    }
    multi_text = await _imported_page(
        client,
        _notebook_file(
            _code("1", [html, html, "not an output"]), "not a cell"
        ),
    )
    assert "outputs removed: 2" in multi_text
    assert "items that are not outputs skipped: 1" in multi_text
    assert "items of the file that are not cells skipped: 1" in multi_text


async def test_a_notice_code_with_unknown_names_or_bad_numbers_is_ignored(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(), **options)
    reply = await _upload(client, _notebook_file(_code("1")))
    base = reply.headers["location"].split("?")[0]
    bad = "imported:evil<b>=3,title_cut=x,skipped_cells=-1,removed=2"
    page = await client.get(base, params={"flash": bad})
    assert "outputs removed: 2" in page.text
    assert "evil" not in page.text
    assert "title cut" not in page.text
    assert "skipped" not in page.text

    nothing = await client.get(base, params={"flash": "imported:evil=1"})
    assert "Imported." in nothing.text
    assert "Changed by the import" not in nothing.text


@pytest.mark.parametrize(
    "number",
    ["%C2%B2", "9" * 5000, "%D9%A3", "1" + "0" * 12, "%EF%BC%92"],
    ids=[
        "superscript",
        "five-thousand-digits",
        "arabic-indic",
        "too-long",
        "fullwidth",
    ],
)
async def test_a_notice_code_with_a_strange_number_is_skipped_not_an_error(
    make_client: Any, options: dict[str, Any], number: str
) -> None:
    client = await make_client(_local_config(), **options)
    reply = await _upload(client, _notebook_file(_code("1")))
    base = reply.headers["location"].split("?")[0]
    page = await client.get(
        f"{base}?flash=imported:removed={number},title_cut=1"
    )
    assert page.status_code == 200
    assert "title cut: 1" in page.text
    assert "outputs removed" not in page.text


@pytest.mark.parametrize(
    "number,shown", [("999999999", True), ("1000000000", False)]
)
async def test_a_notice_number_of_nine_digits_is_taken_and_of_ten_is_not(
    make_client: Any,
    options: dict[str, Any],
    number: str,
    shown: bool,
) -> None:
    client = await make_client(_local_config(), **options)
    reply = await _upload(client, _notebook_file(_code("1")))
    base = reply.headers["location"].split("?")[0]
    page = await client.get(f"{base}?flash=imported:removed={number}")
    assert ("outputs removed: " + number in page.text) is shown
