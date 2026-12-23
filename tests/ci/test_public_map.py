"""The module map of the public API of v3 (#570, #579).

One rule: a public name has one home, the module of what it is. The root
`beanie` holds the base classes and the start. This file is the map. A name
that is added to `__all__` of a module of the map without a row here, a name
that appears in two modules, a docs example that imports a name from the
wrong place, and an old root import that no longer works all fail a test.

The errors have their own test (test_exceptions_home.py).
"""

import importlib
import json
import re
import types
import warnings
from pathlib import Path

import pytest

import beanie
from tests.support.process import REPOSITORY

REPO = REPOSITORY

# What the root keeps (the map). The rows marked pending wait for another
# task and leave the root there: DocumentWithSoftDelete
# (#515). The root is the base and the start (decision 78 A of Roman):
# Page is in beanie.queries, DocumentState and ViewChange in beanie.documents
# (BEANI-1889).
ROOT = {
    "Database",
    "Document",
    "DocumentConfig",
    "View",
    "ViewConfig",
    "init_beanie",
    "InitResult",
}

MAP = {
    "beanie.fields": {
        "PydanticObjectId",
        "BeanieObjectId",
        "Indexed",
        "Sensitive",
        "Encrypted",
        "Keys",
        "MongoAutomatic",
        "MongoExplicit",
        "MongoQueryable",
        "QueryRange",
        "Search",
        "client_encryption_options",
        "AesGcm256",
        "AesGcmSiv",
        "AesSiv",
        "ChaCha20Poly1305",
        "Link",
        "BackLink",
        "LinkList",
        "BackLinkList",
        "LinkStatus",
        "WriteRules",
        "DeleteRules",
        "RestoreRules",
        "StoredFile",
        "FileRule",
        "Embedded",
        "FieldRef",
        "Vector",
        "VectorIndex",
        "VectorFilter",
        "VectorSearchScore",
        "SearchIndex",
        "SearchScore",
        "AutoEmbedIndex",
        "RankFusionScore",
        "RankFusionDetails",
        "IndexModelField",
        "DecimalAnnotation",
        "BsonBinary",
        "ref",
        "matched",
        "each",
        "where",
    },
    "beanie.actions": {
        "before_event",
        "after_event",
        "register_action",
        "before_field_change",
        "Insert",
        "Replace",
        "Save",
        "SaveChanges",
        "Restore",
        "ValidateOnSave",
        "Delete",
        "Update",
        "Before",
        "After",
        "SkipActionsOn",
        "ActionDirections",
        "EventTypes",
    },
    "beanie.migrations": {
        "iterative_migration",
        "free_fall_migration",
        "IterativeMigration",
        "RunningDirections",
    },
    "beanie.settings": {"TimeSeriesConfig", "Granularity"},
    "beanie.queries": {
        "SortDirection",
        "UpdateResponse",
        "FindOneOptions",
        "FindOptions",
        "ReadOptions",
        "ScopeOptions",
        "ScopedAggregateOptions",
        "ScopedDistinctOptions",
        "Frame",
        "FindMany",
        "FindOne",
        "UpdateMany",
        "UpdateOne",
        "ReplaceOne",
        "DeleteMany",
        "DeleteOne",
        "AggregationQuery",
        "Page",
        "OnError",
        "ReadResult",
        "RowError",
        "FrameGroupBy",
        "FrameBucketBy",
        "scope_stages",
    },
    # Document and View are defined here and re-exported by the root (decision
    # 78 A of Roman); DocumentState and ViewChange are written in _odm, their
    # private home (row 846 B)
    "beanie.documents": {
        "Document",
        "DocumentConfig",
        "DocumentState",
        "Lifecycle",
        "MergeStrategy",
        "Origin",
        "View",
        "ViewChange",
        "ViewConfig",
    },
    "beanie.bulk": {"BulkWriter", "WriterResult", "QueuedOperations"},
    "beanie.database": {
        "Database",
        "add_database",
        "DatabaseRef",
        "Privileges",
        "ServerInfo",
    },
    "beanie.cache": {"CacheBackend", "CacheRead", "LRUCache"},
}

