"""Users, login, tokens and permissions for the end users of an application."""

from beanie.auth._backends import (
    Backend,
    BasicStrategy,
    BasicTransport,
    BearerTransport,
    CookieTransport,
    Credential,
    HeaderTransport,
    JWTStrategy,
    RequestInfo,
    SessionStrategy,
    Strategy,
    TokenStrategy,
    Transport,
)
from beanie.auth._browser import BrowserSettings
from beanie.auth._core import Auth
from beanie.auth._core._sessions import AuthSessions
from beanie.auth._identifiers import IdentifierKind, Identifiers
from beanie.auth._importing import (
    ImportedUser,
    ImportReport,
    ImportRowFailure,
    fastapi_users_records,
    import_users,
)
from beanie.auth._jwt import JWTConfig
from beanie.auth._mfa import MFA, Enrollment, Factor, RecoveryCode
from beanie.auth._mfa_realm import MFARealm
from beanie.auth._models import (
    Identifier,
    RevokedJWT,
    SocialAccount,
    StoredRole,
    UsedLogoutToken,
    User,
)
from beanie.auth._passkeys import (
    PasskeyAuthentication,
    PasskeyChallenge,
    PasskeyChallengeOptions,
    PasskeyCredential,
    PasskeySettings,
)
from beanie.auth._passwords import PasswordHasher, Verification
from beanie.auth._permissions import (
    ADMINISTRATOR,
    Authorizer,
    Role,
    RoleBased,
)
from beanie.auth._result import AuthResult, Identified, IdentifyReason
from beanie.auth._right_names import Authority, RightRegistry
from beanie.auth._secrets import Secrets
from beanie.auth._settings import (
    Hooks,
    LinkSettings,
    RightsSettings,
    SocialSettings,
    TokenSettings,
)
from beanie.auth._signed import LinkPayload, Signer
from beanie.auth._social import (
    Authenticator,
    LinkPolicy,
    ProviderIdentity,
    RoleSync,
)
from beanie.auth._throttle import (
    AttemptAllowed,
    AttemptDeferred,
    LoginThrottle,
    MongoThrottle,
    Throttle,
)
from beanie.auth._token_limit import TokenLimit
from beanie.auth._tokens import (
    AccessRefresh,
    Bearer,
    Issued,
    LoginRefused,
    RefreshRetry,
    Session,
    Token,
)

__all__ = [
    "ADMINISTRATOR",
    "Authority",
    "TokenLimit",
    "AccessRefresh",
    "Backend",
    "BasicStrategy",
    "BasicTransport",
    "BearerTransport",
    "BrowserSettings",
    "CookieTransport",
    "Credential",
    "HeaderTransport",
    "RequestInfo",
    "SessionStrategy",
    "Strategy",
    "TokenStrategy",
    "Transport",
    "Auth",
    "AuthSessions",
    "Authenticator",
    "Authorizer",
    "Enrollment",
    "Factor",
    "Bearer",
    "Identified",
    "Identifier",
    "IdentifyReason",
    "IdentifierKind",
    "ImportReport",
    "ImportRowFailure",
    "ImportedUser",
    "Identifiers",
    "Issued",
    "JWTConfig",
    "MFA",
    "MFARealm",
    "JWTStrategy",
    "LinkPayload",
    "LinkPolicy",
    "AttemptAllowed",
    "AttemptDeferred",
    "LoginRefused",
    "LoginThrottle",
    "MongoThrottle",
    "Throttle",
    "PasswordHasher",
    "PasskeyAuthentication",
    "PasskeyChallenge",
    "PasskeyChallengeOptions",
    "PasskeyCredential",
    "PasskeySettings",
    "AuthResult",
    "ProviderIdentity",
    "RecoveryCode",
    "RefreshRetry",
    "Role",
    "RoleSync",
    "RoleBased",
    "Secrets",
    "Hooks",
    "LinkSettings",
    "RightsSettings",
    "SocialSettings",
    "TokenSettings",
    "Session",
    "Signer",
    "RevokedJWT",
    "RightRegistry",
    "UsedLogoutToken",
    "SocialAccount",
    "StoredRole",
    "Token",
    "User",
    "Verification",
    "fastapi_users_records",
    "import_users",
]


# The public package owns the names defined in its private submodules.
BrowserSettings.__module__ = __name__
LoginRefused.__module__ = __name__
PasskeyAuthentication.__module__ = __name__
PasskeyChallenge.__module__ = __name__
PasskeyChallengeOptions.__module__ = __name__
PasskeyCredential.__module__ = __name__
PasskeySettings.__module__ = __name__
