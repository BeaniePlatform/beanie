"""Completeness tests for beanie._odm.utils behavioral branches."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import bson
import pytest
from pydantic import BaseModel, Field, field_validator, model_validator
from pymongo.errors import DuplicateKeyError, OperationFailure

from beanie import Document, View
from beanie._odm.utils.class_cache import ClassCache
from beanie._odm.utils.core_loader import check_core_version
from beanie._odm.utils.driver_options import (
    for_command,
    refuse_unknown_arguments,
    wrapping_unknown_options,
)
from beanie._odm.utils.error_text import public_text, scrub_public_text
from beanie._odm.utils.field_shapes import PLAIN, shape_of
from beanie._odm.utils.init.model_checks import check_id_annotation
from beanie._odm.utils.parsing import parse_obj
from beanie._odm.utils.present import present
from beanie._odm.utils.typing import (
    find_path,
    get_path,
    holds_in_dict,
    set_path,
)
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    InitError,
    MissingDependencyError,
    ModelError,
    QueryError,
    StateError,
    UsageError,
)
from beanie.fields import FileRule, Indexed, SearchIndex, Sensitive, StoredFile
from beanie.queue import Task
from tests.support.database import init

pytestmark = pytest.mark.feature


# ---------------------------------------------------------------------------
# Module-level models (each test group owns its own models)
# ---------------------------------------------------------------------------


class SampleRecord(BaseModel):
    title: str
    count: int = 0


class PlainSummary(BaseModel):
    label: str


class ConflictingRenamedKeyDoc(Document):
    title: str

    class Settings:
        class_id = "_kind"
        class_key = "_type"


class DuplicateSearchIndexDoc(Document):
    title: str

    class Settings:
        search_indexes = [
            SearchIndex(name="dup_idx", dynamic=True),
            SearchIndex(name="dup_idx", dynamic=True),
        ]


class ExplicitRevisionAliasDoc(Document):
    title: str
    beanie_revision_id: UUID | None = Field(
        default=None, alias="custom_rev_alias", exclude=True
    )

    class Settings:
        use_revision = True


class FamilyRootDoc(Document):
    title: str

    class Settings:
        is_root = True
        use_revision = True
        revision_key = "_rev_root"


class FamilyChildDifferentRevDoc(FamilyRootDoc):
    detail: str = ""

    class Settings(FamilyRootDoc.Settings):
        revision_key = "_rev_child"


class StoredFileWithoutRuleDoc(Document):
    attachment: StoredFile = StoredFile()


class StoredFileZeroLimitDoc(Document):
    attachment: Annotated[StoredFile, FileRule(max_size=0)] = StoredFile()


class BadSettingsTask(Task):
    payload: str

    class Settings:
        name = "bad_settings_tasks"


class GoodSettingsTask(Task):
    payload: str

    class Settings(Task.Settings):
        name = "good_settings_tasks"


class CachedViewSourceDoc(Document):
    title: str
    score: int


class CachedDocumentSourceView(View):
    title: str

    class Settings:
        source = CachedViewSourceDoc
        pipeline = [{"$project": {"title": 1}}]
        use_cache = True


class TrackedRootDoc(Document):
    title: str

    class Settings:
        is_root = True
        use_state_management = True


class TrackedBranchDoc(TrackedRootDoc):
    branch_code: str = "main"


class UninitializedParseDoc(Document):
    title: str


class QueryCheckDoc(Document):
    title: str
    score: int = 0


class RawFallbackDoc(Document):
    title: str
    marker: Any = None
    amount: Decimal = Decimal("0")


class RawPlanRootDoc(Document):
    title: str
    amount: Decimal = Decimal("1.50")

    class Settings:
        is_root = True


class RawPlanChildValidatorDoc(RawPlanRootDoc):
    @field_validator("amount", mode="before")
    @classmethod
    def coerce_amount(cls, value: Any) -> Any:
        if isinstance(value, bson.Decimal128):
            return value.to_decimal()
        return value


class RawPlanChildModelValidatorDoc(RawPlanRootDoc):
    @model_validator(mode="before")
    @classmethod
    def normalize_row(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(
            data.get("amount"), bson.Decimal128
        ):
            return {**data, "amount": data["amount"].to_decimal()}
        return data


class MixinWithoutFields:
    marker_tag = "mixin"


class PristineParentDoc(Document):
    title: str = "default_title"
    quantity: int = 7


class SensitiveIndexedDoc(Document):
    secret: Sensitive[str]
    slug: Annotated[str, Indexed(unique=True)]


# ---------------------------------------------------------------------------
# 1. ClassCache (beanie/_odm/utils/class_cache.py)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_class_cache_stores_counts_and_ignores_unweakrefable_keys() -> None:
    cache: ClassCache[str] = ClassCache()
    assert len(cache) == 0

    cache.put(SampleRecord, "plan-a")
    assert len(cache) == 1
    assert cache.get(SampleRecord) == "plan-a"

    # Built-in non-weakrefable instance triggers TypeError inside WeakKeyDictionary
    unweakrefable: Any = object()
    cache.put(unweakrefable, "ignored")
    assert len(cache) == 1
    assert cache.get(unweakrefable) is None
    cache.forget(unweakrefable)
    assert len(cache) == 1

    cache.forget(SampleRecord)
    assert len(cache) == 0
    assert cache.get(SampleRecord) is None


# ---------------------------------------------------------------------------
# 2. core_loader (beanie/_odm/utils/core_loader.py)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_check_core_version_rejects_malformed_major_and_patch_mismatches() -> (
    None
):
    with pytest.raises(MissingDependencyError) as malformed:
        check_core_version("not-a-version", required=(0, 9, 9))
    assert "not-a-version" in str(malformed.value)
    assert malformed.value.beanie_hint is not None
    assert ">=0.9.9,<0.10" in malformed.value.beanie_hint

    with pytest.raises(MissingDependencyError) as major_mismatch:
        check_core_version("2.5.5", required=(1, 2, 3))
    assert ">=1.2.3,<2" in str(major_mismatch.value)
    assert major_mismatch.value.beanie_hint is not None
    assert ">=1.2.3,<2" in major_mismatch.value.beanie_hint

    with pytest.raises(MissingDependencyError) as patch_too_old:
        check_core_version("0.9.1", required=(0, 9, 9))
    assert "0.9.1" in str(patch_too_old.value)
    assert patch_too_old.value.beanie_hint is not None

    with pytest.raises(MissingDependencyError) as minor_too_old:
        check_core_version("1.1.9", required=(1, 2, 0))
    assert ">=1.2.0,<2" in str(minor_too_old.value)

    # Matching major >= 1 and newer minor/patch succeeds
    check_core_version("1.3.0", required=(1, 2, 3))


# ---------------------------------------------------------------------------
# 3. present (beanie/_odm/utils/present.py)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_present_returns_value_or_raises_state_error_with_hint() -> None:
    assert present("active", "collection") == "active"

    with pytest.raises(StateError) as exc_info:
        present(None, "collection")
    assert "collection is not set" in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None
    assert "init_beanie()" in exc_info.value.beanie_hint


# ---------------------------------------------------------------------------
# 4. error_text (beanie/_odm/utils/error_text.py)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_scrub_public_text_truncates_and_redacts_secrets() -> None:
    long_text = "x" * 60
    truncated = scrub_public_text(long_text, max_length=20)
    assert len(truncated) == 20
    assert truncated == ("x" * 17) + "..."

    err = BeanieError(
        "provider failed with token sk-1234567890abcdef1234 while syncing data",
        hint="Check credentials and retry the request.",
    )
    rendered = public_text(err, max_length=45)
    assert "sk-1234567890abcdef1234" not in rendered
    assert "[key]" in rendered
    assert len(rendered) == 45
    assert rendered.endswith("...")


# ---------------------------------------------------------------------------
# 5. driver_options (beanie/_odm/utils/driver_options.py)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_for_command_converts_sequence_hint_to_dict() -> None:
    converted = for_command(
        {"hint": [("title", 1), ("score", -1)], "max_time_ms": 250}
    )
    assert converted == {
        "hint": {"title": 1, "score": -1},
        "maxTimeMS": 250,
    }


@pytest.mark.unit
def test_refuse_unknown_arguments_allows_var_keyword_callable() -> None:
    def driver_accepts_all(filter_doc: dict[str, Any], **kwargs: Any) -> None:
        return None

    refuse_unknown_arguments(
        driver_accepts_all,
        {"future_option": True},
        where="find()",
        own={"filter_doc"},
    )


@pytest.mark.unit
def test_wrapping_unknown_options_handles_wrapped_server_refusal_and_non_driver_type_error() -> (
    None
):
    server_err = OperationFailure(
        "BSON field 'update.unknownOpt' is an unknown field.",
        code=40415,
    )
    wrapped_beanie = BeanieError("write failed", hint="retry")
    wrapped_beanie.__cause__ = server_err

    with (
        pytest.raises(QueryError) as exc_info,
        wrapping_unknown_options("update()", {"unknownOpt": 1}),
    ):
        raise wrapped_beanie
    assert "'unknownOpt'" in str(exc_info.value)
    assert exc_info.value.__cause__ is server_err
    assert exc_info.value.beanie_hint is not None

    with (
        pytest.raises(TypeError, match="user bug"),
        wrapping_unknown_options("find()", {"batch_size": 10}),
    ):
        raise TypeError("user bug")


# ---------------------------------------------------------------------------
# 6. init/shared.py & init/search_indexes.py & init/stored_key_fields.py
# ---------------------------------------------------------------------------


async def test_init_rejects_conflicting_old_and_new_setting_names() -> None:
    with pytest.raises(ModelError) as exc_info:
        async with init(ConflictingRenamedKeyDoc):
            pass
    assert "class_id" in str(exc_info.value)
    assert "class_key" in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None
    assert "class_key" in exc_info.value.beanie_hint


async def test_init_rejects_duplicate_search_index_names() -> None:
    with pytest.raises(ModelError) as exc_info:
        async with init(DuplicateSearchIndexDoc):
            pass
    assert "Settings.search_indexes" in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None
    assert "own name" in exc_info.value.beanie_hint


async def test_init_rejects_explicit_alias_on_hidden_revision_field() -> None:
    with pytest.raises(InitError) as exc_info:
        async with init(ExplicitRevisionAliasDoc):
            pass
    assert "custom_rev_alias" in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None
    assert "revision_key" in exc_info.value.beanie_hint


async def test_init_rejects_mismatched_revision_key_in_same_family() -> None:
    with pytest.raises(InitError) as exc_info:
        async with init(FamilyRootDoc, FamilyChildDifferentRevDoc):
            pass
    assert "_rev_root" in str(exc_info.value)
    assert "_rev_child" in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None
    assert "revision_key" in exc_info.value.beanie_hint


# ---------------------------------------------------------------------------
# 7. init/model_checks.py (StoredFile rules, Task.Settings, check_id_annotation)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_check_id_annotation_skips_model_without_id_field() -> None:
    check_id_annotation(PlainSummary)


async def test_init_rejects_stored_file_without_rule_or_non_positive_limit() -> (
    None
):
    with pytest.raises(InitError) as missing_rule:
        async with init(StoredFileWithoutRuleDoc):
            pass
    assert "has no FileRule" in str(missing_rule.value)
    assert missing_rule.value.beanie_code == "stored_file_rule_missing"
    assert missing_rule.value.beanie_hint is not None

    with pytest.raises(InitError) as zero_limit:
        async with init(StoredFileZeroLimitDoc):
            pass
    assert "max_size=0" in str(zero_limit.value)
    assert zero_limit.value.beanie_code == "stored_file_rule_missing"
    assert zero_limit.value.beanie_hint is not None


async def test_init_enforces_task_settings_inheritance() -> None:
    with pytest.raises(InitError) as exc_info:
        async with init(BadSettingsTask):
            pass
    assert "Task.Settings" in str(exc_info.value)
    assert exc_info.value.beanie_code == "task_settings_not_inherited"
    assert exc_info.value.beanie_hint is not None

    async with init(GoodSettingsTask):
        created = await GoodSettingsTask(payload="ok").insert()
        assert created.id is not None


# ---------------------------------------------------------------------------
# 8. init/shared.py (View with Document source and cache enabled)
# ---------------------------------------------------------------------------


async def test_cached_view_with_document_class_source_reads_and_invalidates() -> (
    None
):
    async with init(CachedViewSourceDoc, CachedDocumentSourceView):
        await CachedViewSourceDoc(title="alpha", score=10).insert()
        first = await CachedDocumentSourceView.find_all().to_list()
        assert [row.title for row in first] == ["alpha"]

        await CachedViewSourceDoc(title="beta", score=20).insert()
        second = await CachedDocumentSourceView.find_all().to_list()
        assert sorted(row.title for row in second) == ["alpha", "beta"]


# ---------------------------------------------------------------------------
# 9. parsing.py (inherited root with state management & uninitialized parse_obj)
# ---------------------------------------------------------------------------


async def test_inherited_root_document_records_state_snapshot_on_read() -> (
    None
):
    async with init(TrackedRootDoc, TrackedBranchDoc):
        root = await TrackedRootDoc(title="base").insert()
        loaded = await TrackedRootDoc.get(root.id)
        assert loaded is not None
        assert type(loaded) is TrackedRootDoc
        assert not loaded.beanie_state.is_changed
        loaded.title = "updated"
        assert loaded.beanie_state.is_changed


@pytest.mark.unit
def test_parse_obj_on_uninitialized_document_raises_not_initialized() -> None:
    with pytest.raises(CollectionNotInitializedError) as exc_info:
        parse_obj(UninitializedParseDoc, {"title": "standalone"})
    assert "UninitializedParseDoc" in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None


# ---------------------------------------------------------------------------
# 10. query_checks.py (non-bool flags, non-mapping nesting_depths_per_field)
# ---------------------------------------------------------------------------


async def test_find_rejects_non_bool_flags_and_non_mapping_nesting_depths() -> (
    None
):
    async with init(QueryCheckDoc):
        bad_flag_value: Any = "yes"
        with pytest.raises(UsageError) as bad_flag:
            QueryCheckDoc.find(ignore_cache=bad_flag_value)
        assert "ignore_cache=" in str(bad_flag.value)
        assert bad_flag.value.beanie_hint is not None

        bad_depths_value: Any = "invalid"
        with pytest.raises(UsageError) as bad_depths:
            QueryCheckDoc.find(nesting_depths_per_field=bad_depths_value)
        assert "nesting_depths_per_field=" in str(bad_depths.value)
        assert bad_depths.value.beanie_hint is not None


# ---------------------------------------------------------------------------
# 11. raw_decode.py (DecodeFallback on rare BSON type & family plan mismatch)
# ---------------------------------------------------------------------------


async def test_raw_decoder_falls_back_to_bson_decode_for_minkey_and_family_mismatch() -> (
    None
):
    async with init(RawFallbackDoc):
        collection = RawFallbackDoc.get_pymongo_collection()
        inserted = await collection.insert_one(
            {
                "title": "rare",
                "marker": bson.MinKey(),
                "amount": bson.Decimal128("12.34"),
            }
        )
        loaded = await RawFallbackDoc.get(inserted.inserted_id)
        assert loaded is not None
        assert loaded.title == "rare"
        assert isinstance(loaded.marker, bson.MinKey)
        assert loaded.amount == Decimal("12.34")

    async with init(RawPlanRootDoc, RawPlanChildValidatorDoc):
        child = await RawPlanChildValidatorDoc(
            title="validated", amount=Decimal("9.95")
        ).insert()
        found = await RawPlanRootDoc.find_all(with_children=True).to_list()
        assert len(found) == 1
        assert isinstance(found[0], RawPlanChildValidatorDoc)
        assert found[0].id == child.id
        assert found[0].amount == Decimal("9.95")

    async with init(RawPlanRootDoc, RawPlanChildModelValidatorDoc):
        child_model = await RawPlanChildModelValidatorDoc(
            title="model-validated", amount=Decimal("4.25")
        ).insert()
        found_model = await RawPlanRootDoc.find_all(
            with_children=True
        ).to_list()
        assert len(found_model) == 1
        assert isinstance(found_model[0], RawPlanChildModelValidatorDoc)
        assert found_model[0].id == child_model.id
        assert found_model[0].amount == Decimal("4.25")


# ---------------------------------------------------------------------------
# 12. pristine.py (subclassing initialized Document with non-model mixin)
# ---------------------------------------------------------------------------


async def test_subclass_defined_after_init_with_mixin_keeps_real_defaults() -> (
    None
):
    async with init(PristineParentDoc):

        class LateChildDoc(MixinWithoutFields, PristineParentDoc):
            extra_label: str = "late"

        instance = LateChildDoc()
        assert instance.title == "default_title"
        assert instance.quantity == 7
        assert instance.extra_label == "late"


# ---------------------------------------------------------------------------
# 13. typing.py (find_path/get_path/set_path missing intermediate & holds_in_dict)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_path_helpers_return_missing_on_non_container_intermediate_and_holds_in_dict() -> (
    None
):
    sample = SampleRecord(title="item", count=5)
    assert find_path(sample, "missing.leaf") == (False, None)
    assert get_path(sample, "count.leaf") is None
    assert set_path(sample, "missing.leaf", 1) is False
    assert set_path(sample, "count.leaf", 1) is False

    assert holds_in_dict(dict[str, SampleRecord], PlainSummary) is False
    assert holds_in_dict(dict[str, SampleRecord], SampleRecord) is True
    assert holds_in_dict(list[dict[str, SampleRecord]], SampleRecord) is True


# ---------------------------------------------------------------------------
# 14. sensitive_namespaces.py (non-sensitive duplicate key is NOT redacted)
# ---------------------------------------------------------------------------


async def test_duplicate_key_on_non_sensitive_index_keeps_value_visible() -> (
    None
):
    async with init(SensitiveIndexedDoc):
        await SensitiveIndexedDoc(
            secret=Sensitive("top-secret-val"), slug="unique-slug"
        ).insert()
        with pytest.raises(DuplicateKeyError) as exc_info:
            await SensitiveIndexedDoc(
                secret=Sensitive("other-secret"), slug="unique-slug"
            ).insert()
        cause = exc_info.value.__cause__
        assert cause is not None
        assert "unique-slug" in str(cause)
        assert "hidden: Sensitive" not in str(cause)


# ---------------------------------------------------------------------------
# 15. field_shapes.py (None annotation and unresolved Link target)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_shape_of_handles_none_and_unresolved_link_target() -> None:
    from typing import ForwardRef

    from beanie.fields import Link

    seen: list[type] = []
    unresolved: Any = ForwardRef("NoSuchTargetModel")
    assert shape_of(None, seen.append) == PLAIN
    assert shape_of(type(None), seen.append) == PLAIN
    assert shape_of(Link[unresolved], seen.append) == PLAIN
    assert seen == []
