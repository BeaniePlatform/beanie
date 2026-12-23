import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, Field

from beanie import Document, PydanticObjectId, TimeSeriesConfig, init_beanie
from beanie.exceptions import CollectionWasNotInitialized, NotSupported
from beanie.odm.enums import InspectionStatuses

# --- #1379: Cached to_list ignores length and can truncate later queries ---


class CachedCursorDoc(Document):
    value: int

    class Settings:
        name = "v2_batch_a_cached_cursor"
        use_cache = True
        cache_expiration_time = timedelta(seconds=60)
        cache_capacity = 10


async def test_1379_cached_to_list_respects_length_and_does_not_truncate(db):
    await db.drop_collection(CachedCursorDoc.Settings.name)
    try:
        await init_beanie(database=db, document_models=[CachedCursorDoc])
        for i in range(5):
            await CachedCursorDoc(value=i).insert()

        # First call with length=2 must NOT populate the cache with a truncated list
        first_limited = await CachedCursorDoc.find(
            CachedCursorDoc.value >= 0
        ).to_list(length=2)
        assert len(first_limited) == 2

        # Subsequent full to_list() must return all 5 documents, not the truncated 2
        all_docs = await CachedCursorDoc.find(
            CachedCursorDoc.value >= 0
        ).to_list()
        assert len(all_docs) == 5

        # Subsequent to_list(length=2) must NOT return the cached 5-item list
        second_limited = await CachedCursorDoc.find(
            CachedCursorDoc.value >= 0
        ).to_list(length=2)
        assert len(second_limited) == 2

        # Full to_list() without length still uses cache
        await CachedCursorDoc.find(CachedCursorDoc.value == 0).delete()
        cached_all = await CachedCursorDoc.find(
            CachedCursorDoc.value >= 0
        ).to_list()
        assert len(cached_all) == 5
    finally:
        await db.drop_collection(CachedCursorDoc.Settings.name)


# --- #833: RevisionIdWasChanged with use_revision=True + validate_on_save=True ---


class RevisionValidateDoc(Document):
    name: str
    secret: str = Field(default="default_secret", exclude=True)

    class Settings:
        name = "v2_batch_a_revision_validate"
        use_revision = True
        validate_on_save = True


async def test_833_use_revision_with_validate_on_save(db):
    await db.drop_collection(RevisionValidateDoc.Settings.name)
    try:
        await init_beanie(database=db, document_models=[RevisionValidateDoc])
        doc = RevisionValidateDoc(name="initial", secret="keep_me")
        await doc.insert()
        first_rev = doc.revision_id
        assert first_rev is not None
        assert doc.secret == "keep_me"

        doc.name = "updated"
        await doc.save()
        assert doc.revision_id is not None
        assert doc.revision_id != first_rev
        assert doc.secret == "keep_me"

        second_rev = doc.revision_id
        doc.name = "replaced"
        await doc.replace()
        assert doc.revision_id is not None
        assert doc.revision_id != second_rev
        assert doc.secret == "keep_me"

        reloaded = await RevisionValidateDoc.get(doc.id)
        assert reloaded is not None
        assert reloaded.name == "replaced"
    finally:
        await db.drop_collection(RevisionValidateDoc.Settings.name)


# --- #1246: validate_on_save removes _id of embedded child documents ---


class EmbeddedChildRequiredId(BaseModel):
    id: PydanticObjectId = Field(
        default_factory=PydanticObjectId, alias="_id"
    )
    label: str


class EmbeddedChildOptionalId(BaseModel):
    id: PydanticObjectId | None = Field(default=None, alias="_id")
    label: str


class ParentWithAliasedChild(Document):
    child: EmbeddedChildRequiredId
    opt_child: EmbeddedChildOptionalId

    class Settings:
        name = "v2_batch_a_embedded_alias_id"
        validate_on_save = True


async def test_1246_validate_on_save_preserves_embedded_child_id_alias(db):
    await db.drop_collection(ParentWithAliasedChild.Settings.name)
    try:
        await init_beanie(
            database=db, document_models=[ParentWithAliasedChild]
        )
        child_id = PydanticObjectId()
        opt_id = PydanticObjectId()
        doc = ParentWithAliasedChild(
            child=EmbeddedChildRequiredId(_id=child_id, label="c1"),
            opt_child=EmbeddedChildOptionalId(_id=opt_id, label="o1"),
        )
        await doc.insert()

        assert doc.child.id == child_id
        assert doc.opt_child.id == opt_id

        reloaded = await ParentWithAliasedChild.get(doc.id)
        assert reloaded is not None
        assert reloaded.child.id == child_id
        assert reloaded.opt_child.id == opt_id
    finally:
        await db.drop_collection(ParentWithAliasedChild.Settings.name)


