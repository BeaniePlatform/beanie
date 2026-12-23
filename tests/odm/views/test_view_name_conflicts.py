"""Feature tests for view name conflict detection (check_view_names) and
mid-init view creation races."""

import logging

import pytest

from beanie import Document, View
from beanie._odm.utils.init.orchestrator import Initializer
from beanie.documents import ViewChange
from beanie.exceptions import ExternalError, InitError, ViewChangedError
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Ledger(Document):
    amount: int = 0


def make_summary_view(view_name: str, minimum: int) -> type[View]:
    class SummaryView(View):
        amount: int = 0

        class Settings:
            name = view_name
            source = Ledger
            pipeline = [{"$match": {"amount": {"$gt": minimum}}}]

    return SummaryView


def make_audit_view(view_name: str, minimum: int) -> type[View]:
    class AuditView(View):
        amount: int = 0

        class Settings:
            name = view_name
            source = Ledger
            pipeline = [{"$match": {"amount": {"$gt": minimum}}}]

    return AuditView


async def test_document_and_view_with_same_name_refused_before_db_work() -> (
    None
):
    class SharedLedger(Document):
        amount: int = 0

        class Settings:
            name = "shared_ledger"

    summary = make_summary_view("shared_ledger", 1)

    async with scratch_database("view_clash_doc") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, Ledger, SharedLedger, summary)

        message = str(caught.value)
        assert "SharedLedger" in message
        assert "SummaryView" in message
        assert "shared_ledger" in message
        assert caught.value.beanie_hint
        assert await database.list_collection_names() == []


async def test_default_class_name_clashes_with_explicit_settings_name() -> (
    None
):
    class Invoice(Document):
        amount: int = 0

    class InvoiceMirrorView(View):
        amount: int = 0

        class Settings:
            name = "Invoice"
            source = Ledger
            pipeline = [{"$match": {"amount": {"$gt": 0}}}]

    class Receipt(Document):
        amount: int = 0

        class Settings:
            name = "ReceiptView"

    class ReceiptView(View):
        amount: int = 0

        class Settings:
            source = Ledger
            pipeline = [{"$match": {"amount": {"$gt": 0}}}]

    async with scratch_database("view_clash_default") as database:
        with pytest.raises(InitError) as doc_default:
            await init_on(database, Ledger, Invoice, InvoiceMirrorView)

        assert "Invoice" in str(doc_default.value)
        assert "InvoiceMirrorView" in str(doc_default.value)
        assert doc_default.value.beanie_hint
        assert await database.list_collection_names() == []

        with pytest.raises(InitError) as view_default:
            await init_on(database, Ledger, Receipt, ReceiptView)

        assert "Receipt" in str(view_default.value)
        assert "ReceiptView" in str(view_default.value)
        assert view_default.value.beanie_hint
        assert await database.list_collection_names() == []


async def test_two_views_with_same_name_and_different_pipelines_refused() -> (
    None
):
    first = make_summary_view("shared_report", 1)
    second = make_audit_view("shared_report", 2)

    async with scratch_database("view_clash_views") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, Ledger, first, second)

        message = str(caught.value)
        assert "SummaryView" in message
        assert "AuditView" in message
        assert "shared_report" in message
        assert caught.value.beanie_hint
        assert await database.list_collection_names() == []


async def test_two_views_with_same_name_and_different_sources_refused() -> (
    None
):
    class ArchiveLedger(Document):
        amount: int = 0

    class LiveSummaryView(View):
        amount: int = 0

        class Settings:
            name = "shared_source_clash_view"
            source = Ledger
            pipeline = [{"$match": {"amount": {"$gt": 1}}}]

    class ArchiveSummaryView(View):
        amount: int = 0

        class Settings:
            name = "shared_source_clash_view"
            source = ArchiveLedger
            pipeline = [{"$match": {"amount": {"$gt": 1}}}]

    async with scratch_database("view_clash_src") as database:
        with pytest.raises(InitError) as caught:
            await init_on(
                database,
                Ledger,
                ArchiveLedger,
                LiveSummaryView,
                ArchiveSummaryView,
            )

        message = str(caught.value)
        assert "LiveSummaryView" in message
        assert "ArchiveSummaryView" in message
        assert "shared_source_clash_view" in message
        assert caught.value.beanie_hint
        assert await database.list_collection_names() == []


async def test_two_views_with_identical_definition_may_share_name() -> None:
    class ByClassView(View):
        amount: int = 0

        class Settings:
            name = "identical_ledger_view"
            source = Ledger
            pipeline = [{"$match": {"amount": {"$gt": 1}}}]

    class ByNameView(View):
        amount: int = 0

        class Settings:
            name = "identical_ledger_view"
            source = "Ledger"
            pipeline = [{"$match": {"amount": {"$gt": 1}}}]

    async with scratch_database("view_same_def") as database:
        await init_on(database, Ledger, ByClassView, ByNameView)
        assert (
            "identical_ledger_view" in await database.list_collection_names()
        )


