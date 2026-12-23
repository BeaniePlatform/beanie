"""The `Auth` object: users, identifiers, tokens, links, roles, providers."""

from beanie.auth._core._social import AuthSocial
from beanie.auth._settings import Hook, UserT


class Auth(AuthSocial[UserT]):
    """Users, login, tokens and permissions for the end users of an app."""


__all__ = ["Auth", "Hook", "UserT"]
