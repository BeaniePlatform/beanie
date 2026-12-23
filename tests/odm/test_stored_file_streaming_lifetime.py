"""Lifetime tests for StoredFile.stream() and read() after parent Document GC.

A route handler returning `StreamingResponse(user.avatar.stream(), ...)` drops
its local `user` reference before ASGI begins iterating the stream. Reading or
streaming a bound StoredFile must keep working after the parent document is
garbage-collected, without introducing a reference cycle on the document.
"""

import gc
import io
import weakref
from typing import Annotated

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from gridfs.asynchronous import AsyncGridFSBucket
from pydantic import Field

from beanie import Document
from beanie.exceptions import FileMissingError, FileNotAttachedError
from beanie.fields import FileRule, PydanticObjectId, StoredFile
from tests.support.database import init

pytestmark = pytest.mark.feature


class Member(Document):
    name: str
    avatar: Annotated[StoredFile, FileRule(max_size=5_000_000)] = Field(
        default_factory=StoredFile
    )


async def _fetch_member(member_id: PydanticObjectId) -> Member:
    member = await Member.get(member_id)
    assert member is not None
    return member


async def test_stream_survives_after_document_is_garbage_collected() -> None:
    payload = b"\x89PNG\r\n\x1a\n" + (b"beanie-stream-chunk-" * 20_000)

    async with init(Member):
        member = await Member(name="Ann").insert()
        await member.avatar.upload(
            payload, filename="avatar.png", content_type="image/png"
        )
        await member.save()
        member_id = member.id
        assert member_id is not None
        del member
        gc.collect()

        loaded = await Member.get(member_id)
        assert loaded is not None
        loaded_ref = weakref.ref(loaded)
        gen = loaded.avatar.stream()
        del loaded
        gc.collect()
        assert loaded_ref() is None

        chunks = [chunk async for chunk in gen]
        assert b"".join(chunks) == payload


async def test_carried_stored_file_read_head_stream_and_download_survive_gc() -> (
    None
):
    payload = b"\x89PNG\r\n\x1a\n" + b"carried-stored-file-body" * 512

    async with init(Member):
        member = await Member(name="Ben").insert()
        await member.avatar.upload(
            payload, filename="photo.png", content_type="image/png"
        )
        await member.save()
        member_id = member.id
        assert member_id is not None
        del member
        gc.collect()

        loaded = await Member.get(member_id)
        assert loaded is not None
        loaded_ref = weakref.ref(loaded)
        avatar = loaded.avatar
        del loaded
        gc.collect()
        assert loaded_ref() is None

        assert await avatar.read() == payload
        assert await avatar.head(16) == payload[:16]
        assert b"".join([piece async for piece in avatar.stream()]) == payload

        sink = io.BytesIO()
        await avatar.download_to(sink)
        assert sink.getvalue() == payload


async def test_one_liner_get_then_read_and_stream_succeeds() -> None:
    payload = b"one-liner-avatar-bytes"

    async with init(Member):
        member = await Member(name="Cara").insert()
        await member.avatar.upload(payload, filename="cara.bin")
        await member.save()
        member_id = member.id
        assert member_id is not None

        assert await (await _fetch_member(member_id)).avatar.read() == payload
        streamed = [
            piece
            async for piece in (await _fetch_member(member_id)).avatar.stream()
        ]
        assert b"".join(streamed) == payload


async def test_fastapi_streaming_response_returns_full_file_after_handler_returns() -> (
    None
):
    payload = b"\x89PNG\r\n\x1a\n" + (b"fastapi-avatar-data-" * 15_000)

    app = FastAPI()

    @app.get("/members/{member_id}/avatar")
    async def get_avatar(member_id: str) -> StreamingResponse:
        member = await Member.get(member_id)
        assert member is not None
        response = StreamingResponse(
            member.avatar.stream(),
            media_type=member.avatar.content_type,
        )
        del member
        gc.collect()
        return response

    async with init(Member):
        member = await Member(name="Dana").insert()
        await member.avatar.upload(
            payload, filename="dana.png", content_type="image/png"
        )
        await member.save()
        member_id = str(member.id)
        del member
        gc.collect()

        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            response = await client.get(f"/members/{member_id}/avatar")

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content == payload


async def test_bound_stored_file_does_not_create_reference_cycle_with_document() -> (
    None
):
    async with init(Member):
        member = await Member(name="Eli").insert()
        await member.avatar.upload(b"cycle-check", filename="eli.txt")
        await member.save()
        member_id = member.id
        assert member_id is not None

        # Without gc.collect(): a strong reference cycle between Document and
        # StoredFile would keep `member` alive under CPython refcounting.
        member_ref = weakref.ref(member)
        del member
        assert member_ref() is None

        # Holding the StoredFile field must not keep its parent Document alive.
        loaded = await Member.get(member_id)
        assert loaded is not None
        loaded_ref = weakref.ref(loaded)
        avatar = loaded.avatar
        del loaded
        gc.collect()
        assert loaded_ref() is None
        assert avatar.filename == "eli.txt"


