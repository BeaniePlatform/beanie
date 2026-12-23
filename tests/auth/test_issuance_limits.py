"""Size limits on issued signed links, state tokens, and JWTs, plus refresh lifetime anchors."""

from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import (
    AccessRefresh,
    Auth,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    MFARealm,
    PasswordHasher,
    Secrets,
    Signer,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.auth.keys import KeyRing, SigningKey
from beanie.exceptions import AuthSetupError, JWTSetupError
from tests.support.database import init, init_with_client_options
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

ISSUANCE_TIME = datetime(2090, 1, 1, 12, tzinfo=UTC)


class IssuanceUser(User):
    pass


class IssuanceIdentifier(Identifier):
    pass


class IssuanceToken(Token):
    pass


def test_issuing_a_signed_link_respects_the_reader_limit() -> None:
    signer = Signer(Secrets(current=b"s" * 32))
    lifetime = timedelta(minutes=10)

    with pytest.raises(AuthSetupError, match="2048") as rejected:
        signer.sign(
            "invite",
            "local-user",
            now=ISSUANCE_TIME,
            ttl=lifetime,
            data={"note": "Department instructions. " * 90},
        )
    assert "less data" in (rejected.value.beanie_hint or "")

    data = {"note": "x" * 1438}
    issued = signer.sign(
        "invite", "local-user", now=ISSUANCE_TIME, ttl=lifetime, data=data
    )
    assert len(issued) == 2048
    read_back = signer.peek(issued, "invite", ISSUANCE_TIME)
    assert read_back is not None
    assert read_back.subject == "local-user"
    assert read_back.data == data


def mobile_auth(config: JWTConfig | None = None) -> Auth[IssuanceUser]:
    return Auth(
        user_model=IssuanceUser,
        identifier_model=IssuanceIdentifier,
        token_model=IssuanceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.username()],
        clock=lambda: ISSUANCE_TIME,
        tokens=TokenSettings(
            policies={
                "mobile": AccessRefresh(
                    access_format="opaque" if config is None else "jwt"
                )
            },
            jwt=config,
        ),
        mfa=MFARealm.disabled(),
    )


async def register_local_reader(auth: Auth[IssuanceUser]) -> IssuanceUser:
    return await auth.register(
        identifiers={"username": "local-reader"},
        password="a local test passphrase",
    )


async def test_issuing_an_oversized_link_or_state_gives_a_hint() -> None:
    auth = Auth(
        user_model=IssuanceUser,
        identifier_model=IssuanceIdentifier,
        token_model=IssuanceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.username()],
        clock=lambda: ISSUANCE_TIME,
        secrets=Secrets(current=b"s" * 32),
        mfa=MFARealm.disabled(),
    )
    async with init(*auth.models):
        user = await register_local_reader(auth)
        lifetime = timedelta(minutes=10)
        data = {"note": "Department instructions. " * 90}

        with pytest.raises(AuthSetupError, match="2048") as link:
            auth.issue_link(user, "invite", ttl=lifetime, data=data)
        assert "less data" in (link.value.beanie_hint or "")

        with pytest.raises(AuthSetupError, match="2048") as state:
            auth.issue_state("signin", "local-reader", ttl=lifetime, data=data)
        assert "less data" in (state.value.beanie_hint or "")


@pytest.mark.parametrize(
    "mode,scope_tail_size", [("hs256", 191), ("es256", 139)]
)
async def test_issuing_a_jwt_respects_the_reader_limit(
    mode: Literal["hs256", "es256"], scope_tail_size: int
) -> None:
    issuer = "https://local.example.test"
    if mode == "hs256":
        config = JWTConfig(secret=b"j" * 32, issuer=issuer, audience="records")
    else:
        config = JWTConfig(
            keys=KeyRing(SigningKey.generate(kid="local-test")),
            issuer=issuer,
            audience="records",
        )
    auth = mobile_auth(config)
    async with init(*auth.models):
        user = await register_local_reader(auth)
        too_big = TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ},
            collections=[
                Name(f"department_{number:03d}") for number in range(200)
            ],
        )

        with pytest.raises(JWTSetupError, match="maximum of 4096") as rejected:
            await auth.login(user, policy="mobile", limit=too_big)
        hint = rejected.value.beanie_hint or ""
        assert "fewer scopes" in hint
        assert "opaque access token" in hint
        assert await IssuanceToken.count() == 0
        assert user.last_login is None

        # Fit just under/at 4096 bytes and verify round-trip
        base_cols = [Name(f"department_{number:03d}") for number in range(90)]
        probe = TokenLimit(
            mode=Mode.READ_ONLY, rights={Right.READ}, collections=base_cols
        )
        issued_probe = await auth.login(user, policy="mobile", limit=probe)
        assert isinstance(issued_probe, Issued)
        slack = 4096 - len(issued_probe.token)
        # Base64url expands 3 bytes -> 4 chars, so floor(slack * 3 / 4) minus JSON overhead fits <= 4096
        pad = max(1, (slack * 3) // 4 - 20)
        boundary_limit = TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ},
            collections=[*base_cols, Name("r" * pad)],
        )
        issued = await auth.login(user, policy="mobile", limit=boundary_limit)
        assert isinstance(issued, Issued)
        assert len(issued.token) <= 4096
        read_back = await auth.principal_for_jwt(issued.token)
        assert read_back is not None
        assert read_back.user.id == user.id
        assert read_back.limit == boundary_limit


