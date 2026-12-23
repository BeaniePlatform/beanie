"""Runnable code and prose checks for migration, changelog, hooks,
soft-delete, and error-name docs accuracy (BT-34):
BEANI-1250, BEANI-1252, BEANI-1253, BEANI-1604, BEANI-916, BEANI-919.

Note: BEANI-1251, BEANI-936, BEANI-946, and BEANI-659 are already aligned on
base commit 0c26fdbc3; every test here fails on base for a real docs inaccuracy
and passes once the corresponding docs section is fixed."""

import inspect
import subprocess
import sys
import typing
import warnings
from pathlib import Path
from typing import Annotated

import pytest
from click.testing import CliRunner
from pydantic import Field
from pymongo.errors import DuplicateKeyError

import beanie
import beanie._odm.utils.driver_errors as driver_errors
import beanie.exceptions as beanie_exceptions
import beanie.odm
import beanie.platform.access as platform_access
from beanie import Document
from beanie.actions import (
    Insert,
    Save,
    Update,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    DocumentNotFoundError,
    RemovedNameError,
    UsageError,
)
from beanie.executors.cli import cli
from beanie.fields import DeleteRules, Indexed, Link, WriteRules
from tests.support.database import init
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
CHANGELOG_DOC = DOCS / "project" / "changelog.md"
MIGRATING_DOC = DOCS / "project" / "migrating-from-2x.md"


class SoftMemo(Document):
    title: str
    views: int = 0

    class Settings:
        use_soft_delete = True


with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)

    class UniqueLegacyOptional(Document):
        code: Indexed(str, unique=True) | None = None


_optional_form = typing.Optional
OptionalAnnotatedCode = _optional_form[Annotated[str, Indexed(unique=True)]]


class UniqueAnnotatedUnion(Document):
    code: Annotated[str | None, Indexed(unique=True)] = None


class UniqueOptionalAnnotated(Document):
    code: OptionalAnnotatedCode = None


class UniquePipeAnnotated(Document):
    code: Annotated[str, Indexed(unique=True)] | None = None


class HookedArticle(Document):
    title: str
    counter: int = 0
    touched_at: object | None = None
    events: list[str] = Field(default_factory=list, exclude=True)

    @before_event(Insert)
    def on_before_insert(self) -> None:
        self.events.append("before_insert")

    @after_event(Insert)
    def on_after_insert(self) -> None:
        self.events.append("after_insert")

    @before_event(Save)
    def on_before_save(self) -> None:
        self.events.append("before_save")

    @after_event(Save)
    def on_after_save(self) -> None:
        self.events.append("after_save")

    @before_event(Update)
    def on_before_update(self) -> None:
        self.events.append("before_update")

    @after_event(Update)
    def on_after_update(self) -> None:
        self.events.append("after_update")


class SoftTag(Document):
    label: str

    class Settings:
        use_soft_delete = True


class TaggedMemo(Document):
    title: str
    tag: Link[SoftTag] | None = None

    class Settings:
        use_soft_delete = True


class CascadeTag(Document):
    label: str
    events: list[str] = Field(default_factory=list, exclude=True)

    @before_event(Save)
    def on_before_save(self) -> None:
        self.events.append("before_save")

    @after_event(Save)
    def on_after_save(self) -> None:
        self.events.append("after_save")

    @before_event(Update)
    def on_before_update(self) -> None:
        self.events.append("before_update")

    @after_event(Update)
    def on_after_update(self) -> None:
        self.events.append("after_update")


class CascadeOwner(Document):
    title: str
    tag: Link[CascadeTag] | None = None


def _section_between(text: str, start_heading: str, next_heading: str) -> str:
    start = text.index(start_heading)
    end = text.index(next_heading, start + len(start_heading))
    return text[start:end]


def _matching_lines(text: str, needle: str) -> list[str]:
    return [line for line in text.splitlines() if needle in line]


# ---------------------------------------------------------------------------
# BEANI-1250: docs/project/changelog.md ("Changed: soft delete")
# ---------------------------------------------------------------------------


