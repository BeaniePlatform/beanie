"""Contract tests for deprecated 2.2.0 exception aliases and RemovedNameError."""

import ast
import importlib
import re
import warnings
from pathlib import Path

import pytest

import beanie
import beanie.exceptions as exceptions
from beanie._deprecation import deprecation_text
from beanie._renames import by_old
from beanie.exceptions import BeanieError, RemovedNameError, UsageError

pytestmark = pytest.mark.contract

SOURCE = Path(beanie.__file__).parent

# The 10 exception names of 2.2.0 that have a v3 successor
DEPRECATED = {
    "ApplyChangesException": "ApplyChangesError",
    "CollectionWasNotInitialized": "CollectionNotInitializedError",
    "DocumentNotFound": "DocumentNotFoundError",
    "DocumentWasNotSaved": "DocumentNotSavedError",
    "MigrationException": "MigrationError",
    "NotSupported": "NotSupportedError",
    "RevisionIdWasChanged": "RevisionConflictError",
    "StateManagementIsTurnedOff": "StateManagementOffError",
    "StateNotSaved": "StateNotSavedError",
    "ViewWasNotInitialized": "ViewNotInitializedError",
}

# Exception names of 2.2.0 whose situation cannot occur any more
REMOVED_EXCEPTIONS = [
    "Deprecation",
    "UnionDocNotInited",
    "UnionHasNoRegisteredDocs",
    "DocWasNotRegisteredInUnionClass",
    "DocumentAlreadyCreated",
    "ViewHasNoSettings",
    "WrongDocumentUpdateStrategy",
]

# Unreleased v3 draft names: no alias, no warning
NEVER_RELEASED = {
    "InvalidQuery": "QueryError",
    "InvalidUpdate": "UpdateError",
    "InvalidModel": "ModelError",
    "InvalidInit": "InitError",
    "InvalidSearchDefinition": "SearchDefinitionError",
    "InvalidCursor": "CursorError",
    "DocumentWithoutId": "MissingIdError",
    "DatabaseMismatch": "DatabaseMismatchError",
    "VectorSearchFilterNotAllowed": "VectorFilterNotAllowedError",
    "EmbeddingDimensionMismatch": "EmbeddingDimensionError",
    "MissingDependency": "MissingDependencyError",
    "VectorIndexNotFound": "VectorIndexNotFoundError",
    "SearchIndexNotFound": "SearchIndexNotFoundError",
    "AnchorNotFound": "AnchorNotFoundError",
    "DocumentGone": "DocumentGoneError",
    "ViewChanged": "ViewChangedError",
    "SearchIndexDefinitionConflict": "SearchIndexConflictError",
    "EmbeddingWorkerResumeLost": "EmbeddingResumeLostError",
    "EmbeddingWorkerAlreadyRunning": "EmbeddingWorkerRunningError",
    "SearchNotSupported": "SearchNotSupportedError",
    "FileNotAttached": "FileNotAttachedError",
    "FileTooLarge": "FileTooLargeError",
    "FileMissing": "FileMissingError",
    "ExpectedCountMismatch": "ExpectedCountError",
    "WeakPassword": "WeakPasswordError",
    "InvalidIdentifier": "IdentifierError",
    "IdentifierTaken": "IdentifierTakenError",
    "UnsupportedHash": "UnsupportedHashError",
    "IdentityConflict": "IdentityConflictError",
    "InvalidToken": "TokenError",
    "TokenReused": "TokenReusedError",
    "TooManyAttempts": "TooManyAttemptsError",
    "NotebookBusy": "NotebookBusyError",
    "UnknownProvider": "UnknownProviderError",
}

REMOVED_PUBLIC_NAMES = [
    ("beanie", "UnionDoc"),
    ("beanie", "DocumentWithSoftDelete"),
    ("beanie.odm.union_doc", "UnionDoc"),
    ("beanie.exceptions", "UnionDocNotInited"),
    ("beanie.exceptions", "ViewHasNoSettings"),
    ("beanie.actions", "OnConflict"),
    ("beanie", "ActionConflictResolution"),
]