# Old name at the root -> (new module, new name): the old import still works,
# with a DeprecationWarning that names the new import (decision 159).
# Names that were never at the root of a release (new in 3.0 development, or
# only in a deep path): they move without a shim.
NEVER_RELEASED = {
    "IndexModelField",
    "Frame",
    "RestoreRules",
    # the event of restore() is new in 3.0 (BEANI-504, decision 568 B)
    "Restore",
    "OnConflict",
    # the classes of a list of links are new in 3.0 (decision 314, #951)
    "LinkList",
    "BackLinkList",
    "LinkStatus",
    # the function of several databases is new in 3.0 (BEANI-1908, decision
    # 554 A): it was never at the root and has no old name
    "add_database",
    # register_action was only in the deep path beanie.odm.actions (BEANI-843)
    "register_action",
    # the query classes were only in the deep path beanie.odm.queries (302)
    "FindMany",
    "FindOne",
    "UpdateMany",
    "UpdateOne",
    "ReplaceOne",
    "DeleteMany",
    "DeleteOne",
    "AggregationQuery",
    "FieldRef",
    # the helper of a typed field reference is new in 3.0 (BEANI-625)
    "ref",
    # the positional operators of an update are new in 3.0 (BEANI-620)
    "matched",
    "each",
    "where",
    # the one result type of all writes is new in 3.0 (BEANI-586, row 761 A)
    "WriterResult",
    # new in 3.0 (decision 78 A): the result page of a query and the
    # names of the document module
    "Page",
    # the option types of a find (BEANI-2071): new in 3.0
    "FindOneOptions",
    "FindOptions",
    "ReadOptions",
    "ScopeOptions",
    "ScopedAggregateOptions",
    "ScopedDistinctOptions",
    "DocumentState",
    "ViewChange",
    # the public homes of types that stood private in public signatures
    # (BEANI-1883 step 2): they were never at the root
    "ActionDirections",
    "EventTypes",
    "DatabaseRef",
    "ServerInfo",
    "Lifecycle",
    "Origin",
    "FrameGroupBy",
    "FrameBucketBy",
    "IterativeMigration",
    "RunningDirections",
    "QueuedOperations",
    # the encrypted field of BEANI-1977 is new in 3.0
    "Encrypted",
    "Keys",
    "MongoAutomatic",
    "MongoExplicit",
    "MongoQueryable",
    "QueryRange",
    "Search",
    # the suggested options of the client of Queryable Encryption (row 953 B)
    "client_encryption_options",
    "AesGcm256",
    "AesGcmSiv",
    "AesSiv",
    "ChaCha20Poly1305",
}

# Defined in beanie.documents / beanie.database and re-exported by the root.
ROOT_RE_EXPORTS = {
    "Database",
    "Document",
    "DocumentConfig",
    "View",
    "ViewConfig",
}

HOMES = {
    name: (module, name)
    for module, names in MAP.items()
    for name in names
    if module not in ("beanie.cache",)
    and name not in NEVER_RELEASED
    and name not in ROOT_RE_EXPORTS
}

# The names that the root of Beanie 2.2.0 had (checked on a real 2.2.0). Only
# these warn when they are read from the root (decision 967 B of Roman); a
# name that 2.2.0 never had is an `AttributeError` there, as in 2.2.0.
ROOT_OF_2_2_0 = {
    entry.split(":", 1)[1]
    for entry in json.loads(
        (Path(__file__).parent / "old_names_in_2_2_0.json").read_text()
    )
    if entry.startswith("beanie:")
}
MOVED = {name: home for name, home in HOMES.items() if name in ROOT_OF_2_2_0}
NEW_IN_3_0 = set(HOMES) - set(MOVED)

# Every name that is not at the root any more: no source may import it from
# there.
LEFT_THE_ROOT = set(HOMES) | NEVER_RELEASED


def _module(name):
    return importlib.import_module(name)


@pytest.mark.parametrize("module", sorted(MAP))
def test_a_module_of_the_map_lists_exactly_its_names(module):
    listed = set(_module(module).__all__)
    assert not listed - MAP[module], (
        f"New public name in {module}: {sorted(listed - MAP[module])}. Add "
        "it to the map in tests/ci/test_public_map.py on purpose, or make "
        "it private."
    )
    assert not MAP[module] - listed, (
        f"Gone from {module}: {sorted(MAP[module] - listed)}"
    )


def test_the_root_keeps_only_its_closed_list():
    assert set(beanie.__all__) == ROOT


def test_the_root_exports_nothing_that_has_a_home_elsewhere():
    elsewhere = {n for names in MAP.values() for n in names}
    assert not set(beanie.__all__) & elsewhere - ROOT_RE_EXPORTS


def test_one_name_has_one_home():
    homes = {}
    for module, names in {**MAP, "beanie": ROOT}.items():
        for name in names:
            homes.setdefault(name, []).append(module)
    twice = {
        n: m
        for n, m in homes.items()
        if len(m) > 1 and n not in ROOT_RE_EXPORTS
    }
    assert not twice, f"A name is exported from two modules: {twice}"


@pytest.mark.parametrize("old, where", sorted(MOVED.items()))
def test_an_old_root_import_works_with_a_warning_that_names_the_new_one(
    old, where
):
    module, new = where
    with pytest.warns(DeprecationWarning, match="is deprecated") as caught:
        value = getattr(beanie, old)
    assert f"use {module}.{new}." in str(caught[0].message)
    assert value is getattr(_module(module), new)