# --- #969: Inheritance fails silently for uninitialized child document classes ---


class UninitRootDoc(Document):
    name: str

    class Settings:
        name = "v2_batch_a_uninit_root"
        is_root = True


class UninitChildDoc(UninitRootDoc):
    extra: str = "x"


async def test_969_uninitialized_child_raises_collection_not_initialized(db):
    await db.drop_collection(UninitRootDoc.Settings.name)
    try:
        # Deliberately initialize only the parent class, not the child
        await init_beanie(database=db, document_models=[UninitRootDoc])

        assert UninitRootDoc.get_settings() is not None

        with pytest.raises(CollectionWasNotInitialized):
            UninitChildDoc.get_settings()

        with pytest.raises(CollectionWasNotInitialized):
            UninitChildDoc(name="child")
    finally:
        await db.drop_collection(UninitRootDoc.Settings.name)


# --- #967: model_dump(exclude=...) crashes when lazy_parse=True ---


class LazyNestedItem(BaseModel):
    x: int


class LazyDumpDoc(Document):
    title: str
    nested: LazyNestedItem

    class Settings:
        name = "v2_batch_a_lazy_dump"


async def test_967_lazy_parse_model_dump_and_model_dump_json(db):
    await db.drop_collection(LazyDumpDoc.Settings.name)
    try:
        await init_beanie(database=db, document_models=[LazyDumpDoc])
        await LazyDumpDoc(title="hello", nested=LazyNestedItem(x=42)).insert()

        docs = await LazyDumpDoc.all(lazy_parse=True).to_list()
        assert len(docs) == 1
        dumped = docs[0].model_dump(exclude={"id"})
        assert dumped == {"title": "hello", "nested": {"x": 42}}

        docs_json = await LazyDumpDoc.all(lazy_parse=True).to_list()
        assert len(docs_json) == 1
        dumped_json = docs_json[0].model_dump_json(exclude={"id"})
        assert json.loads(dumped_json) == {
            "title": "hello",
            "nested": {"x": 42},
        }
    finally:
        await db.drop_collection(LazyDumpDoc.Settings.name)


# --- #1005: Document.save() on a timeseries collection raises NotSupported ---


class TimeSeriesSaveDoc(Document):
    ts: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    val: int

    class Settings:
        name = "v2_batch_a_ts_save"
        timeseries = TimeSeriesConfig(time_field="ts")


async def test_1005_save_on_timeseries_raises_not_supported(db):
    await db.drop_collection(TimeSeriesSaveDoc.Settings.name)
    try:
        await init_beanie(database=db, document_models=[TimeSeriesSaveDoc])
        doc = TimeSeriesSaveDoc(val=1)
        with pytest.raises(NotSupported, match="time-series"):
            await doc.save()

        # insert() continues to work normally
        await doc.insert()
        assert await TimeSeriesSaveDoc.count() == 1
    finally:
        await db.drop_collection(TimeSeriesSaveDoc.Settings.name)


# --- #838: Non-ObjectId IDs crash Document.inspect_collection() ---


class UuidInspectDoc(Document):
    id: UUID = Field(default_factory=uuid4)
    num: int

    class Settings:
        name = "v2_batch_a_uuid_inspect"


async def test_838_inspect_collection_with_non_objectid_id(db):
    await db.drop_collection(UuidInspectDoc.Settings.name)
    try:
        await init_beanie(database=db, document_models=[UuidInspectDoc])
        await UuidInspectDoc(num=1).insert()

        bad_id = str(uuid4())
        await UuidInspectDoc.get_pymongo_collection().insert_one(
            {"_id": bad_id, "num": "not_an_int"}
        )

        result = await UuidInspectDoc.inspect_collection()
        assert result.status == InspectionStatuses.FAIL
        assert len(result.errors) == 1
        assert result.errors[0].document_id == bad_id
    finally:
        await db.drop_collection(UuidInspectDoc.Settings.name)
