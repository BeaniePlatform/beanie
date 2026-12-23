"""User import from fastapi-users and custom sources, rollback, secret redaction, and interruption."""

import base64
import hashlib
from typing import Any

import pytest
from bson import ObjectId
from pydantic import BaseModel, ValidationError
from pymongo.errors import AutoReconnect, PyMongoError

from beanie.actions import Insert, before_event
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Identifier,
    Identifiers,
    ImportedUser,
    ImportRowFailure,
    MFARealm,
    ProviderIdentity,
    SocialAccount,
    SocialSettings,
    Token,
    User,
    fastapi_users_records,
    import_users,
)
from beanie.exceptions import ImportInterruptedError
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"


class Member(User):
    company: str = ""

    class Settings:
        name = "import_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "import_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "import_tokens"
        indexes = Token.Settings.indexes


class MemberSocial(SocialAccount):
    class Settings:
        name = "import_social"
        indexes = SocialAccount.Settings.indexes


class BoomError(RuntimeError):
    pass


class FailingSocial(SocialAccount):
    class Settings:
        name = "import_failing_social"
        indexes = SocialAccount.Settings.indexes

    @before_event(Insert)
    async def fail_insert(self) -> None:
        if self.subject == "boom-subject":
            raise BoomError("the social account could not be written")
        if self.subject == "lost-subject":
            raise AutoReconnect("the connection was lost")


class FailingMember(User):
    company: str = ""

    class Settings:
        name = "import_failing_members"

    @before_event(Insert)
    async def fail_insert(self) -> None:
        raise BoomError("secret-hash-value")


def make_auth(
    *,
    user_model: type[User] = Member,
    social_model: type[SocialAccount] = MemberSocial,
) -> Auth[Any]:
    return Auth(
        user_model=user_model,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        social=SocialSettings(social_model=social_model),
        mfa=MFARealm.disabled(),
    )


def raw_user(**changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "_id": ObjectId(),
        "email": "Ann@Example.com",
        "hashed_password": "",
        "is_active": True,
        "is_superuser": False,
        "is_verified": True,
        "oauth_accounts": [],
    }
    return {**values, **changes}


def django_hash(password: str) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), b"salty", 1000)
    return f"pbkdf2_sha256$1000$salty${base64.b64encode(digest).decode()}"


def argon2_text(*, m: int, t: int, p: int) -> str:
    salt = base64.b64encode(b"0123456789abcdef").decode().rstrip("=")
    digest = base64.b64encode(b"x" * 32).decode().rstrip("=")
    return f"$argon2id$v=19$m={m},t={t},p={p}${salt}${digest}"


# -- ImportRowFailure model and fastapi_users_records adapter ----------------


def test_import_row_failure_is_frozen_keyword_pydantic_model() -> None:
    failure = ImportRowFailure(source_id=1, code="x", message="y")
    assert (failure.source_id, failure.code, failure.message) == (1, "x", "y")
    assert issubclass(ImportRowFailure, BaseModel)
    assert ImportRowFailure.model_config.get("frozen") is True
    assert ImportRowFailure.model_config.get("extra") == "forbid"

    untyped_instance: Any = failure
    with pytest.raises(ValidationError):
        untyped_instance.code = "z"
    untyped_cls: Any = ImportRowFailure
    with pytest.raises(TypeError):
        untyped_cls(1, "x", "y")
    with pytest.raises(ValidationError):
        untyped_cls(source_id=1, code="x", message="y", extra="z")