@pytest.mark.parametrize("name", sorted(NEW_IN_3_0))
def test_a_name_that_2_2_0_never_had_is_an_attribute_error_at_the_root(name):
    """A name added in 3.0 was never at the root of 2.2.0: no warning, no
    old-name shim (decision 967 B)."""
    assert not hasattr(beanie, name)


def test_a_moved_name_is_not_in_dir_and_hasattr_is_honest():
    assert "Link" not in dir(beanie)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        assert hasattr(beanie, "Link")
    assert not hasattr(beanie, "NoSuchName")


@pytest.mark.parametrize("module", sorted(MAP))
def test_classes_and_functions_say_they_live_in_the_public_module(module):
    loaded = _module(module)
    wrong = []
    for name in loaded.__all__:
        value = getattr(loaded, name)
        if isinstance(value, (type, types.FunctionType)):
            if value.__module__ != module:
                wrong.append((name, value.__module__))
    assert not wrong, wrong


# The docs show imports by the map.

_IMPORT = re.compile(
    r"^[ \t]*from[ \t]+(beanie[\w.]*)[ \t]+import[ \t]+"
    r"(\([^)]*\)|[^\n]+)",
    re.M,
)


# The migration guide shows the old imports on purpose.
_GUIDES = {"docs/project/migrating-from-2x.md"}


def _doc_files(root: Path) -> list[Path]:
    """The documents of the project: README, the pages of docs/ and the
    examples. A folder named `build` or `_build` holds the generated site (it
    is not in git, a checkout may have it): it is not read."""
    files = [root / "README.md"]
    files += [
        f
        for f in sorted((root / "docs").rglob("*.md"))
        if f.relative_to(root).as_posix() not in _GUIDES
        and not {"build", "_build"} & set(f.relative_to(root).parts)
    ]
    files += sorted((root / "examples").rglob("*.py"))
    return files


def _doc_imports():
    files = _doc_files(REPO)
    for path in files:
        text = path.read_text(encoding="utf8")
        for match in _IMPORT.finditer(text):
            names = re.sub(r"#[^\n]*|[()]", " ", match.group(2))
            for token in names.replace("\n", " ").split(","):
                token = token.strip().split(" as ")[0].strip()
                if re.fullmatch(r"\w+", token):
                    yield (
                        path.relative_to(REPO).as_posix(),
                        match.group(1),
                        token,
                    )


def test_no_doc_imports_from_the_implementation():
    bad = sorted(
        {
            f"{path}: from {module} import {name}"
            for path, module, name in _doc_imports()
            if module.startswith("beanie._odm")
        }
    )
    assert not bad, bad


def test_every_root_import_in_the_docs_is_in_the_closed_list():
    bad = sorted(
        {
            f"{path}: from beanie import {name}"
            for path, module, name in _doc_imports()
            if module == "beanie"
            and name not in ROOT
            and name not in {"agg", "search", "operators", "charts"}
            and name
            not in {
                "exceptions",
                "fields",
                "actions",
                "migrations",
                "settings",
                "queries",
                "bulk",
                "database",
                "cache",
                "fastapi",
                "sync",
                "embedding_worker",
                "queue",
                "auth",
                "admin",
                "graphql",
            }
        }
    )
    assert not bad, bad


def test_every_doc_import_of_a_map_module_resolves():
    bad = []
    for path, module, name in sorted(set(_doc_imports())):
        if module in MAP or module == "beanie.exceptions":
            if not hasattr(_module(module), name):
                bad.append(f"{path}: from {module} import {name}")
    assert not bad, bad


# No file of the package or of the tests writes an old root import, not even
# inside a string (a generated migration file or model is user code too).

_OLD_ROOT_IMPORT = re.compile(
    r"from beanie import[ \t]+(\([^)]*\)|[^\n\"\\]+)"
)
_MAY_NAME_OLD_IMPORTS = {
    "tests/ci/test_public_map.py",
    "tests/test_deprecations_k22.py",
}


def test_no_source_writes_an_old_root_import():
    old = LEFT_THE_ROOT
    bad = []
    for base in ("beanie", "tests"):
        for path in sorted((REPO / base).rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if rel in _MAY_NAME_OLD_IMPORTS:
                continue
            text = path.read_text(encoding="utf8")
            for match in _OLD_ROOT_IMPORT.finditer(text):
                names = set(re.findall(r"\w+", match.group(1)))
                if names & old:
                    bad.append(f"{rel}: {sorted(names & old)}")
    assert not bad, bad


def test_the_generated_site_is_not_read_as_a_document(tmp_path):
    (tmp_path / "README.md").write_text("text", encoding="utf8")
    for name in ("docs/odm/page.md", "docs/build/content/page.md"):
        page = tmp_path / name
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("from beanie import Link" + chr(10), encoding="utf8")
    found = {f.relative_to(tmp_path).as_posix() for f in _doc_files(tmp_path)}
    assert found == {"README.md", "docs/odm/page.md"}
