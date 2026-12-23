"""`MergeStrategy` belongs to the document/state layer (`beanie.documents`),
not `beanie.actions` (BEANI-2367, Roman decision 1088 A): `beanie.actions`
has no `MergeStrategy` and no alias; the 2.x root and `beanie.odm.documents`
imports warn and point to `beanie.documents.MergeStrategy`."""

import warnings

import pytest

import beanie
import beanie.actions
import beanie.documents
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

STATE_PAGE = REPOSITORY / "docs" / "odm" / "state-management.md"


def test_merge_strategy_lives_in_beanie_documents():
    assert "MergeStrategy" in beanie.documents.__all__
    strategy = beanie.documents.MergeStrategy
    assert strategy.__module__ == "beanie.documents"
    assert strategy.LOCAL.value == "local"
    assert strategy.REMOTE.value == "remote"


def test_merge_strategy_is_removed_from_beanie_actions():
    name = "MergeStrategy"
    assert name not in beanie.actions.__all__
    assert not hasattr(beanie.actions, name)
    with pytest.raises(
        AttributeError, match="has no attribute 'MergeStrategy'"
    ):
        getattr(beanie.actions, name)


def test_old_root_import_warns_and_points_to_beanie_documents():
    name = "MergeStrategy"
    with pytest.warns(
        DeprecationWarning, match=r"use beanie\.documents\.MergeStrategy\."
    ):
        strategy = getattr(beanie, name)
    assert strategy is beanie.documents.MergeStrategy


def test_old_beanie_odm_documents_import_returns_the_same_enum():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import beanie.odm.documents as legacy_docs

    assert legacy_docs.MergeStrategy is beanie.documents.MergeStrategy
    assert legacy_docs.MergeStrategy.__module__ == "beanie.documents"


def test_docs_state_management_imports_merge_strategy_from_beanie_documents():
    text = STATE_PAGE.read_text(encoding="utf8")
    assert "from beanie.documents import MergeStrategy" in text
    assert "from beanie.actions import MergeStrategy" not in text