def test_fastapi_users_records_yields_typed_failures_without_leaking_hashes() -> (
    None
):
    [non_text] = list(fastapi_users_records([raw_user(email=123)]))
    assert isinstance(non_text, ImportRowFailure)
    assert non_text.code == "missing_email"
    assert "not text" in non_text.message

    before = raw_user(email="first@example.test")
    incomplete = raw_user(hashed_password="secret-stored-hash-value")
    del incomplete["email"]
    after = raw_user(email="last@example.test")

    items = list(fastapi_users_records([before, incomplete, after]))
    assert [type(item) for item in items] == [
        ImportedUser,
        ImportRowFailure,
        ImportedUser,
    ]
    failure = items[1]
    assert isinstance(failure, ImportRowFailure)
    assert failure.source_id == incomplete["_id"]
    assert failure.code == "missing_email"
    assert "secret-stored-hash-value" not in repr(failure)
    assert "hashed_password" not in repr(failure)


# -- core import flows -------------------------------------------------------


async def test_import_fastapi_users_keeps_ids_flags_rehashes_password_and_skips_rerun() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        auth = make_auth()
        original = raw_user(
            hashed_password=django_hash(PASSWORD),
            company="Acme",
            oauth_accounts=[
                {
                    "id": ObjectId(),
                    "oauth_name": "google",
                    "access_token": "secret-token",
                    "account_id": "g-1",
                    "account_email": "ann@example.com",
                    "expires_at": None,
                    "refresh_token": None,
                }
            ],
        )
        inactive = raw_user(
            email="bob@example.com",
            is_active=False,
            is_superuser=True,
            is_verified=False,
            company="Beta",
        )
        records = fastapi_users_records(
            [original, inactive],
            fields=lambda doc: {"company": doc["company"]},
        )
        first = await import_users(auth, records)
        assert (first.created, first.skipped, first.failed) == (2, 0, [])

        ann = await Member.get(original["_id"])
        assert ann is not None
        assert ann.is_active is True
        assert ann.company == "Acme"
        ann_id = await MemberIdentifier.find_one({"user_id": ann.id})
        assert ann_id is not None
        assert (ann_id.kind, ann_id.value) == ("email", "ann@example.com")
        assert ann_id.verified_at is not None

        # old password works and is rehashed to beanie_scrypt
        assert await auth.authenticate("ann@example.com", PASSWORD) is not None
        refreshed = await Member.get(original["_id"])
        assert refreshed is not None
        assert refreshed.password_hash is not None
        assert refreshed.password_hash.reveal().startswith("beanie_scrypt$")

        # social account copied without provider tokens
        social = await MemberSocial.find_one()
        assert social is not None
        assert (social.provider, social.subject) == ("google", "g-1")
        assert social.user_id == original["_id"]
        assert social.email == "ann@example.com"
        assert "secret-token" not in social.model_dump_json()

        # flags preserved for inactive/unverified/superuser (mapped to ADMINISTRATOR)
        bob = await Member.get(inactive["_id"])
        assert bob is not None
        assert bob.is_active is False
        assert ADMINISTRATOR.name in bob.roles
        bob_id = await MemberIdentifier.find_one({"user_id": bob.id})
        assert bob_id is not None
        assert bob_id.verified_at is None

        # rerun skips existing rows
        second = await import_users(
            auth, fastapi_users_records([original, inactive])
        )
        assert (second.created, second.skipped, second.failed) == (0, 2, [])
        assert await Member.find_all().count() == 2


async def test_import_argon2_new_ids_and_custom_imported_user() -> None:
    argon2 = pytest.importorskip("argon2")
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        auth = make_auth()
        original = raw_user(
            hashed_password=argon2.PasswordHasher().hash(PASSWORD)
        )
        await import_users(
            auth, fastapi_users_records([original]), keep_ids=False
        )
        user = await Member.find_one()
        assert user is not None
        assert user.id != original["_id"]
        assert await auth.authenticate("ann@example.com", PASSWORD) is not None

        custom = ImportedUser(
            identifiers={"email": "custom@example.com"},
            password_hash=argon2_text(m=65536, t=3, p=4),
            fields={"company": "Custom"},
        )
        report = await import_users(auth, [custom])
        assert (report.created, report.failed) == (1, [])

        # failure-only stream creates nothing
        failure = ImportRowFailure(
            source_id=7, code="bad_row", message="no good"
        )
        fail_report = await import_users(auth, [failure])
        assert (fail_report.created, fail_report.skipped) == (0, 0)
        assert fail_report.failed == [failure]


