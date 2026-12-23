"""
The second step of a login with an authenticator app.

Internal: the public names, routes, and adapter presentation are not yet
finalized. What is settled here is what is safe:

- One place decides: `Auth.login` refuses a person with a confirmed factor
  unless the second factor was proved (the right code at the second step, or a
  provider with an explicit `Assurance(factors=2)` rule for an already-linked
  account). The password route, a login with a
  provider, a magic link, a reset of the password and HTTP Basic all end there
  or in `BasicStrategy`, so none of them is a way around.
- The secret of an app is stored sealed (AES-256-GCM), with a key made from the
  `secret` of `Auth` (and the older secrets, for a rotation), bound to the
  user and the kind of factor. It is shown once, at the enrollment.
- Starting an enrollment asks for the password again (or a very recent login,
  for a person who has no password), so a stolen session cannot put its own
  app on the account.
- An enrollment asks for a code before it counts. A code works once, with one
  atomic write. Wrong codes are counted by address and ALSO for the person
  whatever the address, with a hard limit that does not depend on where the
  tries come from.
- Recovery codes are random (80 bits), stored as an HMAC with a key from the
  secret, work once, and are replaced in one operation.
- A login that waits for the code is a signed value for five minutes that is
  neither a session nor a token. What the second step gives is a proof that
  works once, for one minute.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Generic, TypeVar

from pydantic import Field
from pymongo import IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie import Document
from beanie._odm.database_context import Database
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._time import as_utc, utcnow
from beanie.auth import _totp
from beanie.auth._amr import factors
from beanie.auth._core import _services
from beanie.auth._models import User, UserId, bson_user_id
from beanie.auth._passkeys import (
    PASSKEY_FACTOR_KIND,
    PasskeyAuthentication,
    PasskeyChallengeOptions,
    PasskeyCredential,
    PasskeySettings,
    _PasskeyService,
)
from beanie.auth._result import AuthResult
from beanie.auth._seal import SecretSealer
from beanie.exceptions import (
    AuthSetupError,
    MFAStateError,
    RecoveryCodesConflictError,
    TooManyAttemptsError,
    WrongCodeError,
)
from beanie.operators import In

UserT = TypeVar("UserT", bound=User)

KIND = "totp"
PURPOSE = "mfa-login"
PROOF = "mfa-proof"
PENDING_TTL = timedelta(minutes=5)
PROOF_TTL = timedelta(minutes=1)
RECOVERY_CODES = 10
RECOVERY_LEASE = timedelta(seconds=60)  # a regeneration that died frees itself
RECOVERY_LENGTH = 16  # about 80 bits with this alphabet
RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no i, l, o, 0, 1
WRONG_CODE_HINT = (
    "Use the current code of the authenticator app, or a recovery code."
)
NO_ENROLLMENT = "there is no enrollment to confirm: begin one first"
NO_ENROLLMENT_HINT = "Begin an enrollment with begin_totp, then confirm."
# the hard limit of wrong codes for a person, whatever the address
HOUR_LIMIT = 10
HOUR = timedelta(hours=1)
LOCK = timedelta(minutes=15)
DAY_LIMIT = 100
DAY = timedelta(hours=24)
KEPT_FAILURES = 100
KEPT_PROOFS = 50  # proofs live a minute: this many marks are enough


class Factor(Document):
    """The second factor of a user: the sealed secret of an authenticator app."""

    user_id: UserId
    kind: str = KIND
    sealed: str = Field(repr=False)
    confirmed_at: datetime | None = None
    last_step: int | None = None
    # the wrong codes of the person (the newest hundred) and the lock
    failures: list[datetime] = Field(default_factory=list, repr=False)
    locked_until: datetime | None = None
    # the marks of the proofs that were used (the newest ones): a proof works
    # once, whatever the clock says
    used_proofs: list[str] = Field(default_factory=list, repr=False)
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "auth_factors"
        indexes = [
            IndexModel(
                [("user_id", 1), ("kind", 1)],
                name="user_kind_unique",
                unique=True,
            )
        ]


class RecoveryCode(Document):
    """A code of recovery, stored as an HMAC. It works once."""

    user_id: UserId
    code_hash: str = Field(repr=False)
    batch: str = ""  # which set of codes it belongs to
    used_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "auth_recovery_codes"
        indexes = [
            IndexModel(
                [("user_id", 1), ("code_hash", 1)],
                name="user_code_unique",
                unique=True,
            )
        ]


@dataclass(frozen=True, slots=True)
class Enrollment:
    """What a person needs to add the app: shown once, never again."""

    secret: str
    uri: str

    def __repr__(self) -> str:
        return "Enrollment(secret=<hidden>, uri=<hidden>)"


def _normal_recovery(typed: object) -> str | None:
    if not isinstance(typed, str):
        return None
    text = typed.lower().replace(" ", "").replace("-", "")
    if len(text) != RECOVERY_LENGTH or not set(text) <= set(RECOVERY_ALPHABET):
        return None
    return text


def _new_recovery_code() -> str:
    text = "".join(
        secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LENGTH)
    )
    return "-".join(text[i : i + 4] for i in range(0, RECOVERY_LENGTH, 4))


class MFA(Generic[UserT]):
    """
    The second step with an authenticator app, for the users of one `Auth`
    (which needs `secret=`). Keeps its rows in `factor_model` and
    `recovery_model` (put them in `init_beanie`). Making it puts the gate on
    `Auth.login`: from then on a person with a confirmed factor gets no login
    without the proof.

    The older secrets of `Auth(secrets=Secrets(previous=...))` are for a
    rotation: what was sealed with them is still read, and sealed again with
    the current one at the next right code.
    """

    def __init__(
        self,
        auth: Any,
        *,
        issuer: str,
        factor_model: type[Factor] = Factor,
        recovery_model: type[RecoveryCode] = RecoveryCode,
        recovery_lease: timedelta = RECOVERY_LEASE,
        database: AsyncDatabase[Any] | None = None,
        passkeys: PasskeySettings | None = None,
    ) -> None:
        if database is not None and not isinstance(database, AsyncDatabase):
            raise AuthSetupError(
                f"database= must be a PyMongo AsyncDatabase, not "
                f"{type(database).__name__}",
                hint=(
                    "Pass a PyMongo AsyncDatabase (for example client['mydb']), "
                    "or omit database= to use the pinned database of Auth."
                ),
            )
        self._database: AsyncDatabase[Any] | None = database
        if recovery_lease <= timedelta(0):
            raise AuthSetupError(
                "recovery_lease must be a positive length of time",
                hint="Write recovery_lease=timedelta(seconds=60).",
            )
        if not issuer:
            raise AuthSetupError(
                "the issuer is the name the app shows for this site: "
                "MFA(auth, issuer='Acme')",
                hint="Give the name of your site that the authenticator app "
                "shows next to the code, for example issuer='Acme'.",
            )
        if not auth.can_sign:
            raise AuthSetupError(
                "the second step seals what it keeps with the secret of "
                "Auth: Auth(secrets=Secrets(current=...)) with at least 32 bytes",
                hint="Give Auth a Secrets, and put an older secret in "
                "Secrets(previous=...) for a rotation.",
            )
        realm = auth.mfa_realm
        if realm.is_disabled:
            raise AuthSetupError(
                "this Auth has the MFA realm disabled, so it cannot check a "
                "code",
                hint=(
                    "The realm is disabled with MFARealm.disabled(): pass "
                    "MFARealm.required() to Auth(mfa=...) for a realm with "
                    "MFA."
                ),
            )
        elif factor_model is Factor:
            store = realm.factor_model or Factor
            if not issubclass(store, Factor):
                raise AuthSetupError(
                    f"the store of the MFA realm, {store.__name__}, is not "
                    "a Factor",
                    hint=(
                        "Give MFARealm.required(factor_model=...) a class "
                        "that extends beanie.auth.Factor, or leave it "
                        "out for the default."
                    ),
                )
            factor_model = store
        elif factor_model is not realm.factor_model:
            raise AuthSetupError(
                "the factor_model of MFA is not the store of the MFA realm",
                hint=(
                    "Name the store once, in MFARealm.required(factor_model), "
                    "and leave factor_model out of MFA(...)."
                ),
            )
        self.auth = auth
        self.issuer = issuer
        self.factor_model = factor_model
        self.recovery_model = recovery_model
        self.recovery_lease = recovery_lease
        secrets_of = _services.secrets_of(auth)
        # a key for sealing and one for the recovery codes, from each secret:
        # the current one seals, every one opens
        self._sealer = SecretSealer.from_secrets(secrets_of, "mfa.seal")
        self._recovery_keys = list(secrets_of.derive_all("mfa.recovery"))
        if passkeys is not None and not isinstance(passkeys, PasskeySettings):
            raise AuthSetupError(
                f"passkeys= must be a PasskeySettings, not "
                f"{type(passkeys).__name__}",
                hint=(
                    "Pass PasskeySettings(rp_id=..., origins=[...]) or omit "
                    "passkeys=."
                ),
            )
        self._passkeys: _PasskeyService[UserT] | None = (
            _PasskeyService(self, passkeys) if passkeys is not None else None
        )
        _services.set_second_factor(auth, self)  # the gate on Auth.login

    # -- sealing -----------------------------------------------------------------

    def _aad(self, user: Any) -> bytes:
        return f"{user.id}:{KIND}".encode()

    def _seal(self, user: Any, secret: str) -> str:
        return self._sealer.seal(secret, aad=self._aad(user))

    def _unseal(self, user: Any, text: str) -> tuple[str, bool] | None:
        """The secret, and whether it was sealed with an older key."""
        return self._sealer.unseal(text, aad=self._aad(user))

    @staticmethod
    def _hash(code: str, key: bytes) -> str:
        return hmac.new(key, code.encode(), hashlib.sha256).hexdigest()

    # -- what is kept ------------------------------------------------------------

    def _pinned_database(self) -> AsyncDatabase[Any]:
        if self._database is not None:
            return self._database
        return _services.pinned_database(self.auth)

    def _in_database(self) -> Database:
        return Database(self._pinned_database())

    async def _factor(self, user: Any) -> Factor | None:
        with self._in_database():
            return await self.factor_model.find_one(
                {"user_id": user.id, "kind": KIND}
            )

    async def is_enrolled(self, user: Any) -> bool:
        """Whether the person has a confirmed factor: only then the login asks
        for a code."""
        with self._in_database():
            found = await self.factor_model.find_one(
                {"user_id": user.id, "confirmed_at": {"$ne": None}}
            )
        if found is not None:
            return True
        if self._passkeys is not None:
            return await self._passkeys.has_credentials(user)
        return False

    async def required(self, user: Any) -> bool:
        """What the gate of `Auth.login` asks: is a second factor needed."""
        return await self.is_enrolled(user)

    @staticmethod
    def _key_of(user: Any) -> str:
        return f"mfa:{user.id}"

    async def _guard(
        self, user: Any, found: Factor | None, address: str | None
    ) -> None:
        now = _services.now(self.auth)
        if found is not None and found.locked_until is not None:
            ends = as_utc(found.locked_until)
            if ends > now:
                raise TooManyAttemptsError((ends - now).total_seconds())
        # the check and the count are one step: parallel tries cannot pass
        await self.auth.attempts_reserve(self._key_of(user), address)

    @wrap_driver_errors
    async def _wrong(
        self, user: Any, found: Factor | None, address: str | None
    ) -> None:
        # the try was counted by `_guard`; finish custom throttle accounting
        await _services.after_wrong_attempt(self.auth, address)
        if found is None:
            return
        now = _services.now(self.auth)
        collection = self.factor_model.get_pymongo_collection(
            self._pinned_database()
        )
        after = await collection.find_one_and_update(
            {"_id": found.id},
            {
                "$push": {
                    "failures": {"$each": [now], "$slice": -KEPT_FAILURES}
                }
            },
            return_document=True,
        )
        if after is None:
            return
        times = [as_utc(t) for t in after.get("failures", [])]
        last_hour = sum(1 for t in times if now - t <= HOUR)
        last_day = sum(1 for t in times if now - t <= DAY)
        lock = None
        if last_day >= DAY_LIMIT:
            lock = DAY
        elif last_hour >= HOUR_LIMIT:
            lock = LOCK
        if lock is not None:
            await collection.update_one(
                {"_id": found.id}, {"$set": {"locked_until": now + lock}}
            )

    async def _right(self, user: Any, address: str | None = None) -> None:
        await _services.ask(
            self.auth, self.auth.throttle.succeeded(self._key_of(user))
        )
        await _services.release_address(self.auth, address)

    # -- enrolling ---------------------------------------------------------------

    async def _step_up(
        self,
        user: Any,
        password: str | None,
        principal: AuthResult[Any] | None = None,
    ) -> None:
        """Confirm presence via the shared `Auth.confirm_presence` step-up
        check: password for password accounts, or a recent login on the asking
        session (`principal`) for passwordless accounts."""
        await self.auth.confirm_presence(user, password, principal=principal)

    async def begin_totp(
        self,
        user: Any,
        *,
        password: str | None = None,
        principal: AuthResult[Any] | None = None,
    ) -> Enrollment:
        """A new secret for the app. It counts only after `confirm_totp`."""
        await self._step_up(user, password, principal)
        found = await self._factor(user)
        if found is not None and found.confirmed_at is not None:
            raise MFAStateError(
                "this person already has an authenticator app: turn it off "
                "first, with a code",
                hint="Turn the app off with a code, then begin again.",
            )
        secret = _totp.new_secret()
        sealed = self._seal(user, secret)
        with self._in_database():
            if found is None:
                try:
                    await self.factor_model(
                        user_id=user.id, sealed=sealed
                    ).insert()
                except DuplicateKeyError as error:
                    raise MFAStateError(
                        "an enrollment of this person is being made right now: "
                        "try again",
                        hint="Wait a moment and try again.",
                    ) from error
            else:
                collection = self.factor_model.get_pymongo_collection(
                    self._pinned_database()
                )
                done = await collection.update_one(
                    {
                        "_id": found.id,
                        "confirmed_at": None,
                        "sealed": found.sealed,
                    },
                    {"$set": {"sealed": sealed}},
                )
                if done.modified_count != 1:
                    latest = await self._factor(user)
                    if latest is not None and latest.confirmed_at is not None:
                        raise MFAStateError(
                            "this person already has an authenticator app: "
                            "turn it off first, with a code",
                            hint="Turn the app off with a code, then begin again.",
                        )
                    raise MFAStateError(
                        "an enrollment of this person is being made right now: "
                        "try again",
                        hint="Wait a moment and try again.",
                    )
        account = await self._account_name(user)
        return Enrollment(
            secret=secret,
            uri=_totp.otpauth_uri(secret, account, self.issuer),
        )

    @wrap_driver_errors
    async def confirm_totp(
        self, user: Any, code: str, *, address: str | None = None
    ) -> list[str]:
        """
        The first right code turns the factor on, and gives the recovery
        codes, once. A wrong code is counted.
        """
        found = await self._factor(user)
        if found is None or found.confirmed_at is not None:
            raise MFAStateError(
                NO_ENROLLMENT,
                hint=NO_ENROLLMENT_HINT,
            )
        await self._guard(user, found, address)
        opened = self._unseal(user, found.sealed)
        step = (
            _totp.check(opened[0], code, _services.now(self.auth))
            if opened
            else None
        )
        if step is None:
            await self._wrong(user, found, address)
            raise WrongCodeError(
                "the code is not right",
                hint=WRONG_CODE_HINT,
            )
        # only one of two requests that confirm together can win
        collection = self.factor_model.get_pymongo_collection(
            self._pinned_database()
        )
        done = await collection.update_one(
            {
                "_id": found.id,
                "confirmed_at": None,
                "sealed": found.sealed,
            },
            {
                "$set": {
                    "confirmed_at": _services.now(self.auth),
                    "last_step": step,
                }
            },
        )
        if done.modified_count != 1:
            raise MFAStateError(
                NO_ENROLLMENT,
                hint=NO_ENROLLMENT_HINT,
            )
        await self._right(user, address)
        return await self._make_recovery_codes(user)

    # -- checking a code ---------------------------------------------------------

    async def verify(
        self, user: Any, code: str, *, address: str | None = None
    ) -> bool:
        """
        True when `code` is a right code of the app (once) or a recovery code
        (once). A wrong code is counted; a person who is locked gets
        `TooManyAttemptsError`.
        """
        found = await self._factor(user)
        if found is None or found.confirmed_at is None:
            return False
        opened = self._unseal(user, found.sealed)
        if opened is None and _normal_recovery(code) is None:
            return False
        await self._guard(user, found, address)
        if opened is not None and await self._accept_totp(
            user, found, code, opened=opened
        ):
            await self._right(user, address)
            return True
        if await self._accept_recovery(user, code):
            await self._right(user, address)
            return True
        await self._wrong(user, found, address)
        return False

    @wrap_driver_errors
    async def _accept_totp(
        self,
        user: Any,
        found: Factor,
        code: str,
        *,
        opened: tuple[str, bool],
    ) -> bool:
        secret, old_key = opened
        step = _totp.check(
            secret, code, _services.now(self.auth), last_step=found.last_step
        )
        if step is None:
            return False
        # one atomic write: only the request that moves the step forward wins
        collection = self.factor_model.get_pymongo_collection(
            self._pinned_database()
        )
        change: dict[str, Any] = {"last_step": step}
        if old_key:
            change["sealed"] = self._seal(user, secret)  # sealed again
        done = await collection.update_one(
            {
                "_id": found.id,
                "$or": [{"last_step": None}, {"last_step": {"$lt": step}}],
            },
            {"$set": change},
        )
        return done.modified_count == 1

    @wrap_driver_errors
    async def _accept_recovery(self, user: Any, code: str) -> bool:
        text = _normal_recovery(code)
        if text is None:
            return False
        collection = self.recovery_model.get_pymongo_collection(
            self._pinned_database()
        )
        # the hashes of the current key and of the older ones (a rotation)
        hashes = [self._hash(text, key) for key in self._recovery_keys]
        done = await collection.update_one(
            {
                "user_id": bson_user_id(user.id),
                "code_hash": {"$in": hashes},
                "used_at": None,
            },
            {"$set": {"used_at": _services.now(self.auth)}},
        )
        return done.modified_count == 1

    # -- recovery codes ----------------------------------------------------------

    def _guard_collection(self) -> Any:
        recovery = self.recovery_model.get_pymongo_collection(
            self._pinned_database()
        )
        return recovery.database[f"{recovery.name}_guard"]

    async def _begin_regeneration(self, user: Any) -> str:
        """Take the guard of this person before the old sets are read.

        One atomic write that succeeds only when no other regeneration holds
        the guard: the second of two overlapping requests gets a
        `RecoveryCodesConflictError` at once. A host that died keeps the guard
        only until its lease ends.
        """
        now = _services.now(self.auth)
        token = secrets.token_hex(8)
        free = {
            "_id": bson_user_id(user.id),
            "$or": [{"until": None}, {"until": {"$lte": now}}],
        }
        try:
            await self._guard_collection().update_one(
                free,
                {"$set": {"owner": token, "until": now + self.recovery_lease}},
                upsert=True,
            )
        except DuplicateKeyError as error:
            # the guard exists and is held: the upsert of a second document
            # with the same _id is refused
            raise RecoveryCodesConflictError(
                "new recovery codes are being made for this person",
                hint=(
                    "Wait a moment and ask again; the codes of the first "
                    "request are the set."
                ),
            ) from error
        return token

    async def _end_regeneration(self, user: Any, token: str) -> None:
        # a release that fails must not hide the error of the request; the
        # lease frees the guard anyway
        with suppress(PyMongoError):
            await self._guard_collection().update_one(
                {"_id": bson_user_id(user.id), "owner": token},
                {"$set": {"owner": None, "until": None}},
            )

    @wrap_driver_errors
    async def _make_recovery_codes(self, user: Any) -> list[str]:
        """A new set that replaces the old one: the new codes are put in
        first and the old ones are removed after, so the person never has no
        codes. A guard per person lets one request at a time do it; another
        one is refused with `RecoveryCodesConflictError`."""
        token = await self._begin_regeneration(user)
        try:
            return await self._replace_recovery_codes(user)
        finally:
            await self._end_regeneration(user, token)

    async def _replace_recovery_codes(self, user: Any) -> list[str]:
        batch = secrets.token_hex(8)
        db = self._pinned_database()
        # only the sets that were there before this one are removed
        older = await self.recovery_model.get_pymongo_collection(db).distinct(
            "batch", {"user_id": bson_user_id(user.id)}
        )
        codes = [_new_recovery_code() for _ in range(RECOVERY_CODES)]
        with Database(db):
            await self.recovery_model.insert_many(
                [
                    self.recovery_model(
                        user_id=user.id,
                        code_hash=self._hash(
                            _normal_recovery(code) or "",
                            self._recovery_keys[0],
                        ),
                        batch=batch,
                    )
                    for code in codes
                ]
            )
            await self.recovery_model.find(
                self.recovery_model.user_id == user.id,
                In(self.recovery_model.batch, older),
            ).delete()
        return codes

    async def new_recovery_codes(
        self, user: Any, code: str, *, address: str | None = None
    ) -> list[str]:
        """Ten new codes in place of the old ones, for a right code."""
        if not await self.verify(user, code, address=address):
            raise WrongCodeError(
                "the code is not right",
                hint=WRONG_CODE_HINT,
            )
        codes = await self._make_recovery_codes(user)
        await _services.invalidate_jwts(
            self.auth, user
        )  # invalidate JWTs because a factor changed
        return codes

    # -- turning it off ----------------------------------------------------------

    async def disable(
        self, user: Any, code: str, *, address: str | None = None
    ) -> None:
        """Turn the factor off, for a right code (or a recovery code)."""
        if not await self.verify(user, code, address=address):
            raise WrongCodeError(
                "the code is not right",
                hint=WRONG_CODE_HINT,
            )
        with self._in_database():
            await self.factor_model.find(
                {"user_id": user.id, "kind": KIND}
            ).delete()
            await self.recovery_model.find(
                self.recovery_model.user_id == user.id
            ).delete()
        await _services.invalidate_jwts(
            self.auth, user
        )  # invalidate JWTs because a factor was removed

    async def _account_name(self, user: Any) -> str:
        """The name the app shows for the account: an e-mail address or a
        username the person logs in with, else the id."""
        model = self.auth.identifier_model
        with Database(_services.pinned_database(self.auth)):
            rows = await model.find(model.user_id == user.id).to_list()
        for kind in ("email", "username"):
            for row in rows:
                if row.kind == kind and row.value:
                    return str(row.value)
        return str(user.id)

    # -- a login that waits for the code -----------------------------------------

    @staticmethod
    def _credential_stamp(user: Any) -> str:
        """Digest of the user's password hash and `tokens_valid_after` boundary
        so changing the password or invalidating tokens kills in-flight MFA
        pending tokens immediately."""
        pw = (
            user.password_hash.reveal()
            if user.password_hash is not None
            else ""
        )
        tva = user.tokens_valid_after
        tva_part = str(int(as_utc(tva).timestamp())) if tva is not None else ""
        return hashlib.sha256(f"{pw}\x00{tva_part}".encode()).hexdigest()[:32]

    async def challenge(self, user: Any, *, policy: str) -> str:
        """
        What the first step gives: a signed value for five minutes. It is not
        a session or a token. It ends at the next login of the person or any
        password/token invalidation, so it works once.
        """
        if not await self.is_enrolled(user):
            raise MFAStateError(
                "this person is not enrolled",
                hint="Enroll the person with begin_totp first.",
            )
        return self.auth.issue_link(
            user,
            PURPOSE,
            ttl=PENDING_TTL,
            bind="last_login",
            data={"policy": policy, "cs": self._credential_stamp(user)},
        )

    def _proof_for(self, user: Any, policy: str) -> str:
        # the proof names the policy of the login it was made for (R-4)
        return self.auth.issue_link(
            user,
            PROOF,
            ttl=PROOF_TTL,
            bind="last_login",
            data={"policy": policy, "n": secrets.token_hex(8)},
        )

    async def finish(
        self, pending: str, code: str, *, address: str | None = None
    ) -> tuple[Any, str, str] | None:
        """
        The user, the policy and the proof when the pending login is valid and
        the code is right, else None. The caller then makes the login
        (`auth.login(user, policy=..., second_factor=proof)`). The proof works
        once and for one minute.
        """
        read = await self.auth.read_link(pending, PURPOSE)
        if read is None:
            return None
        user, data = read
        policy = data.get("policy")
        stamp = data.get("cs")
        if (
            not isinstance(policy, str)
            or not isinstance(stamp, str)
            or not hmac.compare_digest(stamp, self._credential_stamp(user))
        ):
            return None
        if not await self.verify(user, code, address=address):
            return None
        return user, policy, self._proof_for(user, policy)

    # -- the gate of Auth.login ---------------------------------------------------

    async def accepts(self, user: Any, proof: object, policy: str) -> bool:
        """Whether `proof` is a proof of the second factor of this person,
        made for a login with this policy."""
        if not isinstance(proof, str):
            return False
        read = await self.auth.read_link(proof, PROOF)
        if read is None:
            return False
        proof_user, data = read
        mark = data.get("n")
        if (
            proof_user.id != user.id
            or data.get("policy") != policy
            or not isinstance(mark, str)
        ):
            return False
        return await self._use_proof(user, mark)

    @wrap_driver_errors
    async def _use_proof(self, user: Any, mark: str) -> bool:
        """Take the mark of a proof, once: of two requests with the same proof
        only one wins. The mark is taken before the login is made, so a login
        that fails after the gate has used the proof up (it fails closed)."""
        found = await self._factor(user)
        if found is None or found.confirmed_at is None:
            with self._in_database():
                found = await self.factor_model.find_one(
                    {
                        "user_id": user.id,
                        "kind": PASSKEY_FACTOR_KIND,
                        "confirmed_at": {"$ne": None},
                    }
                )
        if found is None:
            return False
        collection = self.factor_model.get_pymongo_collection(
            self._pinned_database()
        )
        done = await collection.update_one(
            {"_id": found.id, "used_proofs": {"$ne": mark}},
            {
                "$push": {
                    "used_proofs": {"$each": [mark], "$slice": -KEPT_PROOFS}
                }
            },
        )
        return done.modified_count == 1

    def proof_from_provider(
        self, user: Any, amr: Any, policy: str
    ) -> str | None:
        """A proof for a person whose provider showed two factors in its token
        (the second factor was done there), else None."""
        if factors(amr) >= 2:
            return self._proof_for(user, policy)
        return None

    # -- passkeys (WebAuthn) -------------------------------------------------

    def _require_passkeys(self) -> _PasskeyService[UserT]:
        if self._passkeys is None:
            raise AuthSetupError(
                "passkeys are not configured on this MFA instance",
                hint=(
                    "Pass passkeys=PasskeySettings(rp_id=..., origins=[...]) "
                    "to MFA(...)."
                ),
            )
        return self._passkeys

    async def passkey_registration_begin(
        self,
        user: Any,
        *,
        user_display_name: str | None = None,
        password: str | None = None,
        principal: AuthResult[Any] | None = None,
    ) -> PasskeyChallengeOptions:
        """Begin WebAuthn passkey registration for `user` after step-up proof."""
        service = self._require_passkeys()
        await self._step_up(user, password, principal)
        return await service.registration_begin(
            user, user_display_name=user_display_name
        )

    async def passkey_registration_complete(
        self,
        user: Any,
        *,
        handle: str,
        response: Mapping[str, Any] | str,
        name: str = "",
        transports: Sequence[str] | None = None,
    ) -> PasskeyCredential:
        """Complete WebAuthn passkey registration and store the verified credential."""
        return await self._require_passkeys().registration_complete(
            user,
            handle=handle,
            response=response,
            name=name,
            transports=transports,
        )

    async def passkey_authentication_begin(
        self,
        user: Any | None = None,
    ) -> PasskeyChallengeOptions:
        """Begin WebAuthn passkey authentication (2FA with `user`, or passwordless with `user=None`)."""
        return await self._require_passkeys().authentication_begin(user)

    async def passkey_authentication_complete(
        self,
        *,
        handle: str,
        response: Mapping[str, Any] | str,
        user: Any | None = None,
    ) -> PasskeyAuthentication[UserT]:
        """Complete WebAuthn passkey authentication and return the verified user, credential, and AMR."""
        return await self._require_passkeys().authentication_complete(
            handle=handle, response=response, user=user
        )

    async def passkey_list(self, user: Any) -> list[PasskeyCredential]:
        """List registered passkey credentials for `user`."""
        return await self._require_passkeys().list_credentials(user)

    async def passkey_remove(
        self,
        user: Any,
        credential_id: str,
        *,
        password: str | None = None,
        principal: AuthResult[Any] | None = None,
    ) -> bool:
        """Remove a passkey credential owned by `user` after step-up proof. Returns True if removed."""
        service = self._require_passkeys()
        await self._step_up(user, password, principal)
        return await service.remove_credential(user, credential_id)
