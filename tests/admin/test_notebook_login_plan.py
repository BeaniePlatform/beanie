"""Unit tests for building MongoDB notebook login plans from AccessRole objects."""

from __future__ import annotations

import json

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import ContainerError
from beanie.notebook._container.login_plan import (
    COLLECTION_ACTIONS,
    PLACEHOLDER,
    allowed_collections,
    login_plan,
    render_json,
    render_mongosh,
)
from beanie.platform.access._role import AccessRole, Collections

pytestmark = pytest.mark.unit


def _notebook_role(
    name: str,
    *,
    collections: Collections = Collections.ALL,
    select: tuple[Name | Prefix, ...] = (),
    exclude: tuple[Name | Prefix, ...] = (),
    notebook_login: str = "analysts",
) -> AccessRole:
    return AccessRole(
        name=name,
        mode=Mode.READ_ONLY,
        collections=collections,
        select=select,
        exclude=exclude,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login=notebook_login,
    )


def test_allowed_collections_all_excludes_protected_and_system() -> None:
    role = _notebook_role("analysts", collections=Collections.ALL)
    db_collections = [
        "orders",
        "products",
        "_beanie_admin_users",
        "_beanie_admin_identifiers",
        "_beanie_admin_tokens",
        "_beanie_admin_roles",
        "_beanie_admin_roles_guard",
        "_beanie_admin_notebooks",
        "system.views",
        "system.profile",
    ]
    assert allowed_collections([role], db_collections) == [
        "orders",
        "products",
    ]
    custom_db = ["orders", "ops_users", "ops_roles", "ops_notebooks"]
    assert allowed_collections(
        [role], custom_db, service_collection="ops"
    ) == ["orders"]


def test_allowed_collections_all_applies_exclude() -> None:
    role = _notebook_role(
        "analysts_filtered",
        collections=Collections.ALL,
        exclude=(Name("secret"), Prefix("tmp_")),
    )
    db_collections = [
        "orders",
        "products",
        "secret",
        "tmp_staging",
        "_beanie_admin_roles",
        "system.views",
    ]
    assert allowed_collections([role], db_collections) == [
        "orders",
        "products",
    ]


def test_allowed_collections_non_sensitive_respects_index_and_exclude() -> (
    None
):
    role = _notebook_role(
        "safe",
        collections=Collections.NON_SENSITIVE,
        exclude=(Name("audit"),),
    )
    db_collections = [
        "orders",
        "customers",
        "audit",
        "_beanie_admin_roles",
    ]
    got = allowed_collections(
        [role],
        db_collections,
        non_sensitive=frozenset({"orders", "audit", "_beanie_admin_roles"}),
    )
    assert got == ["orders"]


def test_allowed_collections_selected_supports_name_prefix_and_exclude() -> (
    None
):
    role = _notebook_role(
        "sales",
        collections=Collections.SELECTED,
        select=(Name("orders"), Prefix("sales_")),
        exclude=(Name("sales_secret"),),
    )
    db_collections = [
        "orders",
        "sales_daily",
        "sales_secret",
        "customers",
    ]
    assert allowed_collections([role], db_collections) == [
        "orders",
        "sales_daily",
    ]


def test_allowed_collections_multi_role_merges_union_minus_exclusions() -> (
    None
):
    first = _notebook_role(
        "orders_nb",
        collections=Collections.SELECTED,
        select=(Name("orders"), Name("shared")),
        exclude=(Name("secret"),),
        notebook_login="team",
    )
    second = _notebook_role(
        "products_nb",
        collections=Collections.SELECTED,
        select=(Name("products"), Name("secret")),
        exclude=(Name("shared"),),
        notebook_login="team",
    )
    db_collections = ["orders", "products", "shared", "secret", "other"]
    assert allowed_collections([first, second], db_collections) == [
        "orders",
        "products",
    ]


def test_login_plan_builds_steps_from_role_and_supports_replace() -> None:
    role = _notebook_role(
        "analysts",
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        notebook_login="analysts",
    )
    steps = login_plan("shop", [role], ["orders", "customers"])
    assert len(steps) == 2
    assert steps[0].database == "shop"
    assert steps[0].optional is False
    assert steps[0].command["createRole"] == "beanie_notebook_analysts"
    assert steps[0].command["privileges"] == [
        {
            "resource": {"db": "shop", "collection": "orders"},
            "actions": list(COLLECTION_ACTIONS),
        },
        {
            "resource": {"db": "shop", "collection": ""},
            "actions": ["listCollections"],
        },
    ]
    assert steps[1].command == {
        "createUser": "beanie_notebook_analysts",
        "pwd": PLACEHOLDER,
        "roles": [{"role": "beanie_notebook_analysts", "db": "shop"}],
    }

    replaced = login_plan(
        "shop", [role], ["orders", "customers"], replace=True
    )
    assert len(replaced) == 4
    assert replaced[0].command == {"dropUser": "beanie_notebook_analysts"}
    assert replaced[0].optional is True
    assert replaced[1].command == {"dropRole": "beanie_notebook_analysts"}
    assert replaced[1].optional is True


def test_login_plan_merges_multiple_roles_with_same_notebook_login() -> None:
    first = _notebook_role(
        "orders_nb",
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        notebook_login="team",
    )
    second = _notebook_role(
        "products_nb",
        collections=Collections.SELECTED,
        select=(Name("products"),),
        notebook_login="team",
    )
    steps = login_plan(
        "shop", [first, second], ["orders", "products", "customers"]
    )
    assert len(steps) == 2
    assert steps[0].command["createRole"] == "beanie_notebook_team"
    collections = [
        p["resource"]["collection"]
        for p in steps[0].command["privileges"]
        if p["resource"]["collection"]
    ]
    assert collections == ["orders", "products"]


