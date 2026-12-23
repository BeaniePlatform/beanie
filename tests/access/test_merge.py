"""BEANI-2345 stage 1: the ONE merge of the roles of a person, `effective()`
(rule 1015 as corrected, rows 1015, 1034 A, the Roles-merge-rule page).

Per role the set of collections it allows (`all`, `non_sensitive`, `selected`
with the sensitive collections that are named); the set of the person is the
UNION; every exclusion of ANY role is subtracted; the `mode` of a role is its
ceiling on the collections THAT role allows, and where two roles allow one
collection the higher ceiling counts; the rights of a role count on the
collections that role allows, under its ceiling; a token only narrows; the
administrator comes only from the built-in role object.

No database: roles are objects, the index of the non sensitive collections is
a set of names.
"""

from enum import StrEnum

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR, Role, TokenLimit
from beanie.auth._social import read_group_roles
from beanie.auth.oauth import OIDC
from beanie.platform.access import AccessRole, Collections, Effective
from beanie.platform.access._role import effective

pytestmark = pytest.mark.unit

# the collections whose models hold no sensitive field; `Customer` is sensitive
NS = frozenset(
    {"Invoice", "Order", "OrderLine", "Product", "Salary", "audit_log"}
)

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


class Invoicing(StrEnum):
    APPROVE = "invoice.approve"


ACCOUNTANT = Role(name="accountant", rights={Invoicing.APPROVE})


def merged(*roles, **more):
    return effective(roles, non_sensitive=NS, **more)


# ------------------------------------------------- the two roles of the demo


@pytest.mark.parametrize(
    "collection, mode",
    [
        ("Customer", Mode.NO_DELETE),  # support allows it, analysts do not
        ("Salary", None),  # excluded by analysts, wins over everything
        ("audit_log", None),  # excluded by a prefix
        ("Invoice", Mode.READ_ONLY),  # analysts only
        ("Product", Mode.READ_ONLY),
        ("Order", Mode.NO_DELETE),  # both allow: the higher ceiling
        ("OrderLine", Mode.NO_DELETE),
        ("Brand_new", None),  # neither role reaches it
    ],
)
def test_the_ceiling_is_the_highest_of_the_roles_that_allow_the_collection(
    collection, mode
):
    eff = merged(ANALYSTS, SUPPORT)
    assert eff.mode_on(collection) is mode
    assert eff.sees(collection) is (mode is not None)


@pytest.mark.parametrize(
    "right, collection, held",
    [
        (Right.READ, "Customer", True),
        (Right.EDIT, "Customer", True),
        (
            Right.DELETE,
            "Customer",
            False,
        ),  # support lists no Delete and its ceiling has none
        (Right.QUERY, "Customer", False),  # only analysts list it, and they
        (Right.EXPORT, "Customer", False),  # do not allow Customer
        (Right.EDIT, "Invoice", False),  # read-only there
        (Right.EXPORT, "Invoice", True),
        (Right.QUERY, "Order", True),  # analysts list it, Order is theirs too
        (Right.EDIT, "Order", True),
        (Right.DELETE, "Order", False),
        (Right.READ, "Salary", False),
        (Right.READ, "audit_log", False),
        (Right.READ, "Brand_new", False),
    ],
)
def test_a_right_counts_on_the_collections_of_the_role_that_lists_it(
    right, collection, held
):
    assert merged(ANALYSTS, SUPPORT).holds(right, collection) is held


def test_a_right_that_is_not_about_data_is_the_union_of_the_roles():
    eff = merged(ANALYSTS, SUPPORT)
    assert eff.holds(Right.NOTEBOOK)
    assert not eff.holds(Right.ASSISTANT)
    assert not merged(SUPPORT).holds(Right.NOTEBOOK)


def test_the_order_of_the_roles_changes_nothing():
    first, second = merged(ANALYSTS, SUPPORT), merged(SUPPORT, ANALYSTS)
    for name in ("Customer", "Salary", "Invoice", "Order", "audit_log"):
        assert first.mode_on(name) is second.mode_on(name)
        for right in Right:
            assert first.holds(right, name) is second.holds(right, name)