# -- row failures, unsupported hashes, and continuation ----------------------


@pytest.mark.parametrize(
    "stored",
    [
        argon2_text(m=65536, t=4, p=4),
        argon2_text(m=102400, t=2, p=8),
        "legacy-example$sample-digest",
    ],
    ids=["php-argon2", "django-argon2", "unknown-kind"],
)
async def test_unsupported_password_hash_rejected_and_import_continues(
    stored: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        auth = make_auth()
        unsupported = ImportedUser(
            identifiers={"email": "legacy@example.test"},
            id=ObjectId(),
            password_hash=stored,
        )
        following = ImportedUser(
            identifiers={"email": "following@example.test"}, id=ObjectId()
        )
        report = await import_users(auth, [unsupported, following])
        assert (report.created, report.skipped) == (1, 0)
        [failure] = report.failed
        assert failure.source_id == unsupported.id
        assert failure.code == "unsupported_hash"
        assert any(
            word in failure.message.lower() for word in ("convert", "reset")
        )
        assert stored not in failure.message
        assert stored.rsplit("$", 1)[-1] not in failure.message
        assert await Member.get(unsupported.id) is None
        assert await Member.get(following.id) is not None


async def test_bad_email_missing_email_and_validation_error_continue() -> None:
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        auth = make_auth()
        bad_email = raw_user(email="not an address")
        missing_email = raw_user()
        del missing_email["email"]
        good = raw_user(email="bob@example.com")

        report = await import_users(
            auth, fastapi_users_records([bad_email, missing_email, good])
        )
        assert (report.created, report.skipped) == (1, 0)
        assert [(f.source_id, f.code) for f in report.failed] == [
            (bad_email["_id"], "invalid_identifier"),
            (missing_email["_id"], "missing_email"),
        ]

        # Pydantic validation error names field, never value
        bad_field = ImportedUser(
            identifiers={"email": "a@example.test"},
            id=ObjectId(),
            fields={"company": {"token": "secret-field-value"}},
        )
        val_report = await import_users(auth, [bad_field])
        [failure] = val_report.failed
        assert failure.code == "import_failed"
        assert "company" in failure.message
        assert "secret-field-value" not in failure.message
        assert "secret-field-value" not in repr(failure)


# -- atomic rollback, secret redaction, conflicts, and database interruption -


async def test_provider_conflict_and_social_failure_roll_back_cleanly() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken, FailingSocial):
        auth = make_auth(social_model=FailingSocial)
        existing = ProviderIdentity(
            provider="example-sso", subject="owned-subject-42"
        )
        owner = ImportedUser(
            identifiers={"email": "owner@example.test"},
            id=ObjectId(),
            social=(existing,),
        )
        assert (await import_users(auth, [owner])).created == 1

        new_identity = ProviderIdentity(provider="example-sso", subject="new")
        candidate = ImportedUser(
            identifiers={"email": "new@example.test"},
            id=ObjectId(),
            social=(new_identity, existing),
        )
        conflict = await import_users(auth, [candidate])
        assert (conflict.created, conflict.skipped) == (0, 0)
        [failure] = conflict.failed
        assert failure.source_id == candidate.id
        assert failure.code == "import_failed"
        assert existing.subject in failure.message
        assert await Member.get(candidate.id) is None
        assert (
            await MemberIdentifier.find_one({"user_id": candidate.id}) is None
        )
        assert await FailingSocial.find_one({"user_id": candidate.id}) is None

        corrected = ImportedUser(
            identifiers=candidate.identifiers,
            id=candidate.id,
            social=(new_identity,),
        )
        assert (await import_users(auth, [corrected])).created == 1

        # unexpected error during social insert rolls back user & hides text
        boom_record = ImportedUser(
            identifiers={"email": "boom@example.test"},
            id=ObjectId(),
            social=(
                ProviderIdentity(provider="github", subject="boom-subject"),
            ),
        )
        boom_report = await import_users(auth, [boom_record])
        assert boom_report.created == 0
        [boom_failure] = boom_report.failed
        assert boom_failure.source_id == boom_record.id
        assert "BoomError" in boom_failure.message
        assert (
            "the social account could not be written"
            not in boom_failure.message
        )
        assert await Member.get(boom_record.id) is None
        assert (
            await MemberIdentifier.find_one({"user_id": boom_record.id})
            is None
        )