async def test_changelog_soft_delete_section_matches_hard_and_with_deleted_behavior() -> (
    None
):
    async with init(SoftMemo):
        memo = await SoftMemo(title="draft").insert()
        await memo.delete()

        for write_coro in (
            memo.save(),
            memo.set({SoftMemo.title: "edited"}),
            memo.update({"$set": {SoftMemo.title: "edited"}}),
        ):
            with pytest.raises(DocumentNotFoundError) as exc_info:
                await write_coro
            assert "with_deleted=True" in str(exc_info.value)
            assert exc_info.value.beanie_hint is not None
            assert "with_deleted=True" in exc_info.value.beanie_hint

        memo.title = "saved-while-deleted"
        await memo.save(with_deleted=True)
        await memo.set(
            {SoftMemo.title: "set-while-deleted"}, with_deleted=True
        )
        await memo.update(
            {"$set": {SoftMemo.title: "updated-while-deleted"}},
            with_deleted=True,
        )
        reloaded = await SoftMemo.get(memo.id, with_deleted=True)
        assert reloaded is not None
        assert reloaded.title == "updated-while-deleted"

        await memo.delete(hard=True)
        assert await SoftMemo.get(memo.id, with_deleted=True) is None

        second = await SoftMemo(title="second").insert()
        await second.delete()
        await SoftMemo.delete_all(hard=True, with_deleted=True)
        assert await SoftMemo.count(with_deleted=True) == 0

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    section = _section_between(
        guide,
        "## 3. Soft delete",
        "## 4. Parameters and methods",
    )
    assert "hard_delete(" not in section
    assert "hard=True" in section
    assert "with_deleted=True" in section


# ---------------------------------------------------------------------------
# BEANI-1252: CLI --out vs deprecated -p / --path in migration guide
# ---------------------------------------------------------------------------