def test_no_role_holds_nothing():
    eff = merged()
    assert eff.mode_on("Invoice") is None
    assert not eff.holds(Right.READ, "Invoice")
    assert not eff.holds(Right.NOTEBOOK)


# ------------------------------------------------------ the sets, not a ladder


def test_non_sensitive_plus_a_named_sensitive_collection_includes_it():
    only_customer = AccessRole(
        name="crm",
        mode=Mode.READ_ONLY,
        select=(Name("Customer"),),
        rights={Right.READ},
    )
    eff = merged(ANALYSTS, only_customer)
    assert eff.mode_on("Customer") is Mode.READ_ONLY
    assert eff.mode_on("Invoice") is Mode.READ_ONLY
    # a sensitive collection that nobody names stays out of `non_sensitive`
    assert merged(ANALYSTS).mode_on("Customer") is None


def test_two_selected_roles_give_both_lists():
    orders = AccessRole(
        name="orders", select=(Name("Order"),), rights={Right.READ}
    )
    invoices = AccessRole(
        name="invoices", select=(Name("Invoice"),), rights={Right.READ}
    )
    eff = merged(orders, invoices)
    assert eff.sees("Order")
    assert eff.sees("Invoice")
    assert not eff.sees("OrderLine")


def test_the_exclusion_of_any_role_wins_over_all():
    everything = AccessRole(
        name="all",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.DELETE},
    )
    no_salary = AccessRole(
        name="no-salary",
        mode=Mode.READ_ONLY,
        select=(Name("Customer"),),
        exclude=(Name("Salary"),),
        rights={Right.READ},
    )
    eff = merged(everything, no_salary)
    assert eff.mode_on("Salary") is None
    assert not eff.holds(Right.READ, "Salary")
    assert eff.mode_on("Customer") is Mode.FULL
    assert eff.mode_on("Anything_else") is Mode.FULL
    assert eff.holds(Right.DELETE, "Anything_else")


def test_an_empty_index_makes_non_sensitive_reach_nothing():
    assert (
        effective([ANALYSTS], non_sensitive=frozenset()).mode_on("Invoice")
        is None
    )
    assert effective([ANALYSTS]).mode_on("Invoice") is None


def test_the_ceiling_of_one_role_never_lifts_the_rights_of_another():
    # A may delete everywhere but lists no Change; B lists Change on Customer
    # but is read-only. The two together must not give Change on Customer.
    wide = AccessRole(
        name="wide",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.DELETE},
    )
    narrow = AccessRole(
        name="narrow",
        mode=Mode.READ_ONLY,
        select=(Name("Customer"),),
        rights={Right.READ, Right.EDIT},
    )
    eff = merged(wide, narrow)
    assert eff.mode_on("Customer") is Mode.FULL
    assert not eff.holds(Right.EDIT, "Customer")
    assert eff.holds(Right.DELETE, "Customer")
    assert eff.holds(Right.READ, "Customer")


def test_a_role_of_the_host_adds_its_rights_and_no_collections():
    eff = merged(ACCOUNTANT, SUPPORT)
    assert eff.holds(Invoicing.APPROVE)
    assert eff.mode_on("Customer") is Mode.NO_DELETE
    assert merged(ACCOUNTANT).mode_on("Customer") is None
    assert not merged(SUPPORT).holds(Invoicing.APPROVE)


# --------------------------------------------------------------- a token narrows


def narrowed(*roles, **kwargs):
    return merged(*roles, limit=TokenLimit(**kwargs))


def test_a_token_names_the_mode_the_rights_and_the_collections():
    eff = narrowed(
        ANALYSTS,
        SUPPORT,
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=[Prefix("Order")],
    )
    assert eff.mode_on("Order") is Mode.READ_ONLY  # lower of NO_DELETE, token
    assert eff.mode_on("OrderLine") is Mode.READ_ONLY
    assert eff.mode_on("Customer") is None  # outside the list of the token
    assert eff.mode_on("Invoice") is None
    assert eff.holds(Right.READ, "OrderLine")
    assert not eff.holds(Right.EDIT, "OrderLine")  # mode and rights narrow
    assert not eff.holds(Right.QUERY, "OrderLine")  # the person has it; the
    # token does not name it
    assert not eff.holds(Right.NOTEBOOK)  # a token never carries it


