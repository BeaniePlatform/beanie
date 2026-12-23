"""Modes, rights, the `Policy` object, and `Effective` role evaluation."""

from __future__ import annotations

from typing import Any

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR, Authority, TokenLimit
from beanie.exceptions import AccessError, PolicyError, PolicySettingsError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective

pytestmark = pytest.mark.unit

R, A, EXP, HIST, INS, UPD, DEL = (
    Right.READ,
    Right.QUERY,
    Right.EXPORT,
    Right.HISTORY,
    Right.CREATE,
    Right.EDIT,
    Right.DELETE,
)


def test_read_only_can_only_read_query_export_and_see_history() -> None:
    assert Mode.READ_ONLY.rights == {R, A, EXP, HIST}


def test_no_delete_adds_insert_and_update() -> None:
    assert Mode.NO_DELETE.rights == {R, A, EXP, HIST, INS, UPD}


def test_full_has_everything() -> None:
    assert Mode.FULL.rights == {
        R,
        A,
        EXP,
        HIST,
        INS,
        UPD,
        DEL,
    }


def test_each_mode_contains_the_previous_one() -> None:
    assert Mode.READ_ONLY.rights < Mode.NO_DELETE.rights
    assert Mode.NO_DELETE.rights < Mode.FULL.rights


@pytest.mark.parametrize(
    "text,mode",
    [
        ("read-only", Mode.READ_ONLY),
        ("read_only", Mode.READ_ONLY),
        ("READ-ONLY", Mode.READ_ONLY),
        ("no-delete", Mode.NO_DELETE),
        ("no_delete", Mode.NO_DELETE),
        ("full", Mode.FULL),
    ],
)
def test_parse_mode(text: str, mode: Mode) -> None:
    assert Mode.parse(text) is mode


def test_parse_rejects_unknown_modes_with_the_valid_ones() -> None:
    with pytest.raises(AccessError, match="read-only"):
        Mode.parse("admin")


def test_the_default_policy_is_read_only() -> None:
    assert Policy().mode is Mode.READ_ONLY


def test_collection_deny_wins_over_allow() -> None:
    policy = Policy(
        collections_allow=(Prefix("orders"), Prefix("system.")),
        collections_deny=(Name("orders_secret"), Prefix("system.")),
    )
    assert policy.collection_allowed("orders")
    assert policy.collection_allowed("orders_2024")
    assert not policy.collection_allowed("orders_secret")
    assert not policy.collection_allowed("system.users")
    assert not policy.collection_allowed("customers")


def test_system_collections_are_denied_by_default() -> None:
    policy = Policy()
    assert not policy.collection_allowed("system.profile")
    assert policy.collection_allowed("anything_else")


def test_no_allow_list_allows_everything_not_denied() -> None:
    assert Policy(collections_deny=()).collection_allowed("system.x")


def test_effective_rights_follow_the_mode() -> None:
    assert Policy(mode=Mode.NO_DELETE).rights_of("orders") == {
        R,
        A,
        EXP,
        HIST,
        INS,
        UPD,
    }


def test_server_mode_caps_person_effective_rights() -> None:
    role = AccessRole(
        name="editor",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.EDIT, Right.DELETE},
    )
    policy = Policy(mode=Mode.NO_DELETE, person=effective([role]))
    assert UPD in policy.rights_of("orders")
    assert DEL not in policy.rights_of("orders")


def test_policy_settings_reject_invalid_bounds() -> None:
    with pytest.raises(PolicySettingsError):
        Policy(default_limit=0)
    with pytest.raises(PolicySettingsError):
        Policy(default_limit=50, max_limit=10)


def test_require_raises_policy_error_with_hint() -> None:
    policy = Policy(mode=Mode.READ_ONLY)
    with pytest.raises(PolicyError) as caught:
        policy.require("orders", UPD)
    assert caught.value.beanie_hint


def test_per_collection_mode_caps_matching_collections_only() -> None:
    policy = Policy(
        mode=Mode.FULL,
        per_collection_mode=((Prefix("audit_"), Mode.READ_ONLY),),
    )
    assert policy.rights_of("audit_log") == {R, A, EXP, HIST}
    assert UPD not in policy.rights_of("audit_log")
    assert UPD in policy.rights_of("orders")
    assert DEL in policy.rights_of("orders")


