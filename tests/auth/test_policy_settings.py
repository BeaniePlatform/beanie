"""Token policy configuration and Auth grouped settings validation."""

import inspect
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, cast

import pytest
from pydantic import ValidationError

import beanie.auth
from beanie._rights import Right
from beanie.auth import (
    AccessRefresh,
    Auth,
    Bearer,
    Hooks,
    Identifier,
    JWTConfig,
    LinkSettings,
    MFARealm,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SocialSettings,
    StoredRole,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import AuthSetupError, InitError

pytestmark = pytest.mark.unit

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)

GROUPS = {
    "tokens": TokenSettings,
    "links": LinkSettings,
    "hooks": Hooks,
    "social": SocialSettings,
    "rights": RightsSettings,
}

FLAT_NAMES = [
    "secret",
    "policies",
    "prefixes",
    "cookie_name",
    "jwt",
    "jwt_revoked_model",
    "backends",
    "reset_ttl",
    "verify_ttl",
    "on_reset_requested",
    "on_verify_requested",
    "on_registered",
    "on_login",
    "on_provider_email_changed",
    "social_model",
    "logout_jti_model",
    "authenticators",
    "link_policy",
    "social_fields",
    "role_model",
    "roles",
    "rules",
    "roles_ttl",
]


class PolicyMember(User):
    pass


class PolicyIdentifier(Identifier):
    pass


class PolicyToken(Token):
    pass


class NoOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None


def make_auth(**extra: Any) -> Auth[PolicyMember]:
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=PolicyMember,
        identifier_model=PolicyIdentifier,
        token_model=PolicyToken,
        clock=lambda: START,
        **extra,
    )


@pytest.mark.parametrize(
    "policy_type, field",
    [
        (Session, "idle"),
        (Session, "absolute"),
        (Bearer, "ttl"),
        (AccessRefresh, "access_ttl"),
        (AccessRefresh, "refresh_ttl"),
    ],
)
@pytest.mark.parametrize("invalid", [timedelta(0), timedelta(seconds=-1), 60])
def test_policy_durations_must_be_positive(
    policy_type: type[Session] | type[Bearer] | type[AccessRefresh],
    field: str,
    invalid: timedelta | int,
) -> None:
    values: dict[str, Any] = {field: invalid}
    with pytest.raises(AuthSetupError, match=field) as caught:
        policy_type(**values)
    assert "positive timedelta" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "timedelta" in caught.value.beanie_hint


def test_session_idle_cannot_exceed_absolute() -> None:
    with pytest.raises(AuthSetupError, match="idle") as caught:
        Session(idle=timedelta(hours=2), absolute=timedelta(hours=1))
    assert "cannot exceed" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "absolute" in caught.value.beanie_hint
    hour = timedelta(hours=1)
    assert Session(idle=hour, absolute=hour).absolute == hour


async def _assert_expiry_refused(
    auth: Auth[PolicyMember],
    policy: str,
    expiry: datetime | str,
    message: str,
    hint_part: str,
) -> None:
    account = PolicyMember.model_construct()
    with pytest.raises(AuthSetupError, match=message) as caught:
        await auth.login(
            account, policy=policy, expires_at=cast(datetime, expiry)
        )
    assert caught.value.beanie_hint is not None
    assert hint_part in caught.value.beanie_hint
    assert account.last_login is None


@pytest.mark.parametrize("policy", ["web", "mobile"])
async def test_explicit_login_expiry_requires_a_bearer_policy(
    policy: str,
) -> None:
    await _assert_expiry_refused(
        make_auth(), policy, START + timedelta(minutes=10), "Bearer", "Bearer"
    )


@pytest.mark.parametrize(
    "expiry",
    [
        START.replace(tzinfo=None),
        START.replace(tzinfo=NoOffset()),
        START,
        START - timedelta(microseconds=1),
        "2090-01-02",
    ],
)
async def test_bearer_login_expiry_requires_a_future_aware_datetime(
    expiry: datetime | str,
) -> None:
    await _assert_expiry_refused(
        make_auth(), "api", expiry, "expires_at", "datetime.now(UTC)"
    )


def test_custom_prefix_validation() -> None:
    with pytest.raises(AuthSetupError, match="prefix") as empty_err:
        make_auth(tokens=TokenSettings(prefixes={"api": ""}))
    assert "non-empty text" in str(empty_err.value)
    assert empty_err.value.beanie_hint is not None
    assert "prefix" in empty_err.value.beanie_hint

    with pytest.raises(ValidationError, match="prefixes"):
        TokenSettings(prefixes={"api": cast(str, 42)})

    with pytest.raises(InitError, match="no token kind") as kind_err:
        make_auth(tokens=TokenSettings(prefixes={"nope": "x_"}))
    assert "session, api, access, refresh" in str(kind_err.value)
    assert kind_err.value.beanie_hint is not None
    assert "session" in kind_err.value.beanie_hint