def test_a_token_that_asks_for_more_than_the_person_gets_the_part_the_person_has():
    eff = narrowed(
        SUPPORT,
        mode=Mode.FULL,
        rights={Right.READ, Right.DELETE, Right.QUERY},
    )
    assert eff.mode_on("Customer") is Mode.NO_DELETE  # never above the person
    assert eff.mode_on("Invoice") is None  # a collection the person lacks
    assert eff.holds(Right.READ, "Customer")
    assert not eff.holds(Right.DELETE, "Customer")  # the person has no Delete
    assert not eff.holds(Right.QUERY, "Customer")  # the person has no Query


def test_a_token_without_a_list_of_collections_keeps_the_collections():
    eff = narrowed(ANALYSTS, SUPPORT, mode=Mode.FULL, rights={Right.READ})
    assert eff.mode_on("Customer") is Mode.NO_DELETE
    assert eff.mode_on("Salary") is None  # an exclusion is not undone


def test_a_token_cannot_undo_an_exclusion_of_the_person():
    sales = AccessRole(
        name="sales",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("Salary"),),
        rights={Right.READ},
    )
    by_name = effective(
        [sales],
        limit=TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ},
            collections=[Name("Salary")],
        ),
    )
    assert by_name.mode_on("Salary") is None
    by_prefix = effective(
        [sales],
        limit=TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ},
            collections=[Prefix("S")],
        ),
    )
    assert by_prefix.mode_on("Salary") is None
    assert not by_prefix.holds(Right.READ, "Salary")
    assert by_prefix.mode_on("Sales") is Mode.READ_ONLY


def test_a_token_narrows_the_rights_of_the_host_too():
    kept = narrowed(ACCOUNTANT, mode=Mode.FULL, rights={Invoicing.APPROVE})
    lost = narrowed(ACCOUNTANT, mode=Mode.FULL, rights={Right.READ})
    assert kept.holds(Invoicing.APPROVE)
    assert not lost.holds(Invoicing.APPROVE)


# ------------------------------------------------------------- the administrator


def test_the_built_in_role_object_gives_everything():
    eff = effective([ADMINISTRATOR])
    assert eff.mode_on("Anything") is Mode.FULL
    for right in Right:
        assert eff.holds(right, "Anything")
    assert eff.holds(Right.NOTEBOOK)
    assert eff.holds(Right.MANAGE_ROLES)
    assert eff.holds(Invoicing.APPROVE)  # whatever a host defines


def test_a_token_narrows_the_administrator_too():
    eff = effective(
        [ADMINISTRATOR],
        limit=TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ},
            collections=[Name("Invoice")],
        ),
    )
    assert eff.mode_on("Invoice") is Mode.READ_ONLY
    assert eff.mode_on("Customer") is None
    assert eff.holds(Right.READ, "Invoice")
    assert not eff.holds(Right.EDIT, "Invoice")
    assert not eff.holds(Right.MANAGE_USERS)


def test_the_administrator_is_not_cut_by_the_exclusion_of_another_role():
    eff = effective([ANALYSTS, ADMINISTRATOR], non_sensitive=NS)
    assert eff.mode_on("Salary") is Mode.FULL
    assert eff.mode_on("audit_log") is Mode.FULL
    assert eff.holds(Right.DELETE, "Salary")
    assert eff.holds(Right.MANAGE_USERS)


def test_a_right_above_the_own_ceiling_of_a_role_is_not_held():
    odd = AccessRole(
        name="odd",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.DELETE},
    )
    eff = effective([odd])
    assert eff.holds(Right.READ, "Anything")
    assert not eff.holds(Right.DELETE, "Anything")


def test_a_role_that_holds_the_same_rights_is_no_administrator():
    # the right is opaque, only the object of the auth is the administrator
    twin = Role(name="boss", rights=ADMINISTRATOR.rights)
    eff = effective([twin])
    assert eff.mode_on("Anything") is None
    assert not eff.holds(Right.MANAGE_USERS)
    assert not eff.holds(Right.READ, "Anything")


