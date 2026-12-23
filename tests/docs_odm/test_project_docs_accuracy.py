"""Runnable code and prose checks for project & ODM docs accuracy (BT-35):
BEANI-1254, BEANI-1594, BEANI-1595, BEANI-1596, BEANI-1603, BEANI-1605,
BEANI-921, BEANI-951, BEANI-524 (BEANI-1602 already fixed on base)."""

import os
import re

import pytest
from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    computed_field,
    field_serializer,
    model_serializer,
)

from beanie import Document
from beanie._deprecation import MEMBERS as DEPRECATED_MEMBERS
from beanie._renames import load as load_renames
from beanie.exceptions import (
    InitError,
    MissingIdError,
    ModelError,
    SearchDefinitionError,
)
from beanie.fields import VectorIndex
from tests.support.database import init
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
README = REPOSITORY / "README.md"
LICENSE_FILE = REPOSITORY / "LICENSE"
WORKFLOW_TESTS = (
    REPOSITORY / ".github" / "workflows" / "github-actions-tests.yml"
)
PUBLIC_NAMES_TEST = (
    REPOSITORY / "tests" / "ci" / "test_public_names_documented.py"
)

DEV_DOC = DOCS / "project" / "development.md"
LICENSING_DOC = DOCS / "project" / "licensing.md"
CHANGELOG_DOC = DOCS / "project" / "changelog.md"
MIGRATING_DOC = DOCS / "project" / "migrating-from-2x.md"
INDEX_DOC = DOCS / "index.md"

ODM_ATLAS_SEARCH = DOCS / "odm" / "atlas-search.md"
ODM_DEFINING = DOCS / "odm" / "defining-a-document.md"
ODM_ERRORS = DOCS / "odm" / "errors.md"
ODM_FIND = DOCS / "odm" / "find.md"
ODM_HYBRID_SEARCH = DOCS / "odm" / "hybrid-search.md"
ODM_INIT = DOCS / "odm" / "init.md"
ODM_MIGRATIONS = DOCS / "odm" / "migrations.md"
ODM_NATIVE_CORE = DOCS / "odm" / "native-core.md"
ODM_SOFT_DELETE = DOCS / "odm" / "soft-delete.md"
ODM_TRANSACTIONS = DOCS / "odm" / "transactions.md"
ODM_UPDATE = DOCS / "odm" / "update.md"
ODM_VECTOR_SEARCH = DOCS / "odm" / "vector-search.md"


class InventoryItem(Document):
    sku: str
    quantity: int = 0


class ReplaceDraft(Document):
    title: str


class SearchCatalogItem(Document):
    title: str


class FieldSerializerDoc(Document):
    amount: int

    @field_serializer("amount")
    def format_amount(self, value: int) -> str:
        return f"usd:{value}"


class ModelSerializerDoc(Document):
    amount: int

    @model_serializer
    def dump_custom(self) -> dict[str, int]:
        return {"custom_amount": self.amount}


class ComputedFieldDoc(Document):
    amount: int

    @computed_field
    @property
    def doubled(self) -> int:
        return self.amount * 2


class SerializationAliasDoc(Document):
    amount: int = Field(serialization_alias="serialized_amount")


class ExcludeTrueDoc(Document):
    amount: int
    ephemeral: str = Field(default="skip", exclude=True)


class ExcludeIfPart(BaseModel):
    token: str = Field(default="hidden", exclude_if=lambda value: True)


class ExcludeIfDoc(Document):
    secret: str = Field(default="hidden", exclude_if=lambda value: True)


class NestedExcludeIfDoc(Document):
    part: ExcludeIfPart


class ListExcludeIfDoc(Document):
    parts: list[ExcludeIfPart]


class DictExcludeIfDoc(Document):
    parts: dict[str, ExcludeIfPart]


class StubEmbedder:
    async def embed_documents(self, documents: list[str]) -> object:
        return documents

    async def embed_query(self, query: str) -> object:
        return query


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    level = len(heading) - len(heading.lstrip("#"))
    pattern = re.compile(rf"\n#{{1,{level}}} ")
    match = pattern.search(text, start + len(heading))
    return text[start : match.start()] if match else text[start:]


