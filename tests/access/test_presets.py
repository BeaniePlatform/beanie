"""Role presets table (`PRESETS`, `Preset`, `preset`, `presets_of`)."""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._presets import PRESETS, preset, presets_of

pytestmark = pytest.mark.unit

READ_SIDE = {Right.READ, Right.QUERY, Right.EXPORT, Right.HISTORY}


def test_preset_names_are_in_canonical_order() -> None:
    assert [p.name for p in PRESETS] == [
        "viewer",
        "editor",
        "guest",
        "analyst",
        "read-only-strict",
    ]


def test_viewer_and_editor_keep_the_power_of_their_modes() -> None:
    viewer = preset("viewer").role("viewer")
    assert viewer.mode is Mode.READ_ONLY
    assert viewer.collections is Collections.ALL
    assert viewer.rights == Mode.READ_ONLY.rights | {Right.ASSISTANT}

    editor = preset("editor").role("editor")
    assert editor.mode is Mode.NO_DELETE
    assert editor.collections is Collections.ALL
    assert editor.rights == Mode.NO_DELETE.rights | {Right.ASSISTANT}


def test_analyst_is_viewer_plus_direct_notebook() -> None:
    analyst = preset("analyst").role("analyst", notebook_login="analysts")
    assert analyst.mode is Mode.READ_ONLY
    assert analyst.collections is Collections.ALL
    assert analyst.rights == frozenset(READ_SIDE) | {
        Right.ASSISTANT,
        Right.NOTEBOOK,
    }


def test_read_only_strict_reads_and_queries_only() -> None:
    strict = preset("read-only-strict").role("strict")
    assert strict.mode is Mode.READ_ONLY
    assert strict.rights == frozenset({Right.READ, Right.QUERY})


def test_guest_reads_only_named_collections_and_requires_at_least_one() -> (
    None
):
    guest = preset("guest").role("guest", [Name("orders"), Prefix("faq")])
    assert guest.mode is Mode.READ_ONLY
    assert guest.collections is Collections.SELECTED
    assert guest.select == (Name("orders"), Prefix("faq"))
    assert guest.rights == frozenset({Right.READ})

    with pytest.raises(
        AccessError, match="needs at least one collection"
    ) as err:
        preset("guest").role("guest")
    assert err.value.beanie_hint


def test_unknown_preset_lists_known_names() -> None:
    with pytest.raises(AccessError, match="no preset 'boss'") as err:
        preset("boss")
    assert "viewer" in (err.value.beanie_hint or "")


def test_presets_of_matches_preset_roles_and_returns_empty_for_custom() -> (
    None
):
    assert presets_of(preset("viewer").role("v")) == ("viewer",)
    assert presets_of(preset("editor").role("e")) == ("editor",)
    assert presets_of(preset("guest").role("g", [Name("orders")])) == (
        "guest",
    )
    custom = AccessRole(
        name="custom",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("secret"),),
        rights=preset("viewer").rights,
    )
    assert presets_of(custom) == ()