def test_login_plan_refuses_differing_notebook_logins_with_hint() -> None:
    first = _notebook_role("a", notebook_login="analysts")
    second = _notebook_role("b", notebook_login="finance")
    with pytest.raises(ContainerError) as exc_info:
        login_plan("shop", [first, second], ["orders"])
    assert "analysts" in str(exc_info.value)
    assert "finance" in str(exc_info.value)
    assert exc_info.value.beanie_hint


def test_login_plan_refuses_role_without_notebook_right_with_hint() -> None:
    plain = AccessRole(
        name="plain_reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    with pytest.raises(ContainerError) as exc_info:
        login_plan("shop", [plain], ["orders"])
    assert "plain_reader" in str(exc_info.value)
    assert "notebook" in str(exc_info.value).lower()
    assert exc_info.value.beanie_hint

    with pytest.raises(ContainerError) as admin_exc:
        login_plan("shop", [ADMINISTRATOR], ["orders"])
    assert "admin" in str(admin_exc.value).lower()
    assert "notebook" in str(admin_exc.value).lower()
    assert admin_exc.value.beanie_hint


def test_login_plan_refuses_empty_roles_system_db_or_empty_result() -> None:
    role = _notebook_role(
        "analysts",
        collections=Collections.SELECTED,
        select=(Name("orders"),),
    )
    with pytest.raises(ContainerError) as no_roles:
        login_plan("shop", [], ["orders"])
    assert "role" in str(no_roles.value).lower()
    assert no_roles.value.beanie_hint

    with pytest.raises(ContainerError) as sys_db:
        login_plan("admin", [role], ["orders"])
    assert "admin" in str(sys_db.value).lower()
    assert sys_db.value.beanie_hint

    with pytest.raises(ContainerError) as no_colls:
        login_plan("shop", [role], ["customers"])
    assert "collection" in str(no_colls.value).lower()
    assert no_colls.value.beanie_hint
    assert "--models" not in no_colls.value.beanie_hint


def test_render_json_and_mongosh_preserve_password_safety() -> None:
    role = _notebook_role(
        "analysts",
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        notebook_login="analysts",
    )
    steps = login_plan("shop", [role], ["orders"], replace=True)
    rendered_json = json.loads(render_json(steps))
    assert len(rendered_json) == 4
    assert rendered_json[0]["optional"] is True
    assert rendered_json[3]["command"]["pwd"] == PLACEHOLDER

    rendered_sh = render_mongosh(steps)
    assert "passwordPrompt()" in rendered_sh
    assert PLACEHOLDER not in rendered_sh
    assert "NOT_FOUND" in rendered_sh
    assert "beanie_notebook_analysts" in rendered_sh


def test_allowed_collections_requires_read_right_not_only_reach() -> None:
    notebook_only = AccessRole(
        name="nb_only",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.NOTEBOOK},
        notebook_login="analysts",
    )
    assert allowed_collections([notebook_only], ["orders", "products"]) == []
    with pytest.raises(ContainerError) as exc_info:
        login_plan("shop", [notebook_only], ["orders", "products"])
    assert "collection" in str(exc_info.value).lower()
    assert "collections" in exc_info.value.beanie_hint.lower()


def test_allowed_collections_multi_role_includes_only_collections_with_read() -> (
    None
):
    reader = AccessRole(
        name="orders_reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    creator_no_read = AccessRole(
        name="nb_creator",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.CREATE, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    assert allowed_collections(
        [reader, creator_no_read], ["orders", "products"]
    ) == ["orders"]


def test_allowed_collections_excludes_entire_service_prefix_and_internal_collections() -> (
    None
):
    role = _notebook_role("analysts", collections=Collections.ALL)
    db_collections = [
        "orders",
        "_beanie_admin",
        "_beanie_admin_approvals",
        "_beanie_admin_custom",
        "_beanie_login_throttle",
        "_beanie_embedding_worker",
    ]
    assert allowed_collections([role], db_collections) == ["orders"]

    custom_db = ["orders", "ops", "ops_approvals", "ops_audit"]
    assert allowed_collections(
        [role], custom_db, service_collection="ops"
    ) == ["orders"]


def test_allowed_collections_applies_configured_exclude_matchers() -> None:
    role = _notebook_role("analysts", collections=Collections.ALL)
    db_collections = ["orders", "secret_docs", "private_one", "private_two"]
    assert allowed_collections(
        [role],
        db_collections,
        exclude=(Name("secret_docs"), Prefix("private_")),
    ) == ["orders"]


def test_shared_service_deny_rule_matches_admin_and_mcp_policies() -> None:
    from beanie.platform.admin._app import AdminConfig, AdminState
    from beanie.platform.mcp._runtime import McpConfig

    admin_policy = AdminState(
        AdminConfig(service_collection="ops", exclude_names=("hidden",))
    )._policy(None)
    mcp_policy = McpConfig(
        service_collection="ops", exclude_names=("hidden",)
    ).to_policy()
    for policy in (admin_policy, mcp_policy):
        assert policy.collection_allowed("orders")
        for denied in (
            "system.views",
            "ops",
            "ops_approvals",
            "_beanie_login_throttle",
            "_beanie_embedding_worker",
            "hidden",
        ):
            assert not policy.collection_allowed(denied)