def _shell_blocks(text: str) -> str:
    return "\n".join(
        re.findall(r"```(?:shell|bash)\n(.*?)```", text, re.DOTALL)
    )


def _table_rows(section_text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in section_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        rows.append(cells)
    return rows[1:] if len(rows) > 1 else []


# ---------------------------------------------------------------------------
# BEANI-1254: docs/project/development.md & migrating-from-2x.md beanie-core
# ---------------------------------------------------------------------------


def test_development_setup_documents_rust_and_beanie_core():
    dev_text = DEV_DOC.read_text(encoding="utf-8")
    setup = _section(dev_text, "## Set up")
    assert "Rust" in setup
    assert "beanie-core" in setup
    commands = _shell_blocks(setup)
    assert (
        "pip install ./rust" in commands
        or "maturin develop --release" in commands
    )

    migrating_text = MIGRATING_DOC.read_text(encoding="utf-8")
    core_row = next(
        line
        for line in migrating_text.splitlines()
        if line.startswith("| `pip install beanie`, pure Python |")
    )
    assert "native-core.md" in core_row or "./rust" in core_row


# ---------------------------------------------------------------------------
# BEANI-1594: ODM doc examples match their declared models and imports
# ---------------------------------------------------------------------------


async def test_odm_docs_examples_match_declared_models():
    async with init(InventoryItem):
        await InventoryItem(sku="A1", quantity=3).insert()
        assert await InventoryItem.count() == 1

    find_text = ODM_FIND.read_text(encoding="utf-8")
    assert "Product.stock" not in find_text
    assert 'Product.category == "Candy"' not in find_text
    assert "User.token" not in find_text
    assert "Product.address" not in find_text
    assert '"-created"' not in find_text
    assert '"created"' not in find_text
    assert 'Product.category.name == "Candy"' in find_text
    assert "NE(Product.name" in find_text
    assert re.search(r"from beanie\.operators import [^\n]*\bNE\b", find_text)
    assert "str(Product.category)" in find_text
    sort_section = _section(find_text, "### Changing the sort of a query")
    assert "clear_sort()" in sort_section
    assert "merge=True" in sort_section

    update_text = ODM_UPDATE.read_text(encoding="utf-8")
    with_unique = update_text[
        update_text.index("**With a unique index") : update_text.index(
            "**Without a unique index"
        )
    ]
    assert "quantity: int = 0" in with_unique
    assert "Inc({Stock.quantity: 1})" in with_unique
    assert 'Stock(sku="A1", quantity=1)' in with_unique
    assert "Stock.count" not in update_text

    without_unique = update_text[
        update_text.index("**Without a unique index") : update_text.index(
            "**A duplicate on another unique field"
        )
    ]
    assert "stock: int = 0" in without_unique
    assert "Inc({Product.stock: 1})" in without_unique
    assert 'Product(sku="A1", stock=1)' in without_unique

    soft_delete_text = ODM_SOFT_DELETE.read_text(encoding="utf-8")
    assert "Note.tag" not in soft_delete_text
    restore_sec = _section(soft_delete_text, "## Restore")
    assert (
        re.search(
            r"Note\.find\(Note\.text == [^\n]+with_deleted=True\)\.restore\(\)",
            restore_sec,
        )
        is not None
    )

    transactions_text = ODM_TRANSACTIONS.read_text(encoding="utf-8")
    assert "Stock.count" not in transactions_text
    assert "{Stock.quantity: -1}" in transactions_text


# ---------------------------------------------------------------------------
# BEANI-1595: exact Beanie error classes in hybrid-search, vector-search,
#             init, and update docs
# ---------------------------------------------------------------------------


async def test_odm_docs_name_specific_beanie_errors():
    async with init(SearchCatalogItem, ReplaceDraft):
        with pytest.raises(SearchDefinitionError) as rf_caught:
            SearchCatalogItem.rank_fusion(
                only_one=SearchCatalogItem.find(),
                limit=3,
            )
        assert isinstance(rf_caught.value, ValueError)
        assert "at least two searches" in str(rf_caught.value)
        assert (
            rf_caught.value.beanie_hint
            == "Give two or more searches, each a search() or vector_search() query."
        )

        draft = ReplaceDraft(title="unsaved")
        with pytest.raises(MissingIdError) as rep_caught:
            await draft.replace()
        assert isinstance(rep_caught.value, ValueError)
        assert "id" in str(rep_caught.value).lower()
        assert (
            rep_caught.value.beanie_hint
            == "Save the document first with insert() or save(), or load it from the database."
        )

    with pytest.raises(ValidationError) as vi_caught:
        VectorIndex(
            name="v",
            path="vec",
            dimensions=3,
            similarity="cosine",
            source="title",
            embedder=StubEmbedder(),
        )
    assert isinstance(vi_caught.value, ValueError)
    inner = vi_caught.value.errors()[0]["ctx"]["error"]
    assert isinstance(inner, SearchDefinitionError)
    assert "VectorIndex 'v' has an embedder" in str(inner)
    assert (
        inner.beanie_hint
        == "Set on_overflow='truncate' or on_overflow='error', or max_chars, or truncator."
    )

    with pytest.raises(InitError) as init_both:
        async with init(
            ReplaceDraft,
            connection_string=os.environ["MONGODB_DSN"],
        ):
            pass
    assert isinstance(init_both.value, ValueError)
    assert "give either database or connection_string to init_beanie" in str(
        init_both.value
    )
    assert (
        init_both.value.beanie_hint
        == "Pass database=... or connection_string=..., one of them."
    )

    with pytest.raises(InitError) as init_empty:
        async with init():
            pass
    assert isinstance(init_empty.value, ValueError)
    assert "document_models" in str(init_empty.value)
    assert (
        init_empty.value.beanie_hint
        == "Pass the classes the database is for: init_beanie(db, document_models=[Product, Order])."
    )

    hybrid_text = ODM_HYBRID_SEARCH.read_text(encoding="utf-8")
    weights = _section(hybrid_text, "## Weights")
    assert "SearchDefinitionError" in weights
    assert "raises `ValueError`" not in weights
    errors_table = _section(hybrid_text, "## Errors")
    error_rows = _table_rows(errors_table)
    assert len(error_rows) == 5
    for row in error_rows:
        assert "SearchDefinitionError" in row[1], row
        assert row[1] != "`ValueError`"

    vector_text = ODM_VECTOR_SEARCH.read_text(encoding="utf-8")
    long_texts = _section(vector_text, "### Long texts")
    assert "ValidationError" in long_texts
    assert "SearchDefinitionError" in long_texts
    assert "raises a `ValueError`" not in long_texts
    assert "# ValueError:" not in long_texts

    update_text = ODM_UPDATE.read_text(encoding="utf-8")
    replace_sec = _section(update_text, "## Replace a document")
    assert "MissingIdError" in replace_sec
    assert "not saved yet it raises `ValueError`" not in replace_sec

    init_text = ODM_INIT.read_text(encoding="utf-8")
    assert "InitError" in _section(init_text, "## Choose the database")
    assert "InitError" in _section(init_text, "## Errors")


# ---------------------------------------------------------------------------
# BEANI-1596: errors.md base count, native-core.md error name, changelog fixes
# ---------------------------------------------------------------------------


def test_errors_native_core_and_changelog_minor_accuracies():
    errors_text = ODM_ERRORS.read_text(encoding="utf-8")
    assert "four bases" not in errors_text
    assert "five bases" in errors_text
    for base in (
        "UsageError",
        "NotFoundError",
        "StateError",
        "ExternalError",
        "AccessError",
    ):
        assert base in errors_text

    native_text = ODM_NATIVE_CORE.read_text(encoding="utf-8")
    assert "MissingDependencyError:" in native_text

    changelog_text = CHANGELOG_DOC.read_text(encoding="utf-8")
    assert (
        "[1.23.1]: https://pypi.org/project/beanie/1.23.0"
        not in changelog_text
    )
    assert "[1.23.1]: https://pypi.org/project/beanie/1.23.1" in changelog_text
    assert "## [1.16.8] - 2022-01-05" not in changelog_text
    assert "## [1.16.8] - 2023-01-05" in changelog_text
    assert "MongoDB 4.4/5.0/6.0" not in changelog_text
    assert "migrating-from-2x.md" in changelog_text


# ---------------------------------------------------------------------------
# BEANI-1603: docs/project/licensing.md matches LICENSE Change Date
# ---------------------------------------------------------------------------


def test_licensing_doc_matches_license_change_date():
    license_text = LICENSE_FILE.read_text(encoding="utf-8")
    assert "Change Date:          2029-12-22" in license_text
    assert "fourth anniversary" in license_text

    licensing_text = LICENSING_DOC.read_text(encoding="utf-8")
    assert "three years" not in licensing_text.lower()
    sec = _section(licensing_text, "## Summary")
    assert "2029-12-22" in sec
    assert "fourth anniversary" in sec


# ---------------------------------------------------------------------------
# BEANI-1605: docs/project/development.md accurately describes CI vs local
# ---------------------------------------------------------------------------


def test_development_code_checks_match_ci_workflows():
    workflow_text = WORKFLOW_TESTS.read_text(encoding="utf-8")
    assert "type-check:" in workflow_text
    assert "mypy beanie tests/ci" in workflow_text
    assert "run: pyright" in workflow_text
    assert "ruff" not in workflow_text
    assert "pre-commit" not in workflow_text

    dev_text = DEV_DOC.read_text(encoding="utf-8")
    checks = _section(dev_text, "## Code checks")
    assert "type-check" in checks
    assert "mypy" in checks
    assert "pyright" in checks
    assert re.search(
        r"CI does not run[^\n]*(?:ruff[^\n]*pre-commit|pre-commit[^\n]*ruff)",
        checks,
        re.IGNORECASE,
    )


# ---------------------------------------------------------------------------
# BEANI-921: public name SearchOperator documented and removed from waiting list
# ---------------------------------------------------------------------------


def test_search_operator_is_documented_in_atlas_search_docs():
    atlas_text = ODM_ATLAS_SEARCH.read_text(encoding="utf-8")
    assert "SearchOperator" in atlas_text
    waiting_text = PUBLIC_NAMES_TEST.read_text(encoding="utf-8")
    assert '"SearchOperator"' not in waiting_text


# ---------------------------------------------------------------------------
# BEANI-951: Python version range is 3.11 to 3.15 across docs and README
# ---------------------------------------------------------------------------


def test_python_version_range_is_3_11_to_3_15_in_docs():
    assert "Python 3.11 to 3.15" in INDEX_DOC.read_text(encoding="utf-8")
    assert "Python 3.11 to 3.15" in README.read_text(encoding="utf-8")

    native_text = ODM_NATIVE_CORE.read_text(encoding="utf-8")
    assert "3.10" not in native_text
    assert "3.11 to 3.15" in native_text

    migrations_text = ODM_MIGRATIONS.read_text(encoding="utf-8")
    create_sec = _section(migrations_text, "## Create a migration")
    assert "--create" in create_sec
    assert "refuses" in create_sec


# ---------------------------------------------------------------------------
# BEANI-524: Pydantic unsupported/ignored features pinned and tabulated
# ---------------------------------------------------------------------------


async def test_pydantic_unsupported_features_behavior_and_docs_table():
    async with init(
        FieldSerializerDoc,
        ModelSerializerDoc,
        ComputedFieldDoc,
        SerializationAliasDoc,
        ExcludeTrueDoc,
    ):
        f_doc = await FieldSerializerDoc(amount=7).insert()
        raw_f = await FieldSerializerDoc.beanie_model.pymongo_collection().find_one(
            {"_id": f_doc.id}
        )
        assert raw_f is not None
        assert raw_f["amount"] == 7
        assert f_doc.model_dump()["amount"] == "usd:7"

        m_doc = await ModelSerializerDoc(amount=8).insert()
        raw_m = await ModelSerializerDoc.beanie_model.pymongo_collection().find_one(
            {"_id": m_doc.id}
        )
        assert raw_m is not None
        assert raw_m["amount"] == 8
        assert "custom_amount" not in raw_m
        assert m_doc.model_dump() == {"custom_amount": 8}

        c_doc = await ComputedFieldDoc(amount=9).insert()
        raw_c = (
            await ComputedFieldDoc.beanie_model.pymongo_collection().find_one(
                {"_id": c_doc.id}
            )
        )
        assert raw_c is not None
        assert "doubled" not in raw_c
        loaded_c = await ComputedFieldDoc.get(c_doc.id)
        assert loaded_c is not None
        assert loaded_c.doubled == 18

        s_doc = await SerializationAliasDoc(amount=10).insert()
        raw_s = await SerializationAliasDoc.beanie_model.pymongo_collection().find_one(
            {"_id": s_doc.id}
        )
        assert raw_s is not None
        assert raw_s["amount"] == 10
        assert "serialized_amount" not in raw_s
        assert s_doc.model_dump(by_alias=True)["serialized_amount"] == 10

        e_doc = await ExcludeTrueDoc(amount=11).insert()
        raw_e = (
            await ExcludeTrueDoc.beanie_model.pymongo_collection().find_one(
                {"_id": e_doc.id}
            )
        )
        assert raw_e is not None
        assert raw_e["amount"] == 11
        assert "ephemeral" not in raw_e

    for model, field_name in (
        (ExcludeIfDoc, "secret"),
        (NestedExcludeIfDoc, "token"),
        (ListExcludeIfDoc, "token"),
        (DictExcludeIfDoc, "token"),
    ):
        with pytest.raises(ModelError) as caught:
            async with init(model):
                pass
        assert f"'{field_name}' has exclude_if" in str(caught.value)
        assert (
            caught.value.beanie_hint
            == "Remove exclude_if, or use Field(exclude=True)."
        )

    defining_text = ODM_DEFINING.read_text(encoding="utf-8")
    assert "## Pydantic features not supported" in defining_text
    table_sec = _section(defining_text, "## Pydantic features not supported")
    rows = _table_rows(table_sec)
    by_feature = {}
    for row in rows:
        assert len(row) >= 3, row
        for name in (
            "field_serializer",
            "model_serializer",
            "computed_field",
            "serialization_alias",
            "exclude_if",
        ):
            if name in row[0]:
                by_feature[name] = (row[1], row[2])

    assert set(by_feature) == {
        "field_serializer",
        "model_serializer",
        "computed_field",
        "serialization_alias",
        "exclude_if",
    }
    assert "ignored" in by_feature["field_serializer"][0].lower()
    assert re.search(
        r"validator|action", by_feature["field_serializer"][1], re.IGNORECASE
    )
    assert "ignored" in by_feature["model_serializer"][0].lower()
    assert re.search(
        r"validator|action", by_feature["model_serializer"][1], re.IGNORECASE
    )
    assert "not stored" in by_feature["computed_field"][0].lower()
    assert re.search(
        r"validator|action|field",
        by_feature["computed_field"][1],
        re.IGNORECASE,
    )
    assert "ignored" in by_feature["serialization_alias"][0].lower()
    assert "alias" in by_feature["serialization_alias"][1].lower()
    assert "ModelError" in by_feature["exclude_if"][0]
    assert "init_beanie" in by_feature["exclude_if"][0]
    assert "exclude=True" in by_feature["exclude_if"][1]

    migrating_text = MIGRATING_DOC.read_text(encoding="utf-8")
    assert (
        "defining-a-document.md#pydantic-features-not-supported"
        in migrating_text
    )


# ---------------------------------------------------------------------------
# BEANI-252: breaking-changes parity between changelog.md and
#            migrating-from-2x.md, plus _deprecation.py / _renames.json sync
# ---------------------------------------------------------------------------


def _heading_slug(heading: str) -> str:
    text = heading.lstrip("#").strip().lower()
    text = re.sub(r"[^\w\s-]", "", text).strip()
    return re.sub(r"[-\s]+", "-", text)


def _fence_aware_sections(text: str, prefixes: tuple[str, ...]) -> list[str]:
    lines = text.splitlines()
    sections: list[str] = []
    idx = 0
    in_fence = False
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("```"):
            in_fence = not in_fence
            idx += 1
            continue
        if not in_fence and line.startswith(prefixes):
            level = len(line) - len(line.lstrip("#"))
            end = idx + 1
            sec_fence = False
            while end < len(lines):
                cand = lines[end]
                if cand.startswith("```"):
                    sec_fence = not sec_fence
                elif not sec_fence and cand.startswith("#"):
                    hashes = len(cand) - len(cand.lstrip("#"))
                    if hashes <= level and cand[hashes : hashes + 1] == " ":
                        break
                end += 1
            sections.append("\n".join(lines[idx:end]))
            idx = end
        else:
            idx += 1
    return sections


def _all_table_row_lines(text: str) -> list[str]:
    rows: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        rows.append(stripped)
    return rows


def test_changelog_links_to_migration_guide_and_no_dead_changelog_anchors():
    changelog_text = CHANGELOG_DOC.read_text(encoding="utf-8")
    migrating_text = MIGRATING_DOC.read_text(encoding="utf-8")

    assert "migrating-from-2x.md" in changelog_text
    assert "changelog.md#" not in migrating_text


def test_beta1_breaking_changes_have_scoped_entries_in_migration_guide():
    migrating_text = MIGRATING_DOC.read_text(encoding="utf-8")
    migrating_units = _fence_aware_sections(
        migrating_text, ("### ", "#### ")
    ) + _all_table_row_lines(migrating_text)

    # Each entry must match ALL of its behavioral/error contract patterns
    # inside ONE ###/#### subsection or ONE table row of migrating-from-2x.md.
    scoped_contracts: list[tuple[str, list[str]]] = [
        (
            "BT-265 strict bool flags",
            [
                r"hard=",
                r"ignore_revision=",
                r"allow_index_dropping=",
                r"skip_indexes=",
                r"UsageError",
                r"non-`?bool|truthiness",
            ],
        ),
        (
            "BT-265 immutable _id/id in Document.set() and Document.update()",
            [
                r"Document\.set\(",
                r"Document\.update\(",
                r"_id",
                r"\$set",
                r"\$unset",
                r"\$rename",
                r"QueryError",
            ],
        ),
        (
            "BT-265 bool(query) refused on unawaited async query objects",
            [
                r"bool\(query\)",
                r"FindOne",
                r"FindMany",
                r"UpdateOne",
                r"UpdateMany",
                r"DeleteOne",
                r"DeleteMany",
                r"ReplaceOne",
                r"AggregationQuery",
                r"QueryError",
                r"await",
            ],
        ),
        (
            "BT-265 @iterative_migration non-None return guard",
            [
                r"@iterative_migration",
                r"non-`?None`?",
                r"MigrationDefinitionError",
                r"defaults",
            ],
        ),
        (
            "BT-220 bare @iterative_migration without parentheses",
            [
                r"@iterative_migration",
                r"without parentheses",
                r"@iterative_migration\(\)",
                r"document_models",
                r"MigrationDefinitionError",
            ],
        ),
        (
            "BT-218 User.password_hash and Token.secret_hash are Sensitive[str]",
            [
                r"User\.password_hash",
                r"Token\.secret_hash",
                r"Sensitive\[str\]",
                r"\[redacted\]",
                r"\.reveal\(\)",
            ],
        ),
        (
            "BT-218 can(..., None) / acan(..., None) fail closed on object rules",
            [
                r"can\(",
                r"acan\(",
                r"None",
                r"object rule",
                r"UsageError",
            ],
        ),
        (
            "BT-218 child Settings inherits safety flags",
            [
                r"Settings",
                r"inherit|ancestor",
                r"use_soft_delete",
                r"use_revision",
                r"use_state_management",
                r"validate_on_save",
            ],
        ),
        (
            "BT-218 Document.save() replaces the whole row and drops undeclared keys",
            [
                r"Document\.save\(\)",
                r"undeclared keys",
                r"save_changes\(\)",
                r"update\(\)",
                r"2\.2\.0",
            ],
        ),
        (
            "BT-218 Query == and != expressions have no truth value",
            [
                r"==",
                r"!=",
                r"no truth value",
                r"bool\(",
                r"QueryError",
                r"silently",
            ],
        ),
        (
            "BT-218 initialized Document model class names must be unique",
            [
                r"Document",
                r"unique",
                r"init_beanie\(\)",
                r"InitError|ModelError",
            ],
        ),
        (
            "BT-218 Document.update(..., upsert=True) is refused",
            [
                r"upsert=True",
                r"UsageError",
                r"save\(\)",
                r"upsert\(",
            ],
        ),
        (
            "BT-260 Document subclass omitting Settings.name under named ancestor",
            [
                r"Settings\.name",
                r"is_root",
                r"InitError",
                r"2\.2\.0",
            ],
        ),
        (
            "BT-261 JSON dump with by_alias=True writes _id for fetched linked docs",
            [
                r"by_alias=True",
                r"`_id`",
                r"2\.2\.0",
                r"`id`",
                r"fetched",
            ],
        ),
        (
            "BT-261 find/get with fetch_links=True keeps unfetched Link for gone list target",
            [
                r"fetch_links=True",
                r"unfetched `Link`",
                r"isinstance\(",
                r"dropped",
            ],
        ),
        (
            "BT-261 Optional[Indexed(...)] and Indexed(...) | None create their index",
            [
                r"Optional\[Indexed\(",
                r"Indexed\([^)]*\)\s*\\?\|\s*None",
                r"index",
                r"indexed-optional-upgrade\.md",
            ],
        ),
        (
            "BT-261 init_beanie stops on a view that is not as declared",
            [
                r"ViewChangedError",
                r"on_view_change=ViewChange\.RECREATE",
                r"ViewChange\.WARN",
                r"2\.2\.0",
            ],
        ),
        (
            "BT-261 text + Model.field builds AggExpr; raw pipelines/Expr refuse it",
            [
                r"AggExpr",
                r"QueryError",
                r'f"\$\{Model\.field\}"',
                r"str\(Model\.field\)",
            ],
        ),
        (
            "BT-148 row 1294 bare id: Any raises ModelError at init_beanie()",
            [
                r"id: Any",
                r"Any\s*\\?\|\s*None",
                r"Annotated\[Any",
                r"ModelError",
                r"init_beanie\(\)",
            ],
        ),
    ]

    def _matches_all(unit: str, patterns: list[str]) -> bool:
        return all(re.search(pat, unit, re.IGNORECASE) for pat in patterns)

    missing_migrating: list[str] = []
    for label, patterns in scoped_contracts:
        if not any(_matches_all(unit, patterns) for unit in migrating_units):
            missing_migrating.append(label)

    assert missing_migrating == [], (
        "migrating-from-2x.md is missing scoped entries:\n"
        + "\n".join(missing_migrating)
    )

    # BT-261 soft delete with stale copy: must explicitly say it no longer
    # raises RevisionIdWasChanged (not checked) and returns deleted_count=0.
    soft_delete_matches = _fence_aware_sections(
        migrating_text,
        ("### Soft delete delete() writes only the deleted mark",),
    )
    assert soft_delete_matches
    soft_delete_sec = soft_delete_matches[0]
    assert re.search(
        r"no longer raises `?RevisionIdWasChanged`?", soft_delete_sec
    )
    assert "not checked" in soft_delete_sec
    assert "WriterResult(deleted_count=0)" in soft_delete_sec


def test_deprecation_members_and_renames_have_rows_in_migration_guide():
    migrating_text = MIGRATING_DOC.read_text(encoding="utf-8")
    all_rows = _all_table_row_lines(migrating_text)
    all_units = (
        _fence_aware_sections(migrating_text, ("### ", "#### ")) + all_rows
    )

    # 1. Every deprecated member in beanie._deprecation.MEMBERS must appear as
    # an exact 2-column old_key -> member.new row in '### Deprecated members'.
    deprecated_rows = _table_rows(
        _section(migrating_text, "### Deprecated members")
    )
    missing_members: list[str] = []
    for old_key, member in DEPRECATED_MEMBERS.items():
        if not any(
            len(row) >= 2
            and row[0] == f"`{old_key}`"
            and row[1] == f"`{member.new}`"
            for row in deprecated_rows
        ):
            missing_members.append(f"{old_key} -> {member.new}")

    assert missing_members == [], (
        "beanie._deprecation.MEMBERS pairs missing from '### Deprecated members' "
        "in migrating-from-2x.md:\n" + "\n".join(missing_members)
    )

    # 2. Every move/removal in beanie._renames.json must appear in its proper
    # scoped table row or section in migrating-from-2x.md.
    root_map_rows = _table_rows(
        _section(migrating_text, "### The map and the warnings")
    )
    deep_map_rows = _table_rows(
        _section(migrating_text, "### The deep paths of 2.x (`beanie.odm.*`)")
    )
    renamed_err_rows = _table_rows(
        _section(migrating_text, "### Renamed 2.x exception classes")
    )

    missing_renames: list[str] = []
    for entry in load_renames():
        if entry.kind == "move":
            if entry.old_module == "beanie":
                ok = any(
                    len(row) >= 3
                    and f"`{entry.new_module}`" in row[1]
                    and f"`{entry.old_name}`" in row[2]
                    for row in root_map_rows
                )
            elif entry.old_module.startswith(
                ("beanie.odm.", "beanie.migrations.")
            ):
                ok = any(
                    len(row) >= 3
                    and row[0] == f"`{entry.old_module}`"
                    and row[1] == f"`{entry.new_module}`"
                    and f"`{entry.old_name}`" in row[2]
                    for row in deep_map_rows
                )
            elif entry.old_module == "beanie.exceptions":
                ok = any(
                    len(row) >= 2
                    and row[0] == f"`{entry.old_name}`"
                    and row[1] == f"`{entry.new_name}`"
                    for row in renamed_err_rows
                )
            else:
                ok = False
            if not ok:
                missing_renames.append(
                    f"move {entry.old_module}.{entry.old_name} -> "
                    f"{entry.new_module}.{entry.new_name}"
                )
        elif entry.kind == "removed":
            if entry.old_module == "Settings":
                name_pat = rf"Settings\.{re.escape(entry.old_name)}|`{re.escape(entry.old_name)}`"
                ok = any(
                    re.search(name_pat, unit)
                    and "Settings" in unit
                    and re.search(r"removed|gone", unit, re.IGNORECASE)
                    for unit in all_units
                )
            elif entry.old_module in ("beanie", "beanie.exceptions"):
                ok = any(
                    f"`{entry.old_name}`" in unit
                    and re.search(r"removed|gone", unit, re.IGNORECASE)
                    for unit in all_units
                )
            else:
                ok = any(
                    entry.old_module in unit
                    and entry.old_name in unit
                    and re.search(r"removed|gone", unit, re.IGNORECASE)
                    for unit in all_units
                )
            if not ok:
                missing_renames.append(
                    f"removed {entry.old_module}.{entry.old_name}"
                )

    assert missing_renames == [], (
        "beanie._renames.json entries missing from scoped rows/sections in "
        "migrating-from-2x.md:\n" + "\n".join(missing_renames)
    )
    assert "StateNotEnabledError" not in migrating_text
    assert any(
        len(row) >= 2
        and row[0] == "`StateManagementIsTurnedOff`"
        and row[1] == "`StateManagementOffError`"
        for row in renamed_err_rows
    )