@pytest.mark.parametrize("previous_format", ["jwt", "opaque"])
async def test_jwt_size_refusal_leaves_the_previous_refresh_available(
    previous_format: Literal["jwt", "opaque"],
) -> None:
    previous_key = SigningKey.generate("ES256", kid="es-key")
    replacement_key = SigningKey.generate("RS256", kid="rsa-key")
    issuer = "https://local.example.test"
    audience = "records"
    fitting_jwt = mobile_auth(
        JWTConfig(keys=KeyRing(previous_key), issuer=issuer, audience=audience)
    )
    oversized_jwt = mobile_auth(
        JWTConfig(
            keys=KeyRing(previous_key, replacement_key, signing="rsa-key"),
            issuer=issuer,
            audience=audience,
        )
    )
    previous = mobile_auth() if previous_format == "opaque" else fitting_jwt
    async with init(*previous.models):
        user = await register_local_reader(previous)
        limit = TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ},
            collections=[
                Name(f"department_{number:03d}") for number in range(100)
            ],
        )
        initial = await previous.login(user, policy="mobile", limit=limit)
        assert isinstance(initial, Issued)
        old_refresh = initial.refresh_token
        assert old_refresh is not None

        with pytest.raises(JWTSetupError, match="4096") as rejected:
            await oversized_jwt.refresh(old_refresh)
        hint = rejected.value.beanie_hint or ""
        assert "fewer scopes" in hint
        assert "opaque access token" in hint
        row = await previous.lookup(old_refresh)
        assert row is not None
        assert row.used_at is None
        assert row.family is not None
        if previous_format == "opaque":
            old_access = await oversized_jwt.principal_for_token(
                initial.token, kinds=("access",)
            )
            assert old_access is not None
            assert old_access.user.id == user.id
            assert old_access.limit == limit
            assert await IssuanceToken.count() == 2
        else:
            assert await IssuanceToken.count() == 1

        rotated = await fitting_jwt.refresh(old_refresh)
        assert isinstance(rotated, Issued)
        assert rotated.refresh_token is not None
        assert rotated.refresh_token != old_refresh
        principal = await fitting_jwt.principal_for_jwt(rotated.token)
        assert principal is not None
        assert principal.user.id == user.id
        assert principal.limit == limit
        assert isinstance(principal.token, dict)
        assert principal.token["sid"] == row.family
        used_refresh = await fitting_jwt.lookup(old_refresh)
        assert used_refresh is not None
        assert used_refresh.used_at is not None
        if previous_format == "opaque":
            assert await fitting_jwt.lookup(initial.token) is None


async def test_rotated_access_and_refresh_lifetimes_have_distinct_anchors() -> (
    None
):
    policy = AccessRefresh(
        access_format="jwt",
        access_ttl=timedelta(seconds=8),
        refresh_ttl=timedelta(days=1),
    )
    auth = Auth(
        user_model=IssuanceUser,
        identifier_model=IssuanceIdentifier,
        token_model=IssuanceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.username()],
        tokens=TokenSettings(
            policies={"mobile": policy},
            jwt=JWTConfig(
                secret=b"j" * 32,
                issuer="https://local.example.test",
                audience="records",
            ),
        ),
        mfa=MFARealm.disabled(),
    )
    async with init_with_client_options(
        *auth.models, client_options={"appName": unique_app_name()}
    ) as database:
        user = await register_local_reader(auth)
        initial = await auth.login(user, policy="mobile")
        assert isinstance(initial, Issued)
        assert initial.refresh_token is not None
        token_collection = IssuanceToken.get_pymongo_collection().name
        async with failpoint(
            database.client,
            mode={"times": 1},
            data={
                "failCommands": ["update"],
                "namespace": f"{database.name}.{token_collection}",
                "blockConnection": True,
                "blockTimeMS": 1500,
            },
        ):
            rotated = await auth.refresh(initial.refresh_token)

        assert isinstance(rotated, Issued)
        assert rotated.refresh_token is not None
        access = await auth.principal_for_jwt(rotated.token)
        previous_refresh = await auth.lookup(initial.refresh_token)
        new_refresh = await auth.lookup(rotated.refresh_token)
        assert access is not None
        assert isinstance(access.token, dict)
        assert previous_refresh is not None
        assert previous_refresh.used_at is not None
        assert new_refresh is not None
        assert new_refresh.expires_at is not None
        access_start = datetime.fromtimestamp(access.token["iat"], UTC)
        assert access_start <= previous_refresh.used_at.replace(tzinfo=UTC)
        assert access.token["exp"] - access.token["iat"] == 8
        assert rotated.expires_at is not None
        assert int(rotated.expires_at.timestamp()) == access.token["exp"]
        assert rotated.refresh_expires_at is not None
        refresh_start = rotated.refresh_expires_at - policy.refresh_ttl
        assert refresh_start >= previous_refresh.used_at.replace(
            tzinfo=UTC
        ) + timedelta(seconds=1)
        persisted_expiry = rotated.refresh_expires_at.replace(
            microsecond=(rotated.refresh_expires_at.microsecond // 1000) * 1000
        )
        assert new_refresh.expires_at.replace(tzinfo=UTC) == persisted_expiry