@pytest.mark.parametrize(
    "settings",
    [
        {"max_skip": -1},
        {"max_response_bytes": 0},
        {"max_string_len": 0},
        {"max_string_len": -1},
    ],
)
def test_every_numeric_setting_is_checked_when_the_policy_is_made(
    settings: dict[str, Any],
) -> None:
    with pytest.raises(PolicySettingsError) as caught:
        Policy(**settings)
    assert caught.value.beanie_hint


def test_a_skip_of_zero_is_a_valid_maximum() -> None:
    assert Policy(max_skip=0).max_skip == 0


@pytest.mark.parametrize("limit", [True, False, 2.5])
def test_a_limit_that_is_not_a_whole_number_is_refused(limit: Any) -> None:
    with pytest.raises(PolicyError) as caught:
        Policy().clamp_limit(limit)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "rights",
    [
        frozenset(),
        frozenset({Right.ASSISTANT}),
        frozenset({Authority.ADMINISTER}),
        frozenset({Right.EDIT}),
    ],
)
def test_collection_allowed_is_false_without_an_effective_data_right(
    rights: frozenset[Any],
) -> None:
    role = AccessRole(
        name="support",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=rights,
    )
    policy = Policy(mode=Mode.READ_ONLY, person=effective([role]))
    assert policy.collection_allowed("payments") is False


def test_collection_allowed_is_true_only_on_collections_with_a_data_right() -> (
    None
):
    orders_role = AccessRole(
        name="orders_edit",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights=frozenset({Right.EDIT}),
    )
    support_role = AccessRole(
        name="support",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.ASSISTANT}),
    )
    policy = Policy(
        mode=Mode.NO_DELETE,
        person=effective([orders_role, support_role]),
    )
    assert policy.collection_allowed("orders") is True
    assert policy.collection_allowed("payments") is False


def test_collection_allowed_is_false_when_per_collection_mode_strips_data_right() -> (
    None
):
    editor = AccessRole(
        name="edit_only",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=frozenset({Right.EDIT}),
    )
    policy = Policy(
        mode=Mode.NO_DELETE,
        per_collection_mode=((Prefix("audit_"), Mode.READ_ONLY),),
        person=effective([editor]),
    )
    assert policy.collection_allowed("orders") is True
    assert policy.collection_allowed("audit_log") is False


@pytest.mark.parametrize(
    "limit",
    [
        TokenLimit(
            mode=Mode.READ_ONLY,
            rights=frozenset({Right.ASSISTANT}),
        ),
        TokenLimit(
            mode=Mode.READ_ONLY,
            rights=frozenset({Right.EDIT}),
        ),
    ],
)
def test_collection_allowed_is_false_when_token_limit_leaves_no_data_right(
    limit: TokenLimit,
) -> None:
    role = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.EDIT, Right.ASSISTANT}),
    )
    policy = Policy(
        mode=Mode.NO_DELETE,
        person=effective([role], limit=limit),
    )
    assert policy.collection_allowed("orders") is False

    admin_policy = Policy(
        mode=Mode.NO_DELETE,
        person=effective([ADMINISTRATOR], limit=limit),
    )
    assert admin_policy.collection_allowed("orders") is False


def test_collection_allowed_respects_token_limit_collections_and_non_sensitive() -> (
    None
):
    reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
    )
    limited = Policy(
        mode=Mode.READ_ONLY,
        person=effective(
            [reader],
            limit=TokenLimit(
                mode=Mode.READ_ONLY,
                collections=(Name("orders"),),
                rights=frozenset({Right.READ}),
            ),
        ),
    )
    assert limited.collection_allowed("orders") is True
    assert limited.collection_allowed("payments") is False

    ns_role = AccessRole(
        name="ns_reader",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        rights=frozenset({Right.READ}),
    )
    ns_policy = Policy(
        mode=Mode.READ_ONLY,
        person=effective([ns_role], non_sensitive=frozenset({"orders"})),
    )
    assert ns_policy.collection_allowed("orders") is True
    assert ns_policy.collection_allowed("payments") is False