def test_a_role_with_every_right_and_every_collection_is_no_administrator():
    everything = AccessRole(
        name="everything",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=set(Right),
        notebook_login="analysts",
    )
    eff = effective([everything])
    assert eff.holds(Right.READ, "Anything")  # it holds what it lists
    assert eff.holds(Right.MANAGE_ROLES)
    assert not eff.holds(Invoicing.APPROVE)  # but not what it does not list
    for opaque in ADMINISTRATOR.rights:
        assert not eff.holds(opaque)


def test_a_role_named_like_the_administrator_is_no_administrator():
    imposter = AccessRole(
        name=ADMINISTRATOR.name,
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    eff = effective([imposter])
    assert not eff.holds(Right.MANAGE_USERS)
    assert not eff.holds(Right.DELETE, "Anything")


# ----------------------------------------------------- what a person may hand out


def test_the_administrator_may_hand_out_every_role():
    assert effective([ADMINISTRATOR]).holds_all(ANALYSTS)
    assert effective([ADMINISTRATOR]).holds_all(SUPPORT)


def smaller(**changes):
    base = {
        "name": "small",
        "mode": Mode.READ_ONLY,
        "select": (Name("Customer"),),
        "rights": {Right.READ},
    }
    return AccessRole(**{**base, **changes})


@pytest.mark.parametrize(
    "target",
    [
        smaller(),
        smaller(
            select=(Name("OrderLine"),),
            rights={Right.READ, Right.EDIT},
            mode=Mode.NO_DELETE,
        ),
        smaller(select=(Prefix("Order"), Name("Customer"))),
    ],
)
def test_a_person_may_hand_out_what_they_hold(target):
    assert merged(SUPPORT).holds_all(target)


@pytest.mark.parametrize(
    "target",
    [
        smaller(mode=Mode.FULL, rights={Right.READ}),  # a ceiling is an ask
        smaller(mode=Mode.NO_DELETE, rights={Right.READ, Right.DELETE}),
        smaller(rights={Right.READ, Right.QUERY}),  # support lists no Query
        smaller(select=(Name("Invoice"),)),
        smaller(select=(Prefix("Or"),)),  # wider than Prefix("Order")
        smaller(collections=Collections.ALL, select=()),
        smaller(collections=Collections.NON_SENSITIVE, select=()),
        smaller(
            rights={Right.READ, Right.NOTEBOOK}, notebook_login="analysts"
        ),
        smaller(rights={Right.READ, Invoicing.APPROVE}),
    ],
)
def test_a_person_may_not_hand_out_more_than_they_hold(target):
    assert not merged(SUPPORT).holds_all(target)


def test_a_role_must_keep_the_exclusions_of_the_person_who_hands_it_out():
    like_analysts = AccessRole(
        name="like",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        rights={Right.READ},
    )
    keeps = AccessRole(
        name="keeps",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        exclude=(Name("Salary"), Prefix("audit")),
        rights={Right.READ},
    )
    assert not merged(ANALYSTS).holds_all(like_analysts)  # it would see Salary
    assert merged(ANALYSTS).holds_all(keeps)


def test_the_answer_of_effective_is_one_type():
    assert isinstance(merged(ANALYSTS, SUPPORT), Effective)
    assert isinstance(effective([ADMINISTRATOR]), Effective)


def test_holds_data_right_everywhere_for_admin_all_exclusions_and_tokens():
    admin = effective([ADMINISTRATOR])
    assert admin.holds(Right.READ)
    assert admin.holds(Right.EDIT)

    admin_col_tok = effective(
        [ADMINISTRATOR],
        limit=TokenLimit(
            mode=Mode.FULL, rights={Right.READ}, collections=(Name("Order"),)
        ),
    )
    assert not admin_col_tok.holds(Right.READ)

    admin_ro_tok = effective(
        [ADMINISTRATOR],
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ, Right.EDIT}),
    )
    assert admin_ro_tok.holds(Right.READ)
    assert not admin_ro_tok.holds(Right.EDIT)
    # token mode ceiling also blocks a data right on a named collection even if listed
    assert not admin_ro_tok.holds(Right.EDIT, "Order")

    all_role = AccessRole(
        name="all_ro",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    assert effective([all_role]).holds(Right.READ)
    assert not effective([all_role]).holds(Right.EDIT)

    all_excl = AccessRole(
        name="all_excl",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("Salary"),),
        rights={Right.READ},
    )
    assert not effective([all_excl]).holds(Right.READ)
    assert not merged(SUPPORT).holds(Right.READ)


