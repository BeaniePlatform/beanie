"""User registration, identifier lookup, password authentication, and login throttling."""

import asyncio
import base64
import hashlib

import pytest

from beanie.auth import (
    Auth,
    Hooks,
    Identifier,
    Identifiers,
    LoginThrottle,
    MFARealm,
    PasswordHasher,
    Token,
    User,
)
from beanie.exceptions import (
    AuthSetupError,
    IdentifierError,
    IdentifierTakenError,
    TooManyAttemptsError,
    WeakPasswordError,
)
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"


class Account(User):
    company: str | None = None


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_auth(
    *,
    identifiers: list | None = None,
    hooks: Hooks | None = None,
    hasher: PasswordHasher | None = None,
    throttle: LoginThrottle | None = None,
) -> Auth[Account]:
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        identifiers=identifiers
        or [Identifiers.email(), Identifiers.username()],
        hasher=hasher or PasswordHasher(scrypt_n=2**12),
        hooks=hooks,
        throttle=throttle,
        mfa=MFARealm.disabled(),
    )


@pytest.fixture
async def auth():
    instance = make_auth()
    async with init(*instance.models):
        yield instance


async def count_users() -> int:
    return await Account.find_all().count()


def test_models_lists_what_init_beanie_needs() -> None:
    instance = make_auth()
    assert instance.models[:3] == [Account, AccountIdentifier, AccountToken]


async def test_register_rejects_the_internally_managed_password_hash() -> None:
    instance = Auth(
        user_model=Account,
        hasher=PasswordHasher(scrypt_n=2**12),
        mfa=MFARealm.disabled(),
    )

    with pytest.raises(AuthSetupError, match="password_hash") as rejected:
        await instance.register(identifiers={}, password_hash=None)

    assert "password=" in (rejected.value.beanie_hint or "")


async def test_register_makes_a_user_and_its_identifiers(
    auth: Auth[Account],
) -> None:
    user = await auth.register(
        identifiers={"email": " Ann@Example.com ", "username": "Ann"},
        password=PASSWORD,
        company="Acme",
    )
    assert user.id is not None
    assert user.company == "Acme"
    assert user.is_active
    assert user.password_hash is not None
    assert PASSWORD not in user.password_hash.reveal()
    found = await AccountIdentifier.find(
        AccountIdentifier.user_id == user.id
    ).to_list()
    assert {(i.kind, i.value) for i in found} == {
        ("email", "ann@example.com"),
        ("username", "ann"),
    }


async def test_register_without_a_password_is_for_provider_users(
    auth: Auth[Account],
) -> None:
    user = await auth.register(identifiers={"email": "ann@example.com"})
    assert user.password_hash is None


async def test_a_password_needs_an_identifier_to_log_in_with(
    auth: Auth[Account],
) -> None:
    with pytest.raises(AuthSetupError, match="identifier"):
        await auth.register(identifiers={}, password=PASSWORD)
    assert await count_users() == 0


async def test_unknown_kind_is_refused(auth: Auth[Account]) -> None:
    with pytest.raises(AuthSetupError, match="phone"):
        await auth.register(
            identifiers={"phone": "+351912345678"}, password=PASSWORD
        )


async def test_invalid_identifier_is_refused(auth: Auth[Account]) -> None:
    with pytest.raises(IdentifierError, match="e-mail address"):
        await auth.register(identifiers={"email": "nope"}, password=PASSWORD)
    assert await count_users() == 0


async def test_weak_password_is_refused_and_nothing_is_made(
    auth: Auth[Account],
) -> None:
    with pytest.raises(WeakPasswordError, match="at least"):
        await auth.register(
            identifiers={"email": "ann@example.com"}, password="short"
        )
    assert await count_users() == 0


@pytest.mark.parametrize("again", ["ann@example.com", "ANN@EXAMPLE.COM"])
async def test_an_identifier_can_be_taken_once(
    auth: Auth[Account], again: str
) -> None:
    await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    with pytest.raises(IdentifierTakenError, match="already in use"):
        await auth.register(identifiers={"email": again}, password=PASSWORD)
    assert await count_users() == 1


