"""
The MFA setting of a realm: one object that every `Auth` of the realm gets
(a web app, a worker, a script). It says either that the realm has no MFA
(`MFARealm.disabled()`) or which store holds the enrollments
(`MFARealm.required()`), so a process that cannot check a code still knows
that a person has a second factor and refuses the login of that person.
Only the web app installs a verifier, `MFA(auth, ...)`. The store is read
at login, never in `init_beanie`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.database_context import Database, default_database
from beanie.exceptions import AuthSetupError, CollectionNotInitializedError

if TYPE_CHECKING:
    from beanie import Document


class MFARealm:
    """
    The MFA setting of a realm, the same object for every `Auth` of it.

    ```python
    realm = MFARealm.required()  # people may have a second factor
    web = Auth(..., mfa=realm)  # and checks the code: MFA(web, issuer="Acme")
    worker = Auth(..., mfa=realm)  # cannot check it: refuses these people
    plain = Auth(..., mfa=MFARealm.disabled())  # a realm without MFA
    ```
    """

    __slots__ = ("_factor_model",)

    def __init__(self, factor_model: type[Document] | None = None) -> None:
        self._factor_model = factor_model

    @classmethod
    def disabled(cls) -> MFARealm:
        """A realm without MFA: no login asks for a second factor."""
        return cls(None)

    @classmethod
    def required(cls, factor_model: type[Document] | None = None) -> MFARealm:
        """
        A realm where people may have a second factor. `factor_model` is the
        store of the enrollments (the default `Factor`), put it in
        `init_beanie` in every process that logs people in.
        """
        if factor_model is None:
            from beanie.auth._mfa import Factor

            factor_model = Factor
        return cls(factor_model)

    @property
    def is_disabled(self) -> bool:
        return self._factor_model is None

    @property
    def factor_model(self) -> type[Document] | None:
        """The store of the enrollments, None for a disabled realm."""
        return self._factor_model

    def __repr__(self) -> str:
        if self._factor_model is None:
            return "MFARealm.disabled()"
        return f"MFARealm.required({self._factor_model.__name__})"

    async def enrolled(
        self, user: Any, *, database: AsyncDatabase[Any] | None = None
    ) -> bool:
        """Does the person have a confirmed second factor in the store?"""
        model = self._factor_model
        if model is None:
            return False
        try:
            target = (
                database
                if database is not None
                else cast("AsyncDatabase[Any]", default_database(model))
            )
            with Database(target):
                found = await model.find_one(
                    {"user_id": user.id, "confirmed_at": {"$ne": None}}
                )
        except CollectionNotInitializedError as error:
            raise AuthSetupError(
                f"the store {model.__name__} of the MFA realm cannot be read",
                hint=(
                    f"Put {model.__name__} in document_models of init_beanie "
                    "in every process that logs people in, or pass "
                    "MFARealm.disabled() for a realm without MFA."
                ),
            ) from error
        return found is not None
