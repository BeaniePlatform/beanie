"""Feature tests for native uuid.UUID values in view pipelines: InitError with
hint when the client has no uuidRepresentation, and success with
uuidRepresentation='standard' or bson.Binary.from_uuid."""

import uuid
from typing import Any

import bson
import pytest
from bson import Binary
from pymongo import AsyncMongoClient

from beanie import Document, View
from beanie.exceptions import InitError, ViewNotInitializedError
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature

DEVICE_UUID = uuid.UUID("12345678-1234-5678-1234-567812345678")


class Device(Document):
    label: str = ""


class NativeUuidDeviceView(View):
    label: str

    class Settings:
        name = "native_uuid_device_view"
        source = Device
        pipeline = [{"$match": {"label": "alpha", "device_uuid": DEVICE_UUID}}]


class BinaryUuidDeviceView(View):
    label: str

    class Settings:
        name = "binary_uuid_device_view"
        source = Device
        pipeline = [
            {
                "$match": {
                    "label": "alpha",
                    "device_uuid": Binary.from_uuid(DEVICE_UUID),
                }
            }
        ]


async def test_guard_driver_rejects_native_uuid_by_default() -> None:
    # T-12: when this test turns red, the driver accepts native uuid.UUID by
    # default; remove the view InitError guard and this test.
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    try:
        options = client.codec_options
        with pytest.raises(
            ValueError, match=r"cannot encode native uuid\.UUID"
        ):
            bson.encode({"device_uuid": DEVICE_UUID}, codec_options=options)
    finally:
        await client.close()


async def test_native_uuid_without_uuid_representation_raises_init_error() -> (
    None
):
    async with scratch_database("view_native_uuid") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, Device, NativeUuidDeviceView)

        error = caught.value
        assert isinstance(error, ValueError)
        assert "NativeUuidDeviceView" in str(error)
        assert "uuidRepresentation" in (error.beanie_hint or "")
        assert "Binary" in (error.beanie_hint or "")
        assert isinstance(error.__cause__, ValueError)
        with pytest.raises(ViewNotInitializedError):
            NativeUuidDeviceView.beanie_model.settings


async def test_native_uuid_succeeds_with_standard_uuid_representation() -> (
    None
):
    name = unique_database_name("view_uuid_std")
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), uuidRepresentation="standard"
    )
    try:
        database = client[name]
        await init_on(database, Device, NativeUuidDeviceView)

        assert (
            "native_uuid_device_view" in await database.list_collection_names()
        )
        assert await NativeUuidDeviceView.find().to_list() == []
    finally:
        await client.drop_database(name)
        await client.close()


async def test_binary_from_uuid_succeeds_without_uuid_representation() -> None:
    async with scratch_database("view_uuid_bin") as database:
        await init_on(database, Device, BinaryUuidDeviceView)

        assert (
            "binary_uuid_device_view" in await database.list_collection_names()
        )
        assert await BinaryUuidDeviceView.find().to_list() == []
