"""Feature tests for StoredFile concurrent replace and stale save safety."""

from __future__ import annotations

from typing import Annotated, Any

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import FileRule, StoredFile
from tests.support.database import init

pytestmark = pytest.mark.feature


class MemberProfile(Document):
    name: str
    avatar: Annotated[StoredFile, FileRule(max_size=1_000_000)] = Field(
        default_factory=StoredFile
    )


async def _gridfs_file_count(model: type[Document], file_id: Any) -> int:
    collection = model.get_pymongo_collection()
    files_collection = collection.database[f"{collection.name}_files.files"]
    return await files_collection.count_documents({"_id": file_id})


async def test_single_writer_replace_removes_old_gridfs_file_on_save() -> None:
    """Control: a normal single-writer upload+save still cleans up the old
    GridFS file (a hollow fix that disables flush_stale must fail this)."""
    async with init(MemberProfile):
        profile = await MemberProfile(name="Ann").insert()
        await profile.avatar.upload(b"first", filename="a.txt")
        await profile.save()
        first_id = profile.avatar.id
        assert first_id is not None

        await profile.avatar.upload(b"second", filename="b.txt")
        await profile.save()
        second_id = profile.avatar.id
        assert second_id is not None

        assert await _gridfs_file_count(MemberProfile, first_id) == 0
        assert await _gridfs_file_count(MemberProfile, second_id) == 1
        reloaded = await MemberProfile.get(profile.id)
        assert reloaded is not None
        assert await reloaded.avatar.read() == b"second"


async def test_concurrent_replace_and_stale_save_does_not_lose_referenced_file() -> (
    None
):
    async with init(MemberProfile):
        profile = await MemberProfile(name="Ann").insert()
        await profile.avatar.upload(b"first", filename="a.txt")
        await profile.save()

        copy_a = await MemberProfile.get(profile.id)
        copy_b = await MemberProfile.get(profile.id)
        assert copy_a is not None
        assert copy_b is not None

        # Copy A replaces the file and saves.
        await copy_a.avatar.upload(b"second", filename="b.txt")
        await copy_a.save()

        # Copy B (loaded before A's replace) edits another field and saves.
        copy_b.name = "Ann B."
        await copy_b.save()

        # Copy B's edit must persist and whatever file the stored document
        # references must still be readable in GridFS (never FileMissingError).
        reloaded = await MemberProfile.get(profile.id)
        assert reloaded is not None
        assert reloaded.name == "Ann B."
        assert reloaded.avatar.id is not None
        expected = (
            b"first" if reloaded.avatar.filename == "a.txt" else b"second"
        )
        assert await reloaded.avatar.read() == expected


async def test_concurrent_replace_and_stale_save_survives_remove_orphans() -> (
    None
):
    async with init(MemberProfile):
        profile = await MemberProfile(name="Ann").insert()
        await profile.avatar.upload(b"first", filename="a.txt")
        await profile.save()

        copy_a = await MemberProfile.get(profile.id)
        copy_b = await MemberProfile.get(profile.id)
        assert copy_a is not None
        assert copy_b is not None

        await copy_a.avatar.upload(b"second", filename="b.txt")
        await copy_a.save()

        copy_b.name = "Ann B."
        await copy_b.save()

        await StoredFile.remove_orphans(MemberProfile, older_than=0)

        reloaded = await MemberProfile.get(profile.id)
        assert reloaded is not None
        assert reloaded.name == "Ann B."
        assert reloaded.avatar.id is not None
        expected = (
            b"first" if reloaded.avatar.filename == "a.txt" else b"second"
        )
        assert await reloaded.avatar.read() == expected


async def test_concurrent_uploads_preserve_winning_file_and_clean_orphan() -> (
    None
):
    """When two concurrent copies both upload a new file and save, the winning
    document's file remains readable and remove_orphans cleans the losing one."""
    async with init(MemberProfile):
        profile = await MemberProfile(name="Ann").insert()
        await profile.avatar.upload(b"first", filename="a.txt")
        await profile.save()

        copy_a = await MemberProfile.get(profile.id)
        copy_b = await MemberProfile.get(profile.id)
        assert copy_a is not None
        assert copy_b is not None

        await copy_a.avatar.upload(b"second", filename="b.txt")
        await copy_a.save()
        second_id = copy_a.avatar.id
        assert second_id is not None

        await copy_b.avatar.upload(b"third", filename="c.txt")
        copy_b.name = "Ann B."
        await copy_b.save()

        reloaded = await MemberProfile.get(profile.id)
        assert reloaded is not None
        assert reloaded.name == "Ann B."
        assert reloaded.avatar.filename == "c.txt"
        assert await reloaded.avatar.read() == b"third"

        removed = await StoredFile.remove_orphans(MemberProfile, older_than=0)
        assert removed >= 1
        assert await _gridfs_file_count(MemberProfile, second_id) == 0
        assert await reloaded.avatar.read() == b"third"


async def test_concurrent_replace_and_delete_leaves_clean_empty_field() -> (
    None
):
    """When Copy A replaces the file and Copy B explicitly deletes the field
    and saves, the stored document has an empty field and no broken ref."""
    async with init(MemberProfile):
        profile = await MemberProfile(name="Ann").insert()
        await profile.avatar.upload(b"first", filename="a.txt")
        await profile.save()

        copy_a = await MemberProfile.get(profile.id)
        copy_b = await MemberProfile.get(profile.id)
        assert copy_a is not None
        assert copy_b is not None

        await copy_a.avatar.upload(b"second", filename="b.txt")
        await copy_a.save()

        await copy_b.avatar.delete()
        copy_b.name = "Ann B."
        await copy_b.save()

        reloaded = await MemberProfile.get(profile.id)
        assert reloaded is not None
        assert reloaded.name == "Ann B."
        assert reloaded.avatar.id is None
        await StoredFile.remove_orphans(MemberProfile, older_than=0)


async def test_flush_stale_does_not_delete_file_still_referenced_in_mongodb() -> (
    None
):
    """If the stored document in MongoDB still references a stale file id
    (e.g. a concurrent writer wrote it back before cleanup), flush_stale
    leaves that GridFS file intact."""
    from beanie._odm.fields.stored_file import flush_stale

    async with init(MemberProfile):
        profile = await MemberProfile(name="Ann").insert()
        await profile.avatar.upload(b"first", filename="a.txt")
        await profile.save()
        first_id = profile.avatar.id
        assert first_id is not None

        # Upload a replacement on an unsaved copy so MongoDB still references first_id.
        await profile.avatar.upload(b"second", filename="b.txt")
        await flush_stale(profile)

        assert await _gridfs_file_count(MemberProfile, first_id) == 1
        reloaded = await MemberProfile.get(profile.id)
        assert reloaded is not None
        assert await reloaded.avatar.read() == b"first"