async def test_view_may_use_class_name_of_family_child_document() -> None:
    class RootRecord(Document):
        class Settings:
            is_root = True

    class ChildRecord(RootRecord):
        pass

    class ChildNamedView(View):
        amount: int = 0

        class Settings:
            name = "ChildRecord"
            source = Ledger
            pipeline = [{"$match": {"amount": 1}}]

    async with scratch_database("view_child_name") as database:
        await init_on(
            database, Ledger, RootRecord, ChildRecord, ChildNamedView
        )
        assert "ChildRecord" in await database.list_collection_names()


async def test_document_subclass_with_own_settings_name_clashes_with_view() -> (
    None
):
    class BaseRecord(Document):
        pass

    class StandaloneRecord(BaseRecord):
        class Settings:
            name = "taken_by_child"

    summary = make_summary_view("taken_by_child", 1)

    async with scratch_database("view_child_own") as database:
        with pytest.raises(InitError, match="taken_by_child") as caught:
            await init_on(
                database, Ledger, BaseRecord, StandaloneRecord, summary
            )

        assert caught.value.beanie_hint
        assert await database.list_collection_names() == []


async def test_collection_created_mid_init_raises_view_changed_error() -> None:
    async with scratch_database("view_race_coll") as database:

        class Racer(Document):
            @classmethod
            async def custom_init(cls) -> None:
                await database.create_collection("taken_mid_init")

        summary = make_summary_view("taken_mid_init", 1)

        with pytest.raises(ViewChangedError, match="is not a view") as caught:
            await init_on(database, Ledger, Racer, summary)

        assert "SummaryView" in str(caught.value)
        assert caught.value.beanie_hint


async def test_view_created_mid_init_follows_on_view_change(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("view_race_view") as database:

        class Racer(Document):
            @classmethod
            async def custom_init(cls) -> None:
                await database.command(
                    {
                        "create": "other_mid_view",
                        "viewOn": "Ledger",
                        "pipeline": [{"$match": {"amount": {"$gt": 99}}}],
                    }
                )

        summary = make_summary_view("other_mid_view", 1)

        with pytest.raises(
            ViewChangedError, match="not as declared"
        ) as caught:
            await init_on(database, Ledger, Racer, summary)
        assert caught.value.beanie_hint

        await database.drop_collection("other_mid_view")
        with caplog.at_level(logging.WARNING):
            await init_on(
                database,
                Ledger,
                Racer,
                summary,
                on_view_change=ViewChange.WARN,
            )

        assert any(
            "other_mid_view" in record.getMessage()
            for record in caplog.records
        )
        stored = await (
            await database.list_collections(filter={"name": "other_mid_view"})
        ).to_list()
        assert stored[0]["options"]["pipeline"] == [
            {"$match": {"amount": {"$gt": 99}}}
        ]


async def test_server_error_during_view_creation_is_not_hidden() -> None:
    class BrokenView(View):
        amount: int = 0

        class Settings:
            name = "broken_pipeline_view"
            source = Ledger
            pipeline = [{"$nonsense": {}}]

    async with scratch_database("view_broken") as database:
        with pytest.raises(ExternalError) as caught:
            await init_on(database, Ledger, BrokenView)

        assert "$nonsense" in str(caught.value) or "$nonsense" in str(
            caught.value.__cause__
        )


async def test_two_documents_with_same_name_left_to_document_setup() -> None:
    class PrimaryAccount(Document):
        class Settings:
            name = "shared_account"

    class SecondaryAccount(Document):
        class Settings:
            name = "shared_account"

    async with scratch_database("view_two_docs") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, PrimaryAccount, SecondaryAccount)

        assert "view" not in str(caught.value)
        assert "shared_account" in str(caught.value)
        assert caught.value.beanie_hint


async def test_two_documents_with_same_name_allowed_with_shared_collections() -> (
    None
):
    class PrimaryLedger(Document):
        class Settings:
            name = "migration_ledger"

    class SecondaryLedger(Document):
        class Settings:
            name = "migration_ledger"

    async with scratch_database("view_shared_mig") as database:
        initializer = Initializer(
            database=database,
            document_models=[PrimaryLedger, SecondaryLedger],
            shared_collections=True,
        )
        await initializer

        assert PrimaryLedger.beanie_model.collection_name == "migration_ledger"
        assert (
            SecondaryLedger.beanie_model.collection_name == "migration_ledger"
        )
