"""BEANI-2345 stage 1: the groups of a provider map to `Role` OBJECTS (rows
4 A of the demo, 1030 A): `OIDC(group_roles={"ldap-it": ADMINISTRATOR})`. The
claims carry no rights. The sync still stores role NAMES on the person (the
edge): `RoleSync` is built from `role.name`. A bare text for a role is refused
with a hint."""

import pytest

from beanie._rights import Right
from beanie.auth import ADMINISTRATOR, Role
from beanie.auth._social import RoleSync, check_group_roles, read_group_roles
from beanie.auth.external import Create
from beanie.auth.oauth import OIDC
from beanie.exceptions import JWTSetupError, OAuthSetupError

pytestmark = pytest.mark.unit

DEV = Role(name="dev", rights={Right.READ})
MAP = {"ldap-it": ADMINISTRATOR, "ldap-eng": DEV}


def test_a_group_gives_the_name_of_its_role_object():
    got = read_group_roles({"groups": ["ldap-eng", "ldap-it"]}, "groups", MAP)
    assert got == RoleSync(
        managed=frozenset({ADMINISTRATOR.name, "dev"}),
        granted=frozenset({ADMINISTRATOR.name, "dev"}),
    )


def test_only_the_roles_of_the_map_are_managed():
    got = read_group_roles({"groups": ["ldap-eng", "lunch"]}, "groups", MAP)
    assert got.granted == {"dev"}
    assert got.managed == {ADMINISTRATOR.name, "dev"}


def test_a_claim_with_rights_in_it_gives_no_right():
    claims = {"groups": ["ldap-eng"], "rights": ["read"], "roles": ["admin"]}
    got = read_group_roles(claims, "groups", MAP)
    assert got.granted == {"dev"}


def test_a_missing_claim_takes_the_managed_roles_away_and_grants_none():
    got = read_group_roles({"sub": "x"}, "groups", MAP)
    assert got.granted == frozenset()
    assert got.managed == {ADMINISTRATOR.name, "dev"}


@pytest.mark.parametrize(
    "wrong",
    [
        {"ldap-it": "admin"},
        {"ldap-it": ADMINISTRATOR, "ldap-eng": "dev"},
        {"ldap-eng": ["dev"]},
        {"ldap-eng": None},
    ],
)
def test_a_bare_text_for_a_role_is_refused_with_the_way_to_write_it(wrong):
    with pytest.raises(OAuthSetupError) as caught:
        check_group_roles(wrong, "groups")
    assert "Role object" in caught.value.message
    assert "ADMINISTRATOR" in caught.value.beanie_hint


@pytest.mark.parametrize("wrong", [{}, None, "ldap-it", [DEV]])
def test_a_map_that_is_not_a_map_of_groups_to_roles_is_refused(wrong):
    with pytest.raises(OAuthSetupError, match="group_roles is a map"):
        check_group_roles(wrong, "groups")


def test_a_provider_takes_the_map_of_role_objects():
    provider = OIDC(
        "fake",
        discovery_url="https://idp.example.test/.well-known/openid-configuration",
        client_id="c",
        client_secret="s",
        groups_claim="groups",
        group_roles=MAP,
    )
    assert provider.group_roles == MAP


def test_a_provider_refuses_a_map_of_texts():
    with pytest.raises(OAuthSetupError, match="Role object"):
        OIDC(
            "fake",
            discovery_url="https://idp.example.test/.well-known/openid-configuration",
            client_id="c",
            client_secret="s",
            groups_claim="groups",
            group_roles={"ldap-it": "admin"},
        )


def test_an_external_token_mapping_refuses_a_map_of_texts_too():
    assert Create("idp", group_roles=MAP).group_roles == MAP
    with pytest.raises(JWTSetupError, match="Role object"):
        Create("idp", group_roles={"ldap-it": "admin"})


def test_several_groups_grant_all_matched_roles_and_ignore_unmapped_groups():
    auditor = Role(name="auditor", rights={Right.HISTORY})
    group_map = {
        "ldap-it": ADMINISTRATOR,
        "ldap-eng": DEV,
        "ldap-audit": auditor,
    }
    got = read_group_roles(
        {"groups": ["ldap-eng", "ldap-audit", "coffee-club"]},
        "groups",
        group_map,
    )
    assert got == RoleSync(
        managed=frozenset({ADMINISTRATOR.name, "dev", "auditor"}),
        granted=frozenset({"dev", "auditor"}),
    )
