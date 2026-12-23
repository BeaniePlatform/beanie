"""BEANI-2345 stage 1: `Accounts` stores and reads `AccessRole` objects
directly (no string bridge), a person is given Role OBJECTS, the only built-in
role is `ADMINISTRATOR`, several roles merge, and a token is a `TokenLimit`.
Real database, no mocks.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR, Role, TokenLimit
from beanie.exceptions import (
    AccessError,
    AuthSetupError,
    RoleNotFoundError,
    UserNotFoundError,
)
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import (
    Accounts,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

PASSWORD = "a-long-password-for-ann-2345"
NS = frozenset({"Invoice", "Order", "OrderLine", "Product", "Salary"})

ANALYSTS = AccessRole(
    name="analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    exclude=(Name("Salary"), Prefix("audit")),
    rights={Right.READ, Right.QUERY, Right.EXPORT, Right.NOTEBOOK},
    notebook_login="analysts",
)
SUPPORT = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"), Prefix("Order")),
    rights={Right.READ, Right.CREATE, Right.EDIT},
)


async def stored_role(accounts: Accounts, name: str) -> Any:
    return await accounts._models.role.find_one({"name": name})


async def store_role_document(accounts: Accounts, **fields: Any) -> None:
    await accounts._models.role(**fields).insert()


async def drop_stored_role(accounts: Accounts, name: str) -> None:
    doc = await stored_role(accounts, name)
    await doc.delete()


@pytest.fixture
async def accounts():
    async with scratch_database() as db:
        found = Accounts(db)
        await found._start(indexes=True)
        await found.create_role(SUPPORT)
        await found.create_role(ANALYSTS)
        yield found


# ------------------------------------------------------------- the role object


def test_a_role_that_selects_no_collection_is_refused_with_the_way_to_write_it():
    with pytest.raises(AccessError) as caught:
        AccessRole(name="empty", rights={Right.READ})
    assert "at least one" in caught.value.message
    assert "select=[" in caught.value.beanie_hint


@pytest.mark.parametrize("mode", [Collections.ALL, Collections.NON_SENSITIVE])
def test_a_list_of_collections_goes_only_with_selected(mode):
    with pytest.raises(AccessError) as caught:
        AccessRole(name="x", collections=mode, select=(Name("Customer"),))
    assert mode.value in caught.value.message
    assert "Collections.SELECTED" in caught.value.beanie_hint


def test_the_matchers_of_a_role_are_objects_not_texts():
    with pytest.raises(ValidationError):
        AccessRole(name="x", select=("Customer",))
    with pytest.raises(ValidationError):
        AccessRole(name="x", select=("Order*",))
    with pytest.raises(ValidationError):
        AccessRole(name="x", collections=Collections.ALL, exclude=("audit*",))
    with pytest.raises(ValidationError):
        AccessRole(name="x", collections="everything", select=())


def test_there_is_no_field_to_hide_fields_of_a_collection():
    # row 1032: sensitive fields are the only mechanism
    with pytest.raises(ValidationError, match="Extra inputs"):
        AccessRole(name="x", collections=Collections.ALL, hide=["salary"])


def test_an_access_role_is_a_role():
    assert ANALYSTS.rights == {
        Right.READ,
        Right.QUERY,
        Right.EXPORT,
        Right.NOTEBOOK,
    }
    assert ANALYSTS.mode is Mode.READ_ONLY
    assert ANALYSTS.select == ()
    assert SUPPORT.collections is Collections.SELECTED
    assert SUPPORT.exclude == ()
    assert SUPPORT.description == ""


# ------------------------------------------------------------------- storage


async def test_a_role_is_stored_and_read_back_equal(accounts):
    assert await accounts.get_role("support") == SUPPORT
    assert await accounts.get_role("analysts") == ANALYSTS
    assert await accounts.roles() == [ADMINISTRATOR, ANALYSTS, SUPPORT]


async def test_a_role_is_stored_with_the_wire_names_at_the_edge(accounts):
    doc = await stored_role(accounts, "support")
    assert sorted(doc.rights) == ["insert", "read", "update"]
    assert doc.mode == "no-delete"
    assert doc.collections == "selected"
    assert doc.select == [{"name": "Customer"}, {"prefix": "Order"}]
    assert doc.exclude == []
    doc = await stored_role(accounts, "analysts")
    assert sorted(doc.rights) == [
        "$tools:notebook-direct",
        "aggregate",
        "export",
        "read",
    ]
    assert doc.collections == "non_sensitive"
    assert doc.exclude == [{"name": "Salary"}, {"prefix": "audit"}]


async def test_the_description_and_the_flags_of_a_role_come_back(accounts):
    role = AccessRole(
        name="notebooks",
        description="may open the direct notebook",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        for_tokens=True,
        notebook_login="nb_reader",
    )
    await accounts.create_role(role)
    assert await accounts.get_role("notebooks") == role


async def test_the_only_built_in_role_is_the_administrator(accounts):
    assert await accounts.get_role(ADMINISTRATOR.name) == ADMINISTRATOR
    for gone in ("viewer", "editor"):
        with pytest.raises(RoleNotFoundError):
            await accounts.get_role(gone)
    assert [r.name for r in await accounts.roles()] == [
        "admin",
        "analysts",
        "support",
    ]


async def test_the_built_in_role_cannot_be_taken_by_another_role(accounts):
    taker = AccessRole(
        name=ADMINISTRATOR.name,
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    with pytest.raises(AccessError, match="built-in"):
        await accounts.create_role(taker)
    assert await accounts.get_role("admin") == ADMINISTRATOR


async def test_a_custom_role_with_the_full_set_is_refused(accounts):
    boss = AccessRole(
        name="boss",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=set(Right),
        notebook_login="analysts",
    )
    with pytest.raises(AccessError) as caught:
        await accounts.create_role(boss)
    assert "full set" in caught.value.message.lower()
    assert "admin" in caught.value.beanie_hint
    with pytest.raises(RoleNotFoundError):
        await accounts.get_role("boss")


async def test_a_stored_name_that_no_enum_has_refuses_that_role_only(accounts):
    await store_role_document(
        accounts,
        name="typo",
        rights=["invoice.aprove"],
        mode="read-only",
        collections="all",
    )
    with pytest.raises(AuthSetupError) as caught:
        await accounts.get_role("typo")
    assert "'invoice.aprove'" in caught.value.message
    assert "'typo'" in caught.value.message
    assert "right_types" in caught.value.beanie_hint
    assert await accounts.get_role("support") == SUPPORT
    assert [r.name for r in await accounts.roles()] == [
        "admin",
        "analysts",
        "support",
    ]


# ---------------------------------------------------------------- the people


async def test_a_person_is_given_role_names(accounts):
    made = await accounts.create_user(
        "ann", [SUPPORT.name, ANALYSTS.name], password=PASSWORD
    )
    assert made.roles == ("support", "analysts")
    assert (await accounts.get_user("ann")).roles == ("support", "analysts")


def create_ann(accounts, roles):
    return accounts.create_user("ann", roles)


def set_bobs(accounts, roles):
    return accounts.set_roles("bob", roles)


@pytest.mark.parametrize("giving", [create_ann, set_bobs])
@pytest.mark.parametrize("bad", [[SUPPORT], [SUPPORT, ANALYSTS], "support"])
async def test_role_objects_and_bare_text_are_refused_with_the_way_to_write_it(
    accounts, giving, bad
):
    await accounts.create_user("bob", [SUPPORT.name])
    with pytest.raises(AccessError) as caught:
        await giving(accounts, bad)
    assert "role names" in caught.value.message
    assert "roles=['support']" in caught.value.beanie_hint
    assert (await accounts.get_user("bob")).roles == ("support",)
    assert "ann" not in {u.name for u in await accounts.users()}


async def test_a_person_needs_at_least_one_role(accounts):
    with pytest.raises(AccessError, match="at least one role"):
        await accounts.create_user("ann", [])


async def test_a_role_that_is_not_stored_is_refused(accounts):
    with pytest.raises(RoleNotFoundError):
        await accounts.create_user("ann", [SUPPORT.name, "ghost"])
    assert await accounts.users() == []


async def test_the_administrator_is_the_built_in_object(accounts):
    await accounts.create_user(
        "root", [ADMINISTRATOR.name], password="a long password 1"
    )
    await accounts.create_user("ann", [SUPPORT.name, ANALYSTS.name])
    assert await accounts.admin_count() == 1
    assert await accounts.administrators() == {ADMINISTRATOR.name}


async def test_the_last_administrator_cannot_lose_the_role(accounts):
    await accounts.create_user(
        "root", [ADMINISTRATOR.name], password="a long password 1"
    )
    with pytest.raises(AccessError) as caught:
        await accounts.set_roles_keeping_an_administrator(
            "root", [SUPPORT.name]
        )
    assert "last administrator" in caught.value.message
    with pytest.raises(AccessError) as caught:
        await accounts.delete_user_keeping_an_administrator("root")
    assert "last administrator" in caught.value.message
    assert (await accounts.get_user("root")).roles == (ADMINISTRATOR.name,)


async def test_an_administrator_may_go_when_another_one_stays(accounts):
    await accounts.create_user(
        "root", [ADMINISTRATOR.name], password="a long password 1"
    )
    await accounts.create_user(
        "boss",
        [ADMINISTRATOR.name, SUPPORT.name],
        password="a long password 2",
    )
    await accounts.delete_user_keeping_an_administrator("root")
    assert [u.name for u in await accounts.users()] == ["boss"]


# ---------------------------------------------------- several roles, one person


async def test_a_session_of_a_person_with_two_roles_holds_the_merge(accounts):
    await accounts.create_user(
        "ann", [ANALYSTS.name, SUPPORT.name], password=PASSWORD
    )
    secret = await accounts.sign_in("ann", PASSWORD)
    session = await accounts.find_session(secret, non_sensitive=NS)
    assert session is not None
    assert session.user.name == "ann"
    assert session.roles == (ANALYSTS, SUPPORT)
    eff = session.effective
    assert eff.mode_on("Customer") is Mode.NO_DELETE
    assert eff.mode_on("Invoice") is Mode.READ_ONLY
    assert eff.mode_on("Order") is Mode.NO_DELETE
    assert eff.mode_on("Salary") is None
    assert eff.holds(Right.NOTEBOOK)
    assert not eff.holds(Right.EDIT, "Invoice")


async def test_a_person_whose_role_is_gone_gets_no_session(accounts):
    await accounts.create_user(
        "ann", [ANALYSTS.name, SUPPORT.name], password=PASSWORD
    )
    secret = await accounts.sign_in("ann", PASSWORD)
    await drop_stored_role(accounts, "support")
    assert await accounts.find_session(secret, non_sensitive=NS) is None


# -------------------------------------------------------------------- tokens


async def test_a_token_is_made_with_a_typed_limit(accounts):
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    wanted = TokenLimit(
        mode=Mode.READ_ONLY, rights={Right.READ}, collections=[Prefix("Order")]
    )
    secret, token = await accounts.create_token(
        "ann",
        "ci",
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=[Prefix("Order")],
    )
    assert token.limit == wanted
    assert (await accounts.tokens("ann"))[0].limit == wanted
    assert secret.startswith("bmcp_")


async def test_a_token_only_narrows_what_the_person_holds(accounts):
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    secret, _ = await accounts.create_token(
        "ann",
        "ci",
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.EDIT},
        collections=[Prefix("Order")],
    )
    holder = await accounts.find_token(secret, non_sensitive=NS)
    assert holder.name == "ann"
    assert holder.token == "ci"
    assert holder.holds(Right.READ, "OrderLine")
    assert holder.holds(Right.EDIT, "OrderLine")
    assert not holder.holds(Right.READ, "Customer")  # not in its list
    # the person loses Change later: the token loses it too
    narrower = AccessRole(
        name="narrower",
        select=(Name("Customer"), Prefix("Order")),
        rights={Right.READ},
    )
    await accounts.create_role(narrower)
    await accounts.set_roles("ann", [narrower.name])
    holder = await accounts.find_token(secret, non_sensitive=NS)
    assert holder.holds(Right.READ, "OrderLine")
    assert not holder.holds(Right.EDIT, "OrderLine")


@pytest.mark.parametrize(
    "collections",
    [[Name("Invoice")], [Prefix("Order"), Name("Invoice")], [Prefix("Cust")]],
)
async def test_a_token_for_collections_the_person_lacks_is_refused(
    accounts, collections
):
    # one rule with auth.create_token: a person gives only what they hold.
    # Prefix("Cust") would reach more than Name("Customer")
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    with pytest.raises(AccessError) as caught:
        await accounts.create_token(
            "ann", "ci", rights={Right.READ}, collections=collections
        )
    assert "collection" in caught.value.message
    assert "hold" in caught.value.beanie_hint
    assert await accounts.tokens("ann") == []


async def test_a_token_for_a_collection_the_exclusion_of_a_role_removed_is_refused(
    accounts,
):
    await accounts.create_user("ann", [ANALYSTS.name], password=PASSWORD)
    with pytest.raises(AccessError, match="collection"):
        await accounts.create_token(
            "ann", "ci", rights={Right.READ}, collections=[Name("Salary")]
        )


async def test_a_token_without_a_limit_is_the_person(accounts):
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    secret, _ = await accounts.create_token("ann", "all")
    holder = await accounts.find_token(secret, non_sensitive=NS)
    assert holder.holds(Right.EDIT, "Customer")
    assert not holder.holds(Right.DELETE, "Customer")
    assert not holder.holds(Right.READ, "Invoice")


async def test_a_token_of_the_administrator_holds_data_rights_only(accounts):
    await accounts.create_user(
        "root", [ADMINISTRATOR.name], password="a long password 1"
    )
    secret, _ = await accounts.create_token(
        "root", "all", mode=Mode.FULL, rights={Right.READ, Right.DELETE}
    )
    holder = await accounts.find_token(secret, non_sensitive=NS)
    assert holder.holds(Right.DELETE, "Anything")
    assert not holder.holds(Right.EDIT, "Anything")
    assert not holder.holds(Right.MANAGE_USERS)
    assert not holder.holds(Right.NOTEBOOK)


@pytest.mark.parametrize(
    "rights, word",
    [
        ({Right.READ, Right.DELETE}, "Delete"),  # support lists no Delete
        ({Right.READ, Right.NOTEBOOK}, "notebook"),
        ({Right.READ, Right.MANAGE_USERS}, "Manage users"),
    ],
)
async def test_a_token_that_asks_for_too_much_is_refused(
    accounts, rights, word
):
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    with pytest.raises(AccessError, match=word) as caught:
        await accounts.create_token("ann", "big", rights=rights)
    assert "role" in caught.value.beanie_hint.lower()
    assert await accounts.tokens("ann") == []


async def test_a_token_with_no_right_is_made_and_holds_nothing(accounts):
    # the same as `TokenLimit(rights=set())`: the wire form `read-only` alone
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    secret, token = await accounts.create_token("ann", "idle", rights=set())
    assert token.limit.rights == frozenset()
    holder = await accounts.find_token(secret, non_sensitive=NS)
    assert not holder.holds(Right.READ, "Customer")


async def test_a_token_above_the_ceiling_of_the_person_is_refused(accounts):
    # support has no Delete: its ceiling is no-delete, the token asks for full
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    with pytest.raises(AccessError) as caught:
        await accounts.create_token(
            "ann", "big", mode=Mode.FULL, rights={Right.READ}
        )
    assert "mode" in caught.value.message
    assert "no-delete" in caught.value.beanie_hint
    assert await accounts.tokens("ann") == []


async def test_a_token_on_a_non_sensitive_role_is_made_for_a_name_it_reaches(
    accounts,
):
    # the index of the non sensitive collections is given to the call, as to
    # find_session and find_token (one source, the caller of Accounts)
    await accounts.create_user("ann", [ANALYSTS.name], password=PASSWORD)
    secret, token = await accounts.create_token(
        "ann",
        "inv",
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=[Name("Invoice")],
        non_sensitive=NS,
    )
    assert token.limit.collections == (Name("Invoice"),)
    holder = await accounts.find_token(secret, non_sensitive=NS)
    assert holder.holds(Right.READ, "Invoice")
    assert not holder.holds(Right.READ, "Product")
    with pytest.raises(AccessError, match="collection"):
        await accounts.create_token(
            "ann",
            "cust",
            rights={Right.READ},
            collections=[Name("Customer")],
            non_sensitive=NS,
        )


def test_admin_role_fields_of_refuses_plain_role(accounts):
    plain = Role(name="plain", rights={Right.READ})
    with pytest.raises(AccessError, match="not an AccessRole") as caught:
        accounts._models.role.fields_of(plain)
    assert "AccessRole" in caught.value.beanie_hint


async def test_set_role_for_tokens_and_roles_of(accounts):
    await accounts.set_role_for_tokens("support", True)
    assert (await accounts.get_role("support")).for_tokens is True
    await accounts.set_role_for_tokens("support", False)
    assert (await accounts.get_role("support")).for_tokens is False
    with pytest.raises(RoleNotFoundError, match="ghost") as missing:
        await accounts.set_role_for_tokens("ghost", True)
    assert missing.value.beanie_hint == "Create it first."

    ann = await accounts.create_user(
        "ann", [SUPPORT.name, ANALYSTS.name], password=PASSWORD
    )
    assert await accounts.roles_of(ann.id) == (SUPPORT, ANALYSTS)
    with pytest.raises(UserNotFoundError):
        await accounts.roles_of("ann")


async def test_notebook_login_requires_notebook_right(accounts):
    with pytest.raises(AccessError, match="direct notebook") as on_build:
        AccessRole(
            name="bad_nb",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
            notebook_login="nb_reader",
        )
    assert (
        on_build.value.beanie_hint
        == "Give the right (rights={Right.NOTEBOOK}), or leave the login out."
    )

    with pytest.raises(AccessError, match="direct notebook") as on_set:
        await accounts.set_role_notebook_login("support", "nb_reader")
    assert (
        on_set.value.beanie_hint
        == "Give the right (rights={Right.NOTEBOOK}), or leave the login out."
    )


async def test_sole_administrator_may_add_roles_while_keeping_administrator(
    accounts,
):
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.set_roles_keeping_an_administrator(
        "root", [ADMINISTRATOR.name, SUPPORT.name]
    )
    assert (await accounts.get_user("root")).roles == (
        ADMINISTRATOR.name,
        "support",
    )


async def test_create_token_with_rights_none_uses_mode_or_collections(
    accounts,
):
    await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
    secret_mode, tok_mode = await accounts.create_token(
        "ann", "ro_only", mode=Mode.READ_ONLY
    )
    assert tok_mode.limit == TokenLimit(
        mode=Mode.READ_ONLY, rights={Right.READ}
    )
    holder_mode = await accounts.find_token(secret_mode)
    assert holder_mode.holds(Right.READ, "Customer")
    assert not holder_mode.holds(Right.EDIT, "Customer")

    secret_col, tok_col = await accounts.create_token(
        "ann", "col_only", collections=[Name("Customer")]
    )
    assert tok_col.limit == TokenLimit(
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.CREATE, Right.EDIT},
        collections=(Name("Customer"),),
    )
    holder_col = await accounts.find_token(secret_col)
    assert holder_col.holds(Right.EDIT, "Customer")
    assert not holder_col.holds(Right.READ, "OrderLine")
