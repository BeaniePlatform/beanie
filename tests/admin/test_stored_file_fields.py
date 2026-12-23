"""Feature tests: a stored file is sent only from the field that the model declares as a StoredFile."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

import pytest
from bson import ObjectId
from gridfs.asynchronous import AsyncGridFSBucket
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import FileRule, StoredFile
from beanie.platform.admin import AdminConfig
from tests.support.admin import KEY, AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

OWN_ID = ObjectId()
OTHER_ID = ObjectId()


class ScanPart(BaseModel):
    page: Annotated[StoredFile, FileRule(max_size=1000)] = StoredFile()


class Folder(Document):
    owner: str
    part: ScanPart = ScanPart()
    extra: dict[str, Any] = {}

    class Settings:
        name = "sf_folders"


class Locker(Document):
    owner: str
    scan: Annotated[StoredFile, FileRule(max_size=1000)] = Field(
        default=StoredFile(), alias="s"
    )

    class Settings:
        name = "sf_lockers"


class Dossier(Document):
    owner: str
    scan: Annotated[StoredFile, FileRule(max_size=1000)] = StoredFile()
    memo: dict[str, Any] = {}
    spare: Annotated[StoredFile, FileRule(max_size=1000)] | None = None

    class Settings:
        name = "sf_dossiers"


MODELS: tuple[type[Document], ...] = (
    Dossier,
    Folder,
    Locker,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def panel(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await init_on(scratch_db, Dossier, Folder, Locker)
    bucket = AsyncGridFSBucket(scratch_db, bucket_name="sf_dossiers_files")
    own = await bucket.upload_from_stream("own.txt", b"own bytes")
    other = await bucket.upload_from_stream("other.txt", b"closed bytes")
    await scratch_db["sf_dossiers"].insert_many(
        [
            {
                "_id": OWN_ID,
                "owner": "me",
                "scan": {
                    "id": own,
                    "filename": "own.txt",
                    "content_type": "text/plain",
                    "size": 9,
                },
                "memo": {"id": other, "filename": "forged.txt", "size": 1},
            },
            {
                "_id": OTHER_ID,
                "owner": "other",
                "scan": {
                    "id": other,
                    "filename": "other.txt",
                    "content_type": "text/plain",
                    "size": 12,
                },
            },
        ]
    )
    return await make_client(
        AdminConfig(key=KEY), models=[Dossier, Folder, Locker]
    )


async def test_the_declared_stored_file_field_is_sent(
    panel: AdminClient,
) -> None:
    reply = await panel.get(f"/c/sf_dossiers/d/{OWN_ID}/file?path=scan")
    assert reply.status_code == 200
    assert reply.content == b"own bytes"


async def test_a_field_that_is_not_a_stored_file_field_sends_no_file(
    panel: AdminClient,
) -> None:
    reply = await panel.get(f"/c/sf_dossiers/d/{OWN_ID}/file?path=memo")
    assert reply.status_code == 404
    assert b"closed bytes" not in reply.content


async def test_the_document_page_offers_a_download_only_for_the_declared_field(
    panel: AdminClient,
) -> None:
    html = (await panel.get(f"/c/sf_dossiers/d/{OWN_ID}")).text
    assert f"/c/sf_dossiers/d/{OWN_ID}/file?path=scan" in html
    assert "/file?path=memo" not in html


async def test_a_stored_file_nested_in_an_embedded_model_is_sent(
    panel: AdminClient, scratch_db: AsyncDatabase[Any]
) -> None:
    bucket = AsyncGridFSBucket(scratch_db, bucket_name="sf_folders_files")
    file_id = await bucket.upload_from_stream("page.txt", b"page bytes")
    folder = (
        await scratch_db["sf_folders"].insert_one(
            {
                "owner": "me",
                "part": {
                    "page": {
                        "id": file_id,
                        "filename": "page.txt",
                        "content_type": "text/plain",
                        "size": 10,
                    }
                },
                "extra": {"id": file_id, "filename": "forged.txt", "size": 1},
            }
        )
    ).inserted_id
    declared = await panel.get(f"/c/sf_folders/d/{folder}/file?path=part.page")
    assert declared.status_code == 200
    assert declared.content == b"page bytes"
    forged = await panel.get(f"/c/sf_folders/d/{folder}/file?path=extra")
    assert forged.status_code == 404


async def test_the_refusal_of_a_forged_field_says_there_is_no_such_file(
    panel: AdminClient,
) -> None:
    reply = await panel.get(f"/c/sf_dossiers/d/{OWN_ID}/file?path=memo")
    assert reply.status_code == 404
    assert reply.text == "there is no such file"


@pytest.mark.parametrize("path", ["owner.deeper", "nothing", "memo.id"])
async def test_a_path_that_is_no_declared_field_sends_no_file(
    panel: AdminClient, path: str
) -> None:
    reply = await panel.get(f"/c/sf_dossiers/d/{OWN_ID}/file?path={path}")
    assert reply.status_code == 404


async def test_an_optional_stored_file_field_is_sent(
    panel: AdminClient, scratch_db: AsyncDatabase[Any]
) -> None:
    bucket = AsyncGridFSBucket(scratch_db, bucket_name="sf_dossiers_files")
    file_id = await bucket.upload_from_stream("spare.txt", b"spare bytes")
    await scratch_db["sf_dossiers"].update_one(
        {"_id": OWN_ID},
        {
            "$set": {
                "spare": {"id": file_id, "filename": "spare.txt", "size": 11}
            }
        },
    )
    reply = await panel.get(f"/c/sf_dossiers/d/{OWN_ID}/file?path=spare")
    assert reply.status_code == 200
    assert reply.content == b"spare bytes"


@pytest.fixture
async def locker(
    panel: AdminClient, scratch_db: AsyncDatabase[Any]
) -> ObjectId:
    bucket = AsyncGridFSBucket(scratch_db, bucket_name="sf_lockers_files")
    own = await bucket.upload_from_stream("own.txt", b"own bytes")
    other = await bucket.upload_from_stream("other.txt", b"closed bytes")
    return (
        await scratch_db["sf_lockers"].insert_one(
            {
                "owner": "me",
                "s": {"id": own, "filename": "own.txt", "size": 9},
                "scan": {"id": other, "filename": "forged.txt", "size": 1},
            }
        )
    ).inserted_id


async def test_an_aliased_stored_file_field_is_sent_from_its_stored_key(
    panel: AdminClient, locker: ObjectId
) -> None:
    reply = await panel.get(f"/c/sf_lockers/d/{locker}/file?path=s")
    assert reply.status_code == 200
    assert reply.content == b"own bytes"


async def test_a_forged_key_named_like_the_python_field_sends_no_file(
    panel: AdminClient, locker: ObjectId
) -> None:
    reply = await panel.get(f"/c/sf_lockers/d/{locker}/file?path=scan")
    assert reply.status_code == 404
    assert b"closed bytes" not in reply.content


def test_bucket_name_for_matches_model_bucket_name() -> None:
    from beanie._odm.fields.stored_file import bucket_name, bucket_name_for

    assert bucket_name_for("orders") == "orders_files"
    assert bucket_name(Dossier) == bucket_name_for("sf_dossiers")