def test_custom_prefix_must_not_have_jwt_shape_when_jwt_is_configured() -> (
    None
):
    jwt = JWTConfig(issuer="issuer", audience="api", secret=b"x" * 32)
    with pytest.raises(AuthSetupError, match="prefix") as caught:
        make_auth(
            tokens=TokenSettings(
                prefixes={"api": "service.local.api"}, jwt=jwt
            ),
        )
    assert "JWT form" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "JWT enabled" in caught.value.beanie_hint
    assert (
        make_auth(
            tokens=TokenSettings(prefixes={"api": "service.api_"}, jwt=jwt),
        ).prefixes["api"]
        == "service.api_"
    )
    assert (
        make_auth(
            tokens=TokenSettings(prefixes={"api": "service.local.api"}),
        ).prefixes["api"]
        == "service.local.api"
    )


def test_auth_init_accepts_top_level_and_grouped_settings_only() -> None:
    names = set(inspect.signature(Auth.__init__).parameters) - {"self"}
    assert names == {
        "user_model",
        "identifier_model",
        "token_model",
        "identifiers",
        "hasher",
        "throttle",
        "clock",
        "authorizer",
        "right_types",
        "mfa",
        "secrets",
        "database",
        *GROUPS,
    }


@pytest.mark.parametrize("name", FLAT_NAMES)
def test_flat_setting_names_are_not_accepted(name: str) -> None:
    with pytest.raises(TypeError, match=name):
        make_auth(**{name: None})


@pytest.mark.parametrize("name", list(GROUPS))
def test_every_settings_group_is_exported_and_keyword_only(name: str) -> None:
    group = GROUPS[name]
    assert getattr(beanie.auth, group.__name__) is group
    assert group.__name__ in beanie.auth.__all__
    with pytest.raises(TypeError):
        cast(Any, group)(1)


def test_settings_groups_are_frozen_and_forbid_extra_fields() -> None:
    with pytest.raises(ValidationError):
        cast(Any, TokenSettings()).cookie_name = "other"
    with pytest.raises(ValidationError):
        cast(Any, LinkSettings()).reset_ttl = timedelta(minutes=1)
    with pytest.raises(ValidationError):
        cast(Any, Hooks()).on_login = None
    with pytest.raises(ValidationError):
        cast(Any, SocialSettings()).social_model = None
    with pytest.raises(ValidationError):
        cast(Any, RightsSettings()).roles_ttl = timedelta(seconds=1)

    for group_cls in GROUPS.values():
        with pytest.raises(ValidationError):
            group_cls(not_a_setting=1)


def test_settings_defaults_and_wiring() -> None:
    default_auth = make_auth()
    assert sorted(default_auth.policies) == ["api", "mobile", "web"]
    assert default_auth.cookie_name == "beanie_session"
    assert default_auth.jwt is None
    assert default_auth.reset_ttl == timedelta(hours=1)
    assert default_auth.verify_ttl == timedelta(days=3)
    assert default_auth.roles_ttl == timedelta(seconds=30)
    assert default_auth.role_model is None
    assert default_auth.authenticators == []
    assert len(default_auth.backends) == 2

    def on_login(user: PolicyMember) -> None:
        return None

    configured = make_auth(
        tokens=TokenSettings(
            policies={"web": Session(), "mobile": AccessRefresh()},
            cookie_name="sid",
        ),
        links=LinkSettings(reset_ttl=timedelta(minutes=5)),
        hooks=Hooks(on_login=on_login),
        rights=RightsSettings(
            roles=[Role(name="editor", rights={Right.EDIT})],
            roles_ttl=timedelta(seconds=7),
        ),
        social=SocialSettings(social_fields=lambda identity: {}),
        secrets=Secrets(current="s" * 40),
    )
    assert sorted(configured.policies) == ["mobile", "web"]
    assert configured.cookie_name == "sid"
    assert configured.reset_ttl == timedelta(minutes=5)
    assert configured.roles_ttl == timedelta(seconds=7)
    assert configured.can_sign
    editor = PolicyMember.model_construct(roles=["editor"])
    assert configured.can(editor, Right.EDIT)


@pytest.mark.parametrize(
    "build",
    [
        lambda: TokenSettings(cookie_name=cast(str, 5)),
        lambda: TokenSettings(jwt_revoked_model=cast(Any, int)),
        lambda: LinkSettings(reset_ttl=cast(timedelta, "soon")),
        lambda: Hooks(on_login=cast(Any, 5)),
        lambda: SocialSettings(social_model=cast(Any, int)),
        lambda: RightsSettings(roles_ttl=cast(timedelta, "x")),
    ],
)
def test_settings_groups_validate_field_types_with_pydantic(
    build: Any,
) -> None:
    with pytest.raises(ValidationError):
        build()


@pytest.mark.parametrize("name", list(GROUPS))
def test_wrong_group_class_is_refused_with_a_hint(name: str) -> None:
    with pytest.raises(AuthSetupError) as raised:
        make_auth(**{name: {"x": 1}})
    assert name in str(raised.value)
    assert GROUPS[name].__name__ in (raised.value.beanie_hint or "")


def test_role_model_and_custom_authorizer_do_not_mix() -> None:
    class CustomAuthorizer:
        def can(self, *args: Any, **kwargs: Any) -> bool:
            return True

    with pytest.raises(AuthSetupError, match="role_model") as caught:
        make_auth(
            rights=RightsSettings(role_model=StoredRole),
            authorizer=CustomAuthorizer(),
        )
    assert "do not mix" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "authorizer" in caught.value.beanie_hint
