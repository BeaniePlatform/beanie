"""
The documents of the auth core. Subclass `User` to add your own fields. To
change a collection name, subclass and set `Settings.name`.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from bson import Binary, ObjectId
from bson.binary import UUID_SUBTYPE
from pydantic import (
    BeforeValidator,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    WrapSerializer,
)
from pymongo import IndexModel

from beanie import Document
from beanie._time import utcnow
from beanie.fields import PydanticObjectId, Sensitive

if TYPE_CHECKING:
    from beanie.auth._permissions import Role
    from beanie.auth._right_names import RightRegistry


def normalize_user_id(value: Any) -> Any:
    """Wrap raw BSON `ObjectId` as `PydanticObjectId` and BSON UUID binary
    (subtype 4) as `UUID`, leaving every other `_id` type untouched."""
    if type(value) is ObjectId:
        return PydanticObjectId(value)
    if (
        isinstance(value, Binary)
        and value.subtype == UUID_SUBTYPE
        and len(value) == 16
    ):
        return UUID(bytes=bytes(value))
    return value


def bson_user_id(user_id: Any) -> Any:
    """Encode a Python `user_id` for direct PyMongo collection filters/writes
    on clients with any `UuidRepresentation`."""
    if isinstance(user_id, UUID):
        return Binary.from_uuid(user_id)
    return user_id


def _serialize_user_id(
    value: Any,
    handler: SerializerFunctionWrapHandler,
    info: SerializationInfo,
) -> Any:
    if isinstance(value, ObjectId) and info.mode == "json":
        return str(value)
    return handler(value)


UserId = Annotated[
    Any,
    BeforeValidator(normalize_user_id),
    WrapSerializer(_serialize_user_id),
]


def user_id_adapter(user_model: type[User]) -> TypeAdapter[Any]:
    """Pydantic `TypeAdapter` for `user_model`'s declared `id` field type."""
    return TypeAdapter(user_model.model_fields["id"].rebuild_annotation())


class User(Document):
    """A person. How they log in is kept beside it, see `Identifier`."""

    is_active: bool = True
    roles: list[str] = Field(default_factory=list)
    # None for a person who only uses a provider such as Google
    password_hash: Sensitive[str] | None = None
    # a JWT access token issued before this moment is not accepted (a change of
    # the password or of a factor moves it; whole seconds, like the `iat` claim)
    tokens_valid_after: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    last_login: datetime | None = None

    class Settings:
        name = "auth_users"


class Identifier(Document):
    """
    One way to say who you are: an e-mail, a username, a phone, ... A user
    can have several. `(kind, value)` is unique.
    """

    user_id: UserId
    kind: str
    value: str
    verified_at: datetime | None = None
    primary: bool = False

    class Settings:
        name = "auth_identifiers"
        indexes = [
            IndexModel(
                [("kind", 1), ("value", 1)],
                name="kind_value_unique",
                unique=True,
            ),
            IndexModel([("user_id", 1)], name="by_user"),
        ]


class StoredRole(Document):
    """
    A role kept in the database, so that an admin can edit it. The rights are
    stored by NAME (the edge); `to_role` turns the names into the members of
    the enums of the `Auth`, and `fields_of` is the way back. A subclass that
    keeps a richer role (`AccessRole`) overrides both.
    """

    name: str
    rights: list[str] = Field(default_factory=list)
    description: str = ""
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "auth_roles"
        indexes = [
            IndexModel([("name", 1)], name="name_unique", unique=True),
        ]

    def to_role(self, registry: RightRegistry) -> Role:
        """The role, or an `AuthSetupError` that names the right no enum of
        the `Auth` has."""
        from beanie.auth._permissions import Role  # the module needs `User`

        return Role(
            name=self.name,
            rights=frozenset(
                registry.member(r, role=self.name) for r in self.rights
            ),
            description=self.description,
        )

    @classmethod
    def fields_of(cls, role: Role) -> dict[str, Any]:
        """The fields to store for a role (without `name`)."""
        return {
            "rights": sorted(right.value for right in role.rights),
            "description": role.description,
        }


class SocialAccount(Document):
    """An account of a provider (Google, GitHub, ...) linked to a user."""

    provider: str
    subject: str
    user_id: UserId
    email: str | None = None
    email_verified: bool = False
    name: str | None = None
    profile: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)
    last_login: datetime | None = None

    class Settings:
        name = "auth_social_accounts"
        indexes = [
            IndexModel(
                [("provider", 1), ("subject", 1)],
                name="provider_subject_unique",
                unique=True,
            ),
            IndexModel([("user_id", 1)], name="by_user"),
        ]


class UsedLogoutToken(Document):
    """
    The `jti` of a back-channel logout token that was already used (OpenID
    Connect Back-Channel Logout 1.0, section 2.6): a token works once. Turn
    the check on with `Auth(social=SocialSettings(logout_jti_model=UsedLogoutToken))`. The row is
    `provider:jti`; a TTL index removes it when the token has ended anyway.
    """

    jti: str
    expires_at: datetime
    used_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "auth_used_logout_tokens"
        indexes = [
            IndexModel([("jti", 1)], name="jti_unique", unique=True),
            IndexModel(
                [("expires_at", 1)], name="expire", expireAfterSeconds=0
            ),
        ]


class RevokedJWT(Document):
    """
    A JWT id on the deny list: the token was revoked before it ended. Turn
    the list on with `Auth(tokens=TokenSettings(jwt_revoked_model=RevokedJWT))`.
    A TTL index removes the row when the token would have ended anyway.

    A row `family:<sid>` ends every JWT of one login (the family of the app
    session, the `sid` claim) with one row: a back-channel logout of a
    provider writes it. It is kept until the last JWT of the family would
    have been refused anyway.
    """

    jti: str
    expires_at: datetime
    revoked_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "auth_revoked_jwts"
        indexes = [
            IndexModel([("jti", 1)], name="jti_unique", unique=True),
            IndexModel(
                [("expires_at", 1)], name="expire", expireAfterSeconds=0
            ),
        ]


class _ProviderFamily(Document):
    """
    Where a provider sign-in went (Q948 B), kept only while the deny list is on
    (`Auth(tokens=TokenSettings(jwt_revoked_model=...))`) and only for the JWT
    access tokens of a login with a provider. The row is the link from the
    provider session (`provider`, `provider_sid`) and the person to the family
    of the app session, kept until the last JWT of that family is no longer
    accepted (`exp` plus the leeway). That is later than the refresh token may
    last, so a back-channel logout can still end the JWTs. `Auth.models` lists
    this document with the deny list; it has no public name.
    """

    family: str
    provider: str
    provider_sid: str | None = None
    user_id: UserId
    expires_at: datetime

    class Settings:
        name = "auth_provider_families"
        indexes = [
            IndexModel([("family", 1)], name="family_unique", unique=True),
            IndexModel(
                [("provider", 1), ("provider_sid", 1)], name="by_provider_sid"
            ),
            IndexModel([("provider", 1), ("user_id", 1)], name="by_person"),
            IndexModel(
                [("expires_at", 1)], name="expire", expireAfterSeconds=0
            ),
        ]