async def test_user_insert_error_never_leaks_exception_text() -> None:
    async with init(
        FailingMember, MemberIdentifier, MemberToken, MemberSocial
    ):
        auth = make_auth(user_model=FailingMember)
        record = ImportedUser(
            identifiers={"email": "a@example.test"}, id=ObjectId()
        )
        report = await import_users(auth, [record])
        [failure] = report.failed
        assert failure.code == "import_failed"
        assert "BoomError" in failure.message
        assert "secret-hash-value" not in failure.message
        assert "secret-hash-value" not in repr(failure)


async def test_database_failure_interrupts_import_with_partial_report() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken, FailingSocial):
        auth = make_auth(social_model=FailingSocial)
        first = ImportedUser(
            identifiers={"email": "one@example.test"}, id=ObjectId()
        )
        broken = ImportedUser(
            identifiers={"email": "two@example.test"},
            id=ObjectId(),
            social=(
                ProviderIdentity(
                    provider="example-sso", subject="lost-subject"
                ),
            ),
        )
        later = ImportedUser(
            identifiers={"email": "three@example.test"}, id=ObjectId()
        )
        with pytest.raises(ImportInterruptedError) as caught:
            await import_users(auth, [first, broken, later])
        error = caught.value
        assert error.report.created == 1
        assert error.report.failed == []
        assert error.source_id == broken.id
        assert "inspect" in (error.beanie_hint or "").lower()
        assert isinstance(error.__cause__, PyMongoError)
        assert await Member.get(first.id) is not None
        assert await Member.get(later.id) is None


@pytest.mark.parametrize("as_bytes", [False, True], ids=["text", "bytes"])
async def test_kept_id_hex_and_identifier_conflict_detection(
    as_bytes: bool,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        auth = make_auth()
        source_id = ObjectId()
        identifiers = {"email": "ann@example.com"}
        first = await import_users(
            auth, [ImportedUser(identifiers=identifiers, id=source_id)]
        )
        assert (first.created, first.skipped, first.failed) == (1, 0, [])

        source_hex = str(source_id).upper()
        source_id_repr: Any = (
            source_hex.encode("ascii") if as_bytes else source_hex
        )
        repeat = await import_users(
            auth, [ImportedUser(identifiers=identifiers, id=source_id_repr)]
        )
        assert (repeat.created, repeat.skipped, repeat.failed) == (0, 1, [])

        other_id = ObjectId()
        other = await import_users(
            auth,
            [
                ImportedUser(
                    identifiers={"email": "bob@example.com"}, id=other_id
                )
            ],
        )
        assert (other.created, other.skipped, other.failed) == (1, 0, [])

        other_hex = str(other_id).upper()
        other_id_repr: Any = (
            other_hex.encode("ascii") if as_bytes else other_hex
        )
        for conflicting_id, keep_ids in (
            (other_id_repr, True),
            (other_id_repr, False),
            ("not-an-object-id", True),
        ):
            conflict = await import_users(
                auth,
                [ImportedUser(identifiers=identifiers, id=conflicting_id)],
                keep_ids=keep_ids,
            )
            assert (conflict.created, conflict.skipped) == (0, 0)
            [failure] = conflict.failed
            assert failure.source_id == conflicting_id
            assert failure.code == "identifier_taken"
            assert "belongs to another user" in failure.message
        assert await Member.count() == 2
        assert await MemberIdentifier.count() == 2