def test_migrations_cli_uses_out_and_migration_guide_section9_mentions_rename(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    new_help = runner.invoke(cli, ["migrations", "new", "--help"])
    run_help = runner.invoke(cli, ["migrations", "run", "--help"])
    assert new_help.exit_code == 0
    assert run_help.exit_code == 0
    assert "--out" in new_help.output
    assert "--out" in run_help.output
    assert "--path" not in new_help.output
    assert "-p," not in new_help.output
    assert "--path" not in run_help.output
    assert "-p," not in run_help.output

    for flag in ("-p", "--path"):
        target_dir = tmp_path / flag.lstrip("-")
        target_dir.mkdir()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = runner.invoke(
                cli,
                ["migrations", "new", "-n", "sample", flag, str(target_dir)],
            )
        assert result.exit_code == 0
        messages = [
            str(item.message)
            for item in caught
            if issubclass(item.category, DeprecationWarning)
        ]
        assert any(flag in msg and "--out" in msg for msg in messages)

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    section9 = _section_between(guide, "## 9. Migrations", "## 10. Other")
    rename_rows = [
        line
        for line in section9.splitlines()
        if line.startswith("|")
        and "-p" in line
        and "--path" in line
        and "--out" in line
    ]
    assert len(rename_rows) >= 1, (
        "Section 9 table must document the `-p` / `--path` -> `--out` rename"
    )


# ---------------------------------------------------------------------------
# BEANI-1253: Indexed(str, unique=True) | None and neighboring Optional forms
# ---------------------------------------------------------------------------


async def test_all_four_optional_indexed_unique_forms_work_and_guide_lists_them() -> (
    None
):
    for model_cls in (
        UniqueLegacyOptional,
        UniqueAnnotatedUnion,
        UniqueOptionalAnnotated,
        UniquePipeAnnotated,
    ):
        async with init(model_cls):
            indexes = (
                await model_cls.get_pymongo_collection().index_information()
            )
            unique_fields = [
                info["key"][0][0]
                for info in indexes.values()
                if info.get("unique") is True
            ]
            assert "code" in unique_fields, (
                f"{model_cls.__name__} missing unique index"
            )

            await model_cls(code="dup").insert()
            with pytest.raises(DuplicateKeyError):
                await model_cls(code="dup").insert()

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    section5 = _section_between(
        guide, "## 5. Initialization and classes", "## 6. Links and queries"
    )
    indexed_rows = _matching_lines(section5, "Indexed(str, unique=True)")
    assert len(indexed_rows) == 1
    indexed_row = indexed_rows[0].replace(r"\|", "|")
    assert "Annotated[str | None, Indexed(unique=True)]" in indexed_row
    assert "Optional[Annotated[str, Indexed(unique=True)]]" in indexed_row
    assert "Annotated[str, Indexed(unique=True)] | None" in indexed_row


# ---------------------------------------------------------------------------
# BEANI-1604 & BEANI-919: migrating-from-2x.md accuracy against current code
# ---------------------------------------------------------------------------


def test_driver_error_wrapper_names_in_migration_guide_match_code() -> None:
    expected_driver_errors = [
        "ClientBulkWriteDriverError",
        "CursorNotFoundDriverError",
        "ExecutionTimeoutDriverError",
        "NetworkTimeoutDriverError",
        "OperationFailureDriverError",
    ]
    for name in expected_driver_errors:
        assert hasattr(driver_errors, name), f"{name} missing in driver_errors"
        assert not hasattr(beanie_exceptions, name), (
            f"{name} unexpectedly exported from beanie.exceptions"
        )
        assert name not in beanie_exceptions.__all__

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    section2 = _section_between(guide, "## 2. Errors", "## 3. Soft delete")
    for stale_name in [
        "ClientBulkWriteError",
        "CursorNotFoundError",
        "ExecutionTimeoutError",
        "NetworkTimeoutError",
        "OperationFailureError",
    ]:
        assert stale_name not in section2

    driver_rows = _matching_lines(section2, "ClientBulkWriteDriverError")
    assert len(driver_rows) == 1
    driver_row = driver_rows[0]
    for actual_name in expected_driver_errors:
        assert actual_name in driver_row
    assert "not imported from `beanie.exceptions`" in driver_row or (
        "not exported from `beanie.exceptions`" in driver_row
    )


def test_removed_document_with_soft_delete_raises_removed_name_error_and_guide_agrees() -> (
    None
):
    with pytest.raises(RemovedNameError) as soft_exc:
        beanie.DocumentWithSoftDelete
    assert isinstance(soft_exc.value, ImportError)
    assert "use_soft_delete" in str(soft_exc.value)
    assert soft_exc.value.beanie_hint is not None
    assert "migration guide" in soft_exc.value.beanie_hint

    with pytest.raises(RemovedNameError) as union_exc:
        beanie.UnionDoc
    assert isinstance(union_exc.value, ImportError)
    assert "is_root" in str(union_exc.value)
    assert union_exc.value.beanie_hint is not None
    assert "migration guide" in union_exc.value.beanie_hint

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    section1 = _section_between(
        guide, "## 1. Imports and modules", "## 2. Errors"
    )
    query_paragraph_lines = _matching_lines(
        section1, "from beanie import DocumentWithSoftDelete"
    )
    assert len(query_paragraph_lines) == 1
    line = query_paragraph_lines[0]
    assert (
        "`from beanie import DocumentWithSoftDelete` raises `RemovedNameError`"
        in line
    )
    assert "use_soft_delete" in line


def test_migration_guide_deep_path_warning_odm_shim_and_private_access_accurate() -> (
    None
):
    # Verify actual module-import warning behavior in a fresh Python process
    proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "default",
            "-c",
            (
                "import warnings\n"
                "with warnings.catch_warnings(record=True) as w:\n"
                "    warnings.simplefilter('always')\n"
                "    import beanie.odm.fields\n"
                "    from beanie.odm.fields import Link\n"
                "    print(len(w))\n"
                "    print(w[0].message)\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPOSITORY,
    )
    lines = proc.stdout.strip().splitlines()
    assert lines[0] == "1"
    assert "beanie.odm.fields is deprecated, use beanie.fields" in lines[1]

    # Verify beanie.odm itself is importable as a shim package
    assert beanie.odm is not None

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    section1 = _section_between(
        guide, "## 1. Imports and modules", "## 2. Errors"
    )
    assert "the warning is raised when you import the name." not in section1
    assert "when you import the module" in section1

    odm_lines = _matching_lines(section1, "`beanie.odm` is now the private")
    assert odm_lines == [], (
        "section1 must not claim importing `beanie.odm` itself fails with ModuleNotFoundError"
    )

    assert "Accounts" not in platform_access.__all__
    assert "ServiceBacking" not in platform_access.__all__
    assert not hasattr(BulkWriter, "add_operation")
    assert hasattr(BulkWriter, "_add_operation")

    section4 = _section_between(
        guide,
        "### Renamed methods and removed helpers",
        "## 5. Initialization",
    )
    assert (
        "Accounts.get_user` of `beanie.platform.access` stays" not in section4
    )
    assert "Accounts.add_role" not in section4
    assert "ServiceBacking.put" not in section4


async def test_soft_delete_hard_cascade_with_bulk_writer_and_migration_guide() -> (
    None
):
    assert not hasattr(Document, "hard_delete")

    async with init(SoftTag, TaggedMemo):
        tag = await SoftTag(label="urgent").insert()
        memo = await TaggedMemo(title="item", tag=tag).insert()
        loaded = await TaggedMemo.get(memo.id, fetch_links=True)
        assert loaded is not None

        async with TaggedMemo.bulk_writer() as writer:
            await loaded.delete(
                link_rule=DeleteRules.DELETE_LINKS,
                hard=True,
                bulk_writer=writer,
            )

        assert await TaggedMemo.get(memo.id, with_deleted=True) is None
        assert await SoftTag.get(tag.id, with_deleted=True) is None

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    section3 = _section_between(
        guide, "## 3. Soft delete", "## 4. Parameters and methods"
    )
    assert "hard_delete(" not in section3
    assert "is refused (`NotSupported`)" not in section3

    cascade_rows = _matching_lines(section3, "DELETE_LINKS")
    assert len(cascade_rows) == 1
    cascade_row = cascade_rows[0]
    assert (
        "delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)" in cascade_row
    )
    assert "bulk_writer" in cascade_row
    assert "commit()" in cascade_row


# ---------------------------------------------------------------------------
# BEANI-916 & BEANI-919: save() hooks and Update hooks (set/inc/current_date/update)
# ---------------------------------------------------------------------------


async def test_save_runs_only_save_hooks_and_update_methods_run_update_hooks() -> (
    None
):
    async with init(HookedArticle, CascadeTag, CascadeOwner):
        article = await HookedArticle(title="first").insert()
        article.events.clear()

        article.title = "saved"
        await article.save()
        assert article.events == ["before_save", "after_save"]

        with pytest.raises(UsageError) as conflict_exc:
            await article.save(on_conflict="overwrite")
        assert "on_conflict" in str(conflict_exc.value)
        assert conflict_exc.value.beanie_hint is not None
        assert "Remove on_conflict" in conflict_exc.value.beanie_hint

        article.events.clear()
        await article.set({HookedArticle.title: "via-set"})
        assert article.events == ["before_update", "after_update"]

        article.events.clear()
        await article.inc({HookedArticle.counter: 1})
        assert article.events == ["before_update", "after_update"]

        article.events.clear()
        await article.current_date({HookedArticle.touched_at: True})
        assert article.events == ["before_update", "after_update"]

        article.events.clear()
        await article.update({"$set": {HookedArticle.title: "via-update"}})
        assert article.events == ["before_update", "after_update"]

        tag = await CascadeTag(label="v1").insert()
        tag.events.clear()
        owner = await CascadeOwner(title="o1", tag=tag).insert()
        owner.tag = tag
        await owner.save(link_rule=WriteRules.WRITE)
        assert tag.events == ["before_save", "after_save"]

    save_doc = inspect.getdoc(Document.save) or ""
    assert "never the Update" in save_doc

    guide = MIGRATING_DOC.read_text(encoding="utf-8")
    hooks_section = _section_between(
        guide, "### Hooks (actions)", "### Write calls, ids and revisions"
    )
    save_rows = _matching_lines(
        hooks_section, "`save()` also ran Update hooks"
    )
    assert len(save_rows) == 1
    save_row = save_rows[0]
    assert "Update hooks fire for `set()` and `update()` only" not in save_row
    for method in ("`set()`", "`inc()`", "`current_date()`", "`update()`"):
        assert method in save_row