def test_administrator_reaches_every_matcher():
    admin = effective([ADMINISTRATOR])
    assert admin.reaches(Name("Customer"))
    assert admin.reaches(Prefix("audit"))


def test_a_token_cannot_give_a_role():
    tok = merged(
        SUPPORT,
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert tok.problems(SUPPORT) == ["a token cannot give a role"]
    assert not tok.holds_all(SUPPORT)


def test_selected_role_cannot_reach_an_excluded_collection():
    base = AccessRole(
        name="all_except_salary",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("Salary"),),
        rights={Right.READ},
    )
    reaches_salary = AccessRole(
        name="hits_salary",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Prefix("Sal"),),
        rights={Right.READ},
    )
    safe_selected = AccessRole(
        name="safe_sel",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("Invoice"),),
        rights={Right.READ},
    )
    eff = effective([base])
    assert not eff.holds_all(reaches_salary)
    assert eff.holds_all(safe_selected)


# ----------------------------------------- three roles and SSO multi-group sync


def test_three_roles_merge_union_of_collections_and_highest_overlapping_mode():
    billing = AccessRole(
        name="billing",
        mode=Mode.FULL,
        collections=Collections.SELECTED,
        select=(Name("Invoice"),),
        rights={Right.READ, Right.EDIT, Right.DELETE},
    )
    eff = merged(ANALYSTS, SUPPORT, billing)
    assert eff.mode_on("Invoice") is Mode.FULL
    assert eff.mode_on("Order") is Mode.NO_DELETE
    assert eff.mode_on("Customer") is Mode.NO_DELETE
    assert eff.mode_on("Product") is Mode.READ_ONLY
    assert eff.mode_on("Salary") is None
    assert eff.holds(Right.DELETE, "Invoice")
    assert not eff.holds(Right.DELETE, "Order")
    assert eff.holds(Right.EXPORT, "Invoice")
    assert eff.holds(Right.NOTEBOOK)


def test_adding_a_lower_mode_role_never_narrows_unless_it_excludes():
    order_reader = AccessRole(
        name="order-reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Prefix("Order"),),
        rights={Right.READ, Right.EXPORT},
    )
    without_exclusion = merged(SUPPORT, order_reader)
    assert without_exclusion.mode_on("Order") is Mode.NO_DELETE
    assert without_exclusion.holds(Right.EDIT, "Order")
    assert without_exclusion.holds(Right.EXPORT, "Order")

    with_exclusion = AccessRole(
        name="no-orders",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("Product"),),
        exclude=(Name("Order"),),
        rights={Right.READ},
    )
    narrowed_by_exclusion = merged(SUPPORT, with_exclusion)
    assert narrowed_by_exclusion.mode_on("Order") is None
    assert not narrowed_by_exclusion.holds(Right.READ, "Order")
    assert narrowed_by_exclusion.mode_on("OrderLine") is Mode.NO_DELETE


def test_sso_multi_group_sync_merges_the_matched_access_roles():
    provider = OIDC(
        "okta",
        discovery_url="https://idp.example.test/.well-known/openid-configuration",
        client_id="client-1",
        client_secret="secret-1",
        groups_claim="groups",
        group_roles={
            "sso-analysts": ANALYSTS,
            "sso-support": SUPPORT,
            "sso-admins": ADMINISTRATOR,
        },
    )
    by_name = {role.name: role for role in provider.group_roles.values()}
    sync = read_group_roles(
        {"groups": ["sso-analysts", "sso-support", "lunch"]},
        "groups",
        provider.group_roles,
    )
    assert sync.granted == frozenset({"analysts", "support"})
    assert sync.managed == frozenset(
        {"analysts", "support", ADMINISTRATOR.name}
    )

    eff = merged(*(by_name[name] for name in sorted(sync.granted)))
    assert eff.mode_on("Customer") is Mode.NO_DELETE
    assert eff.mode_on("Invoice") is Mode.READ_ONLY
    assert eff.mode_on("Salary") is None
    assert eff.holds(Right.EDIT, "Order")
    assert eff.holds(Right.NOTEBOOK)
    assert not eff.holds(Right.MANAGE_USERS)