async def test_a_taken_second_identifier_leaves_nothing_behind(
    auth: Auth[Account],
) -> None:
    await auth.register(identifiers={"username": "ann"}, password=PASSWORD)
    with pytest.raises(IdentifierTakenError, match="already in use"):
        await auth.register(
            identifiers={"email": "bob@example.com", "username": "ann"},
            password=PASSWORD,
        )
    assert await count_users() == 1
    assert await AccountIdentifier.find_all().count() == 1


async def test_two_registrations_at_once_make_one_user(
    auth: Auth[Account],
) -> None:
    results = await asyncio.gather(
        *(
            auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(r, IdentifierTakenError) for r in results) == 1
    assert await count_users() == 1
    assert await AccountIdentifier.find_all().count() == 1


async def test_find_user_by_identifier(auth: Auth[Account]) -> None:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    found = await auth.find_user("email", "ANN@example.com")
    assert found is not None
    assert found.id == user.id
    assert await auth.find_user("email", "bob@example.com") is None


async def test_email_lookup_preserves_distinct_unicode_local_parts(
    auth: Auth[Account],
) -> None:
    narrow = await auth.register(identifiers={"email": "Ann@example.test"})
    fullwidth_local_part = "\uff21\uff4e\uff4e"
    wide = await auth.register(
        identifiers={"email": f"{fullwidth_local_part}@example.test"}
    )

    assert narrow.id != wide.id
    for value, expected in (
        ("\tANN@EXAMPLE.TEST ", narrow),
        (f"\u00a0{fullwidth_local_part.upper()}@EXAMPLE.TEST\u00a0", wide),
    ):
        found = await auth.find_user("email", value)
        assert found is not None
        assert found.id == expected.id


async def test_find_user_by_id_gives_the_user_or_none(
    auth: Auth[Account],
) -> None:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    found = await auth.find_user_by_id(user.id)
    assert found is not None
    assert found.id == user.id
    assert await auth.find_user_by_id(PydanticObjectId()) is None


@pytest.mark.parametrize("is_async", [False, True])
async def test_on_registered_hook(is_async: bool) -> None:
    seen: list[PydanticObjectId | None] = []

    def remember(user: User) -> None:
        seen.append(user.id)

    async def remember_later(user: User) -> None:
        await asyncio.sleep(0)
        seen.append(user.id)

    instance = make_auth(
        identifiers=[Identifiers.email()],
        hooks=Hooks(on_registered=remember_later if is_async else remember),
    )
    async with init(*instance.models):
        user = await instance.register(
            identifiers={"email": "ann@example.com"}
        )
        assert seen == [user.id]


async def make_user(auth: Auth[Account], **fields: object) -> Account:
    return await auth.register(
        identifiers={"email": "ann@example.com", "username": "ann"},
        password=PASSWORD,
        **fields,
    )


@pytest.mark.parametrize(
    "login", ["ann@example.com", "ANN@Example.com", "ann", "Ann"]
)
async def test_right_password_with_any_identifier(
    auth: Auth[Account], login: str
) -> None:
    user = await make_user(auth)
    found = await auth.authenticate(login, PASSWORD)
    assert found is not None
    assert found.id == user.id


async def test_wrong_password_unknown_identifier_and_garbage(
    auth: Auth[Account],
) -> None:
    await make_user(auth)
    assert await auth.authenticate("ann", "wrong password") is None
    assert await auth.authenticate("nobody", PASSWORD) is None
    assert await auth.authenticate("", PASSWORD) is None
    assert await auth.authenticate("a b c ;", PASSWORD) is None


async def test_an_inactive_user_cannot_log_in(auth: Auth[Account]) -> None:
    user = await make_user(auth)
    await user.set({Account.is_active: False})
    assert await auth.authenticate("ann", PASSWORD) is None


async def test_a_user_without_a_password_cannot_log_in(
    auth: Auth[Account],
) -> None:
    await auth.register(identifiers={"email": "ann@example.com"})
    assert await auth.authenticate("ann@example.com", PASSWORD) is None


async def test_an_unknown_user_still_costs_one_hash_check() -> None:
    class CountingHasher(PasswordHasher):
        def __init__(self) -> None:
            super().__init__(scrypt_n=2**12)
            self.calls = 0

        def verify(self, password: str, stored: str):
            self.calls += 1
            return super().verify(password, stored)

    hasher = CountingHasher()
    instance = make_auth(identifiers=[Identifiers.email()], hasher=hasher)
    async with init(*instance.models):
        await instance.authenticate("nobody@example.com", PASSWORD)
    assert hasher.calls == 1


async def test_a_foreign_hash_is_replaced_at_login(
    auth: Auth[Account],
) -> None:
    user = await make_user(auth)
    digest = hashlib.pbkdf2_hmac(
        "sha256", PASSWORD.encode(), b"saltsalt", 1000
    )
    foreign = (
        f"pbkdf2_sha256$1000$saltsalt${base64.b64encode(digest).decode()}"
    )
    await user.set({Account.password_hash: foreign})

    assert await auth.authenticate("ann", PASSWORD) is not None
    again = await Account.get(user.id)
    assert again is not None
    assert again.password_hash is not None
    assert again.password_hash.reveal().startswith("beanie_scrypt$")
    assert await auth.authenticate("ann", PASSWORD) is not None


async def test_a_wrong_password_does_not_replace_the_hash(
    auth: Auth[Account],
) -> None:
    user = await make_user(auth)
    before = user.password_hash
    await auth.authenticate("ann", "wrong password")
    stored = await Account.get(user.id)
    assert stored is not None
    assert stored.password_hash == before


async def test_prelookup_throttle_keys_follow_email_identity() -> None:
    class RecordingThrottle(LoginThrottle):
        def __init__(self) -> None:
            super().__init__()
            self.checked: list[str] = []

        def wait(self, user: str, address: str | None) -> float:
            self.checked.append(user)
            return super().wait(user, address)

    throttle = RecordingThrottle()
    instance = make_auth(identifiers=[Identifiers.email()], throttle=throttle)
    async with init(*instance.models):
        plain_email = "Ann@example.test"
        fullwidth_email = "\uff21\uff4e\uff4e@example.test"
        plain_account = await instance.register(
            identifiers={"email": plain_email}, password=PASSWORD
        )
        fullwidth_account = await instance.register(
            identifiers={"email": fullwidth_email}, password=PASSWORD
        )

        first_keys: list[str] = []
        for typed, expected in (
            (plain_email, plain_account),
            (f" {plain_email.upper()} ", plain_account),
            (fullwidth_email, fullwidth_account),
        ):
            throttle.checked.clear()
            account = await instance.authenticate(typed, PASSWORD)
            assert account is not None
            assert account.id == expected.id
            first_keys.append(throttle.checked[0])

    plain_key, uppercase_plain_key, fullwidth_key = first_keys
    assert plain_key == uppercase_plain_key
    assert plain_key != fullwidth_key


@pytest.fixture
async def throttled():
    clock = Clock()
    instance = make_auth(
        identifiers=[Identifiers.email()],
        throttle=LoginThrottle(
            per_user=3, per_address=5, window=60.0, clock=clock
        ),
    )
    async with init(*instance.models):
        yield instance, clock


async def test_too_many_wrong_passwords_lock_the_name(throttled) -> None:
    auth, clock = throttled
    await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    for _ in range(3):
        assert await auth.authenticate("ann@example.com", "wrong one") is None
    with pytest.raises(TooManyAttemptsError, match="too many") as caught:
        await auth.authenticate("ann@example.com", PASSWORD)
    assert 0 < caught.value.wait <= 60
    clock.now += 61
    assert await auth.authenticate("ann@example.com", PASSWORD) is not None


async def test_a_right_login_clears_the_count(throttled) -> None:
    auth, _ = throttled
    await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    for _ in range(2):
        await auth.authenticate("ann@example.com", "wrong one")
    assert await auth.authenticate("ann@example.com", PASSWORD) is not None
    for _ in range(2):
        await auth.authenticate("ann@example.com", "wrong one")
    assert await auth.authenticate("ann@example.com", PASSWORD) is not None


async def test_one_address_trying_many_names_is_locked(throttled) -> None:
    auth, _ = throttled
    for number in range(5):
        await auth.authenticate(
            f"user{number}@example.com", "wrong one", address="10.0.0.1"
        )
    with pytest.raises(TooManyAttemptsError, match="too many"):
        await auth.authenticate(
            "other@example.com", "wrong one", address="10.0.0.1"
        )
    assert (
        await auth.authenticate(
            "other@example.com", "wrong one", address="10.0.0.2"
        )
        is None
    )