def _identifiers(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.add(node.name)
    return found


def test_deprecation_text_names_no_version():
    assert deprecation_text("Old", "New") == (
        "Old is deprecated, use New. It will be removed in a future release."
    )


@pytest.mark.parametrize("old, new", sorted(DEPRECATED.items()))
def test_released_alias_imports_with_deprecation_warning(old, new):
    with pytest.warns(DeprecationWarning, match=old) as caught:
        found = getattr(exceptions, old)
    assert found is getattr(exceptions, new)
    assert str(caught[0].message) == (
        f"{old} is deprecated, use {new}. "
        "It will be removed in a future release."
    )
    assert caught[0].filename == __file__


@pytest.mark.parametrize("old, new", sorted(DEPRECATED.items()))
def test_old_except_clause_catches_new_exception_class(old, new):
    with pytest.warns(DeprecationWarning, match=old):
        old_class = getattr(exceptions, old)
    with pytest.raises(old_class):
        raise getattr(exceptions, new)("boom")


@pytest.mark.parametrize("old", sorted(DEPRECATED))
def test_deprecated_alias_is_excluded_from_dir_and_all(old):
    assert old not in dir(exceptions)
    assert old not in exceptions.__all__


@pytest.mark.parametrize("name", REMOVED_EXCEPTIONS)
def test_removed_exception_name_raises_removed_name_error(name):
    with pytest.raises(RemovedNameError) as caught:
        getattr(exceptions, name)
    text = str(caught.value)
    assert f"{name} was removed. There is no replacement:" in text
    assert "never" not in text
    assert "UnionDoc itself" not in text


@pytest.mark.parametrize("old, new", sorted(NEVER_RELEASED.items()))
def test_unreleased_draft_name_raises_attribute_error_without_warning(
    old, new
):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(AttributeError):
            getattr(exceptions, old)
    assert old not in exceptions.__all__
    assert isinstance(getattr(exceptions, new), type)


def test_beanie_source_uses_no_old_exception_names():
    old = set(DEPRECATED) | set(NEVER_RELEASED)
    hits: dict[str, list[str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        names = _identifiers(ast.parse(path.read_text(encoding="utf-8")))
        used = sorted(names & old)
        if used:
            hits[str(path.relative_to(SOURCE))] = used
    assert hits == {}


def test_every_deprecated_and_removed_exception_has_a_renames_row():
    table = by_old()
    for old, new in DEPRECATED.items():
        row = table["beanie.exceptions", old]
        assert row.kind == "move"
        assert row.new_name == new
        assert row.new_module == "beanie.exceptions"
    for name in REMOVED_EXCEPTIONS:
        assert table["beanie.exceptions", name].kind == "removed"
    assert re.fullmatch(
        r"\d+\.\d+", table["beanie.exceptions", "NotSupported"].since
    )


@pytest.mark.parametrize("module, name", REMOVED_PUBLIC_NAMES)
def test_removed_name_is_beanie_error_and_import_error(module, name):
    with pytest.raises(RemovedNameError) as caught:
        getattr(importlib.import_module(module), name)
    error = caught.value
    assert isinstance(error, BeanieError)
    assert isinstance(error, ImportError)
    assert not isinstance(error, UsageError)
    assert f"`{module}.{name}` was removed in Beanie 3.0" in str(error)


def test_from_import_of_removed_name_is_caught_by_import_error():
    def _do_import() -> object:
        from beanie import UnionDoc

        return UnionDoc

    with pytest.raises(ImportError) as caught:
        _do_import()
    assert isinstance(caught.value, RemovedNameError)
    assert "is_root" in str(caught.value)


def test_unknown_name_still_raises_attribute_error():
    with pytest.raises(AttributeError):
        beanie.NoSuchNameAtAll


def test_removed_name_in_legacy_shim_module_raises_removed_name_error():
    def _do_import() -> object:
        from beanie.odm.utils.update_merge import ActionConflictResolution

        return ActionConflictResolution

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        with pytest.raises(RemovedNameError) as caught:
            _do_import()
    assert "OnConflict" in str(caught.value)
