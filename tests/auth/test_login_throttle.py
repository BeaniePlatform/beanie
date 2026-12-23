"""In-memory login throttle, canonical name folding, key bounding, and presence confirmation."""

from typing import Any

import pytest

from beanie.auth import (
    Auth,
    Identifier,
    Identifiers,
    LoginThrottle,
    MFARealm,
    PasswordHasher,
    User,
)
from beanie.auth._identifiers import canonical_name
from beanie.exceptions import IdentifierError, ReauthenticationRequiredError
from beanie.fields import PydanticObjectId, Sensitive

pytestmark = pytest.mark.unit

FDFA = chr(0xFDFA)  # NFKC expands this character to 18 characters
LONG_S = chr(0x17F)
SHARP_S = chr(0xDF)
FULLWIDTH_ANN = chr(0xFF21) + chr(0xFF2E) + chr(0xFF2E)


class ThrottleMember(User):
    pass


class ThrottleIdentifier(Identifier):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_throttle(clock: Clock, **limits: Any) -> LoginThrottle:
    limits.setdefault("per_address", 1000)
    return LoginThrottle(clock=clock, **limits)


def fail(
    throttle: LoginThrottle, user: str, address: str | None, times: int = 1
) -> None:
    for _ in range(times):
        throttle.failed(user, address)


def test_stranger_locks_only_their_own_pair() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=3, window=900, slow_delay=2)
    fail(throttle, "admin", "10.0.0.1", 3)
    assert throttle.wait("admin", "10.0.0.1") == pytest.approx(900)
    clock.now += 2
    assert throttle.wait("admin", "10.0.0.2") == 0


def test_one_name_from_many_addresses_is_slowed_not_locked() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=3, window=900, slow_delay=2)
    for index in range(3):
        fail(throttle, "admin", f"10.0.0.{index}")
    assert throttle.wait("admin", "10.9.9.9") == pytest.approx(2)
    clock.now += 1
    assert throttle.wait("admin", "10.9.9.9") == pytest.approx(1)
    clock.now += 1
    assert throttle.wait("admin", "10.9.9.9") == 0
    fail(throttle, "admin", "10.9.9.9")
    assert throttle.wait("admin", "10.9.9.9") == pytest.approx(2)


def test_slow_down_does_not_touch_other_names() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=2, slow_delay=2)
    fail(throttle, "admin", "a", 2)
    assert throttle.wait("bob", "b") == 0


def test_without_address_the_name_itself_is_locked() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=2, window=60, slow_delay=2)
    fail(throttle, "ann", None, 2)
    assert throttle.wait("ann", None) == pytest.approx(60)


def test_lock_follows_canonical_name_not_spelling() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=2, slow_delay=0)
    throttle.failed("Ann", "a")
    throttle.failed("ANN", "a")
    assert throttle.wait("ann", "a") > 0


def test_pair_lock_ends_with_window() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=2, window=60, slow_delay=2)
    fail(throttle, "ann", "a", 2)
    clock.now += 61
    assert throttle.wait("ann", "a") == 0


def test_succeeded_clears_every_pair_of_name_and_keeps_others() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=2, slow_delay=2)
    fail(throttle, "ann", "a", 2)
    fail(throttle, "ann", "b", 1)
    fail(throttle, "bob", "a", 2)
    throttle.succeeded("ann")
    assert throttle.wait("ann", "a") == 0
    assert throttle.wait("ann", "b") == 0
    assert throttle.wait("bob", "a") > 0


def test_address_has_its_own_limit() -> None:
    clock = Clock()
    throttle = make_throttle(clock, per_user=100, per_address=3, slow_delay=0)
    for name in ("a", "b", "c"):
        throttle.failed(name, "9.9.9.9")
    assert throttle.wait("fresh", "9.9.9.9") > 0
    assert throttle.wait("fresh", "8.8.8.8") == 0


def test_finished_windows_are_pruned_and_unknown_queries_keep_nothing() -> (
    None
):
    clock = Clock()
    throttle = make_throttle(clock, per_user=5, window=60, slow_delay=0)
    for index in range(100):
        assert throttle.wait(f"name{index}", f"10.0.{index}.1") == 0
    assert throttle.tracked == 0

    for index in range(200):
        throttle.failed(f"name{index}", f"10.0.{index}.1")
    assert throttle.tracked > 200
    clock.now += 61
    throttle.failed("late", "10.255.0.1")
    assert throttle.tracked <= 3


def test_auth_keeps_falsy_throttle_instance() -> None:
    class EmptyThrottle(LoginThrottle):
        def __bool__(self) -> bool:
            return False

    mine = EmptyThrottle()
    auth = Auth(
        user_model=ThrottleMember,
        identifier_model=ThrottleIdentifier,
        identifiers=[Identifiers.email()],
        throttle=mine,
        mfa=MFARealm.disabled(),
    )
    assert auth.throttle is mine


async def test_successful_presence_confirmation_clears_failures() -> None:
    throttle = LoginThrottle(per_user=2)
    hasher = PasswordHasher(scrypt_n=2**8)
    auth = Auth(
        user_model=ThrottleMember,
        throttle=throttle,
        hasher=hasher,
        mfa=MFARealm.disabled(),
    )
    password = "sample test password"
    user = ThrottleMember.model_construct(
        id=PydanticObjectId(), password_hash=Sensitive(hasher.hash(password))
    )
    key = f"step-up:{user.id}"
    throttle.failed(key, None)

    await auth.confirm_presence(user, password)
    with pytest.raises(
        ReauthenticationRequiredError, match="password is needed"
    ):
        await auth.confirm_presence(user, "incorrect test password")

    assert throttle.wait(key, None) == 0
    throttle.failed(key, None)
    assert throttle.wait(key, None) > 0


def test_huge_throttle_key_is_bounded_and_huge_identifier_refused() -> None:
    throttle = LoginThrottle()
    throttle.failed(FDFA * 200_000, "203.0.113.7")
    assert throttle.tracked <= 3
    assert all(len(key[1]) < 5000 for key in throttle._failures)

    for kind in (Identifiers.email(), Identifiers.username()):
        with pytest.raises(IdentifierError, match="too long"):
            kind.prepare(FDFA * 500_000)


@pytest.mark.parametrize(
    "typed, folded",
    [
        (f"Mi{LONG_S}{LONG_S}i{LONG_S}{LONG_S}ippi", "mississippi"),
        (f"Stra{SHARP_S}e", "strasse"),
        (FULLWIDTH_ANN, "ann"),
        ("  ANN ", "ann"),
    ],
)
def test_canonical_name_folds_unicode_spellings(
    typed: str, folded: str
) -> None:
    assert canonical_name(typed) == folded
