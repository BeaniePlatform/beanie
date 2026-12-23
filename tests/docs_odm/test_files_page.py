"""docs/odm/files.md, the part about the facts of a file (BEANI-653): the
examples of the page run as written, and the texts that the page quotes are
the ones of the errors."""

import re
from typing import Annotated

import pytest
from bson import ObjectId
from pydantic import ValidationError

from beanie import Document
from beanie.exceptions import BeanieError, InitError
from beanie.fields import FileRule, StoredFile
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "files.md"


class User(Document):
    name: str
    avatar: Annotated[StoredFile, FileRule(max_size=5_000_000)] = StoredFile()

    class Settings:
        name = "files_page_users"


def section(title: str) -> str:
    text = PAGE.read_text(encoding="utf8")
    start = text.index(f"## {title}")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def python_blocks(text: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", text, re.S)


def comment_after(block: str, marker: str) -> str:
    """The text that follows `marker` in a comment line of the block."""
    for line in block.splitlines():
        if line.startswith(f"# {marker}"):
            return line[len(f"# {marker}") :].strip()
    raise AssertionError(f"no line `# {marker}` in the block")


def test_the_example_of_the_refusal_runs_and_says_what_the_page_says():
    block = python_blocks(section("The facts come from the upload"))[0]
    code = "\n".join(
        line for line in block.splitlines() if not line.startswith("#")
    )
    with pytest.raises(ValidationError) as caught:
        exec(code, {"User": User})
    refusal = caught.value.errors()[0]["ctx"]["error"]
    assert isinstance(refusal, BeanieError)
    assert comment_after(block, "ValidationError:") == refusal.message
    assert refusal.beanie_hint is not None
    assert refusal.beanie_hint.startswith(comment_after(block, "hint:"))


def test_the_example_of_a_row_read_by_hand_runs():
    block = python_blocks(section("The facts come from the upload"))[1]
    row = {
        "name": "Ann",
        "avatar": {
            "id": ObjectId(),
            "filename": "x",
            "content_type": "text/plain",
            "size": 3,
        },
    }
    namespace = {"User": User, "row": row}
    exec(block, namespace)
    assert User.model_validate(row, context={"beanie_stored": True}).avatar


async def test_the_hint_that_the_page_quotes_for_a_field_without_a_rule():
    class NoRule(Document):
        avatar: StoredFile = StoredFile()

        class Settings:
            name = "files_page_no_rule"

    with pytest.raises(InitError) as caught:
        async with init(NoRule):
            pass
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "Add FileRule(max_size=...)" in hint
    assert "`Add FileRule(max_size=...)`" in PAGE.read_text(encoding="utf8")


async def test_the_example_of_the_file_object_of_another_document_runs():
    """The page says that the file object of another document is refused, and
    the example of the page shows it."""
    async with init(User):
        other = await User(name="Ann").insert()
        await other.avatar.upload(b"secret", filename="s.txt")
        block = python_blocks(section("The facts come from the upload"))[2]
        code = "\n".join(
            line for line in block.splitlines() if not line.startswith("#")
        )
        with pytest.raises(ValidationError) as caught:
            exec(code, {"User": User, "other": other})
        refusal = caught.value.errors()[0]["ctx"]["error"]
        assert comment_after(block, "ValidationError:") == refusal.message


async def test_a_copy_of_a_document_with_a_file_is_refused_as_the_page_says():
    """The page says that `model_copy()` and a deep copy of a document that
    holds a file are refused at `insert()`: the file belongs to the first
    document."""
    from copy import deepcopy

    from beanie.exceptions import ModelError

    async with init(User):
        original = await User(name="Ann").insert()
        await original.avatar.upload(b"secret", filename="s.txt")
        await original.save()
        text = section("The facts come from the upload")
        assert "model_copy()" in text
        assert "deepcopy" in text
        for made in (original.model_copy(), deepcopy(original)):
            made.id = None
            with pytest.raises(ModelError) as caught:
                await made.insert()
            assert "id is set by upload, not by input" in caught.value.message
            assert caught.value.beanie_hint is not None
        assert await original.avatar.read() == b"secret"


def test_the_orphans_section_says_what_the_call_covers():
    text = section("Orphans")
    assert "remove_orphans(Car)" in text
    assert "whole family" in text
    assert "CollectionNotInitializedError" in text
    assert "remove_orphans(User)" in text


async def test_the_read_fastapi_streaming_response_example_runs_over_asgi():
    """The FastAPI StreamingResponse example in the Read section runs over real
    ASGI and streams the exact uploaded bytes after the route handler returns."""
    import gc

    import httpx2
    from fastapi import FastAPI

    app = FastAPI()
    block = python_blocks(section("Read"))[1]
    exec(block, {"app": app, "User": User})

    payload = b"\x89PNG\r\n\x1a\n" + (b"docs-streaming-example-" * 512)
    async with init(User):
        user = await User(name="Ann").insert()
        await user.avatar.upload(payload, filename="me.png")
        await user.save()
        user_id = str(user.id)
        del user
        gc.collect()

        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            response = await client.get(f"/users/{user_id}/avatar")

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content == payload
