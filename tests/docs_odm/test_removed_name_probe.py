"""BEANI-1635 (decision 776 C): docs/odm/errors.md says that `hasattr()` and
`getattr(module, name, default)` on a removed name raise `RemovedNameError`,
and that `try: from ... import X / except ImportError` is the way to test."""

import pytest

import beanie
import beanie.exceptions
from beanie.exceptions import BeanieError, RemovedNameError


def test_hasattr_on_a_removed_name_raises_removed_name_error():
    with pytest.raises(RemovedNameError):
        hasattr(beanie.exceptions, "UnionDocNotInited")


def test_getattr_with_a_default_raises_too():
    with pytest.raises(RemovedNameError):
        getattr(beanie.exceptions, "UnionDocNotInited", None)


def test_the_import_form_of_the_page_works():
    caught = False
    try:
        beanie.exceptions.UnionDocNotInited
    except ImportError:
        caught = True
    assert caught
    with pytest.raises(ImportError):
        from beanie.exceptions import (
            UnionDocNotInited,  # ruff: ignore[unused-import]
        )


def test_a_removed_name_of_the_package_behaves_the_same():
    with pytest.raises(RemovedNameError):
        hasattr(beanie, "DocumentWithSoftDelete")
    with pytest.raises(ImportError):
        from beanie import (
            DocumentWithSoftDelete,  # ruff: ignore[unused-import]
        )


def test_the_error_is_a_beanie_error_and_an_import_error():
    assert issubclass(RemovedNameError, BeanieError)
    assert issubclass(RemovedNameError, ImportError)
    assert not issubclass(RemovedNameError, AttributeError)