async def test_carried_stored_file_missing_gridfs_file_raises_file_missing_error_after_gc() -> (
    None
):
    async with init(Member):
        member = await Member(name="Fay").insert()
        await member.avatar.upload(b"vanishing-bytes", filename="fay.bin")
        await member.save()
        member_id = member.id
        file_id = member.avatar.id
        assert member_id is not None
        assert file_id is not None

        collection = Member.get_pymongo_collection()
        bucket = AsyncGridFSBucket(
            collection.database, bucket_name=f"{collection.name}_files"
        )
        await bucket.delete(file_id)

        loaded = await Member.get(member_id)
        assert loaded is not None
        loaded_ref = weakref.ref(loaded)
        avatar = loaded.avatar
        del loaded
        gc.collect()
        assert loaded_ref() is None

        with pytest.raises(FileMissingError) as read_caught:
            await avatar.read()
        assert str(file_id) in str(read_caught.value)
        assert read_caught.value.beanie_hint is not None
        assert "upload" in read_caught.value.beanie_hint.lower()
        assert read_caught.value.collection == collection.name
        assert read_caught.value.document_id == member_id
        assert read_caught.value.field == "avatar"

        with pytest.raises(FileMissingError) as stream_caught:
            async for _ in avatar.stream():
                pass
        assert str(file_id) in str(stream_caught.value)
        assert stream_caught.value.beanie_hint is not None
        assert "upload" in stream_caught.value.beanie_hint.lower()
        assert stream_caught.value.collection == collection.name
        assert stream_caught.value.document_id == member_id
        assert stream_caught.value.field == "avatar"


async def test_carried_empty_stored_file_raises_file_not_attached_error_after_gc() -> (
    None
):
    async with init(Member):
        member = await Member(name="Gus").insert()
        member_id = member.id
        assert member_id is not None
        collection = Member.get_pymongo_collection()

        loaded = await Member.get(member_id)
        assert loaded is not None
        loaded_ref = weakref.ref(loaded)
        avatar = loaded.avatar
        del loaded
        gc.collect()
        assert loaded_ref() is None

        with pytest.raises(FileNotAttachedError) as read_caught:
            await avatar.read()
        assert "no file" in str(read_caught.value).lower()
        assert read_caught.value.beanie_hint is not None
        assert "upload()" in read_caught.value.beanie_hint
        assert read_caught.value.collection == collection.name
        assert read_caught.value.document_id == member_id
        assert read_caught.value.field == "avatar"

        with pytest.raises(FileNotAttachedError) as stream_caught:
            async for _ in avatar.stream():
                pass
        assert "no file" in str(stream_caught.value).lower()
        assert stream_caught.value.beanie_hint is not None
        assert "upload()" in stream_caught.value.beanie_hint
        assert stream_caught.value.collection == collection.name
        assert stream_caught.value.document_id == member_id
        assert stream_caught.value.field == "avatar"


async def test_unbound_stored_file_still_raises_file_not_attached_error() -> (
    None
):
    orphan = StoredFile()

    with pytest.raises(FileNotAttachedError) as read_caught:
        await orphan.read()
    assert "not the field of a document" in str(read_caught.value)
    assert read_caught.value.beanie_hint is not None
    assert "user.avatar.upload" in read_caught.value.beanie_hint

    with pytest.raises(FileNotAttachedError) as stream_caught:
        async for _ in orphan.stream():
            pass
    assert "not the field of a document" in str(stream_caught.value)


async def test_mutating_carried_stored_file_after_gc_raises_file_not_attached_error() -> (
    None
):
    async with init(Member):
        member = await Member(name="Hana").insert()
        await member.avatar.upload(b"hana-bytes", filename="hana.txt")
        await member.save()
        member_id = member.id
        assert member_id is not None
        collection = Member.get_pymongo_collection()

        loaded = await Member.get(member_id)
        assert loaded is not None
        loaded_ref = weakref.ref(loaded)
        avatar = loaded.avatar
        del loaded
        gc.collect()
        assert loaded_ref() is None

        with pytest.raises(FileNotAttachedError) as upload_caught:
            await avatar.upload(b"new-bytes", filename="new.txt")
        assert "document of this file is gone" in str(upload_caught.value)
        assert upload_caught.value.beanie_hint is not None
        assert "document" in upload_caught.value.beanie_hint.lower()
        assert upload_caught.value.collection == collection.name
        assert upload_caught.value.document_id == member_id
        assert upload_caught.value.field == "avatar"

        with pytest.raises(FileNotAttachedError) as delete_caught:
            await avatar.delete()
        assert "document of this file is gone" in str(delete_caught.value)
        assert delete_caught.value.beanie_hint is not None


async def test_replacing_and_deleting_document_cleans_up_bucket_files() -> (
    None
):
    async with init(Member):
        member = await Member(name="Ivan").insert()
        await member.avatar.upload(b"first-version", filename="v1.txt")
        await member.save()
        first_id = member.avatar.id
        assert first_id is not None

        # Replacing and saving flushes the stale file via bucket_of(document).
        await member.avatar.upload(b"second-version", filename="v2.txt")
        await member.save()
        second_id = member.avatar.id
        assert second_id is not None

        collection = Member.get_pymongo_collection()
        files_coll = collection.database[f"{collection.name}_files.files"]
        assert await files_coll.count_documents({"_id": first_id}) == 0
        assert await files_coll.count_documents({"_id": second_id}) == 1

        # Deleting the document releases its stored file via bucket_of(document).
        await member.delete()
        assert await files_coll.count_documents({"_id": second_id}) == 0
