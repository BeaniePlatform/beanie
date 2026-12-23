# Provider Setup Guides

Step-by-step console setup, environment variables, and runnable Beanie configuration for Google, Google Workspace, GitHub, Microsoft Entra ID, Okta, Auth0, Keycloak, and generic OIDC providers.

For how OAuth2/OIDC works in Beanie — including account linking, group-to-role sync, PKCE cookies, back-channel logout, and the auth error tree — see [SSO & OIDC Overview](sso-oidc.md).

## Provider setup guides

`Auth` requires `secrets` (at least 32 bytes) to sign the short-lived OAuth flow cookie. Client IDs and secrets are always passed explicitly as arguments — Beanie never reads environment variables directly, so you keep one source of truth (for example `pydantic-settings`).

The callback URL you register at each provider is always:

```text
{base_url}/oauth/{provider_name}/callback
```

Choose your provider below for exact console setup, environment variables, and runnable Beanie code:

=== "Google"

    **1. Install**

    ```shell
    pip install "beanie[auth-oauth]"
    ```

    **2. Google Cloud Console setup**

    1. Open **APIs & Services -> Credentials** in Google Cloud Console.
    2. Click **Create Credentials -> OAuth client ID** and choose **Web application**.
    3. Under **Authorized redirect URIs**, add:
       `https://app.example.com/oauth/google/callback`
    4. Copy the **Client ID** and **Client Secret**.

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    GOOGLE_CLIENT_ID="1234567890-abc.apps.googleusercontent.com"
    GOOGLE_CLIENT_SECRET="GOCSPX-..."
    ```

    **4. Beanie configuration**

    ```python
    from fastapi import FastAPI
    from pydantic_settings import BaseSettings

    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import Google
    from beanie.fastapi import add_beanie_error_handlers


    class Settings(BaseSettings):
        auth_secret: str
        google_client_id: str
        google_client_secret: str


    settings = Settings()

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                Google(
                    client_id=settings.google_client_id,
                    client_secret=settings.google_client_secret,
                ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```

=== "Google Workspace"

    Restrict sign-in to one or more Google Workspace domains. Beanie verifies the server-side `hd` claim against `domain` and `allowed_domains` — an e-mail address matching the domain without a verified `hd` claim is refused.

    **1. Install**

    ```shell
    pip install "beanie[auth-google]"
    ```

    **2. Google Cloud Console setup**

    1. Set the OAuth consent screen user type to **Internal** (or configure it for your Workspace domains).
    2. Create a **Web application** OAuth client ID.
    3. Under **Authorized redirect URIs**, add:
       `https://app.example.com/oauth/google-workspace/callback`
    4. Copy the **Client ID** and **Client Secret**.

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    GOOGLE_CLIENT_ID="1234567890-abc.apps.googleusercontent.com"
    GOOGLE_CLIENT_SECRET="GOCSPX-..."
    ```

    **4. Beanie configuration**

    ```python
    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import GoogleWorkspace

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                GoogleWorkspace(
                    domain="example.com",
                    allowed_domains={"example.org"},  # optional extra domains
                    client_id=settings.google_client_id,
                    client_secret=settings.google_client_secret,
                ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```

=== "GitHub"

    GitHub is an OAuth 2.0 provider (not OIDC). `GitHub` requests `("read:user", "user:email")` by default and identifies users by their stable numeric GitHub user ID, reading only the primary verified e-mail from `/user/emails`.

    **1. Install**

    ```shell
    pip install "beanie[auth-oauth]"
    ```

    **2. GitHub Developer Settings setup**

    1. Open **Settings -> Developer settings -> OAuth Apps -> New OAuth App** (in your personal account or organization).
    2. Set **Authorization callback URL** to:
       `https://app.example.com/oauth/github/callback`
    3. Copy the **Client ID** and generate a **Client Secret**.

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    GITHUB_CLIENT_ID="Ov23li..."
    GITHUB_CLIENT_SECRET="..."
    ```

    **4. Beanie configuration**

    ```python
    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import GitHub

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                GitHub(
                    client_id=settings.github_client_id,
                    client_secret=settings.github_client_secret,
                ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```

=== "Microsoft Entra ID"

    `Entra` accepts either a single `tenant` (tenant GUID or domain such as `contoso.onmicrosoft.com`) or multi-tenant mode (`tenant="common"`, the default) with an explicit `allowed_tenants` allow-list. Every ID token's `tid` claim and issuer are verified against the allowed tenant IDs.

    **1. Install**

    ```shell
    pip install "beanie[auth-entra]"
    ```

    **2. Microsoft Entra admin center setup**

    1. Open **App registrations -> New registration**.
    2. Under **Redirect URI**, select **Web** and enter:
       `https://app.example.com/oauth/entra/callback`
    3. Under **Certificates & secrets**, create a new client secret and copy its **Value**.
    4. Copy the **Application (client) ID** and **Directory (tenant) ID** (or tenant domain).

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    ENTRA_TENANT="contoso.onmicrosoft.com"
    ENTRA_CLIENT_ID="00000000-0000-0000-0000-000000000000"
    ENTRA_CLIENT_SECRET="..."
    ```

    **4. Beanie configuration**

    ```python
    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import Entra

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                # Single-tenant:
                Entra(
                    tenant=settings.entra_tenant,
                    client_id=settings.entra_client_id,
                    client_secret=settings.entra_client_secret,
                ),
                # Or multi-tenant with explicit allow-list:
                # Entra(
                #     client_id=settings.entra_client_id,
                #     client_secret=settings.entra_client_secret,
                #     allowed_tenants=["contoso.onmicrosoft.com", "fabrikam.onmicrosoft.com"],
                # ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```

    Note: `msal` performs the authorization code exchange using its own HTTP client (so Beanie's custom `transport` and 30-second/1 MB limits apply to discovery and JWKS fetches, not the `msal` exchange). Because `msal` does not verify ID token signatures, Beanie verifies the signature, `tid`, issuer, and SHA-256 nonce itself.

=== "Okta"

    `Okta` targets the organization authorization server (`https://{domain}`) and validates ID tokens with `okta-jwt-verifier` plus Beanie's nonce, issuer, and audience checks.

    **1. Install**

    ```shell
    pip install "beanie[auth-okta]"
    ```

    **2. Okta Admin Console setup**

    1. Open **Applications -> Applications -> Create App Integration**.
    2. Select **OIDC - OpenID Connect** and **Web Application**.
    3. Under **Sign-in redirect URIs**, add:
       `https://app.example.com/oauth/okta/callback`
    4. Assign users or groups to the application and copy the **Okta domain**, **Client ID**, and **Client Secret**.

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    OKTA_DOMAIN="dev-123.okta.com"
    OKTA_CLIENT_ID="0oa..."
    OKTA_CLIENT_SECRET="..."
    ```

    **4. Beanie configuration**

    ```python
    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import Okta

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                Okta(
                    domain=settings.okta_domain,
                    client_id=settings.okta_client_id,
                    client_secret=settings.okta_client_secret,
                ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```

=== "Auth0"

    `Auth0` validates ID tokens with `auth0-python` and automatically handles Auth0's trailing-slash issuer (`https://{domain}/`).

    **1. Install**

    ```shell
    pip install "beanie[auth-auth0]"
    ```

    **2. Auth0 Dashboard setup**

    1. Open **Applications -> Applications -> Create Application** and select **Regular Web Applications**.
    2. Under **Settings -> Allowed Callback URLs**, add:
       `https://app.example.com/oauth/auth0/callback`
    3. Save changes and copy the **Domain**, **Client ID**, and **Client Secret**.

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    AUTH0_DOMAIN="tenant.eu.auth0.com"
    AUTH0_CLIENT_ID="..."
    AUTH0_CLIENT_SECRET="..."
    ```

    **4. Beanie configuration**

    ```python
    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import Auth0

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                Auth0(
                    domain=settings.auth0_domain,
                    client_id=settings.auth0_client_id,
                    client_secret=settings.auth0_client_secret,
                ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```

=== "Keycloak"

    `Keycloak` builds the realm discovery URL and issuer (`{url}/realms/{realm}`) and verifies ID tokens directly with Beanie's built-in OIDC verifier using the realm's JWKS.

    **1. Install**

    ```shell
    pip install "beanie[auth-keycloak]"
    ```

    **2. Keycloak Admin Console setup**

    1. Select your realm (e.g. `staff`) and open **Clients -> Create client**.
    2. Choose **OpenID Connect**, enable **Client authentication** (confidential client), and enable **Standard flow**.
    3. Under **Valid redirect URIs**, add:
       `https://app.example.com/oauth/keycloak/callback`
    4. Open the **Credentials** tab and copy the **Client secret**.

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    KEYCLOAK_URL="https://sso.example.com"
    KEYCLOAK_REALM="staff"
    KEYCLOAK_CLIENT_ID="beanie-app"
    KEYCLOAK_CLIENT_SECRET="..."
    ```

    **4. Beanie configuration**

    ```python
    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import Keycloak

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                Keycloak(
                    url=settings.keycloak_url,
                    realm=settings.keycloak_realm,
                    client_id=settings.keycloak_client_id,
                    client_secret=settings.keycloak_client_secret,
                ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```

=== "Generic OIDC"

    Use `OIDC` for any OpenID Connect provider (Authentik, Zitadel, Dex, Amazon Cognito, Ping Identity, OneLogin, etc.) or when you need `group_roles`, `groups_claim`, `keep_last_administrator`, or `assurance` options.

    **1. Install**

    ```shell
    pip install "beanie[auth-oauth]"
    ```

    **2. Provider setup**

    1. Create a confidential OIDC / Authorization Code client at your identity provider.
    2. Register the callback URL using the provider `name` you choose (for example `authentik`):
       `https://app.example.com/oauth/authentik/callback`
    3. Locate the provider's OpenID discovery URL ending in `/.well-known/openid-configuration`.

    **3. Environment variables**

    ```bash
    AUTH_SECRET="replace-with-at-least-32-random-bytes"
    OIDC_DISCOVERY_URL="https://sso.example.com/application/o/my-app/.well-known/openid-configuration"
    OIDC_CLIENT_ID="..."
    OIDC_CLIENT_SECRET="..."
    ```

    **4. Beanie configuration**

    ```python
    from beanie.auth import (
        Auth,
        LinkPolicy,
        MFARealm,
        Secrets,
        SocialSettings,
        User,
    )
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.auth.oauth import OIDC

    auth = Auth(
        user_model=User,
        secrets=Secrets(current=settings.auth_secret),
        social=SocialSettings(
            authenticators=[
                OIDC(
                    "authentik",
                    discovery_url=settings.oidc_discovery_url,
                    client_id=settings.oidc_client_id,
                    client_secret=settings.oidc_client_secret,
                ),
            ],
            link_policy=LinkPolicy(create=True),
        ),
        mfa=MFARealm.disabled(),
    )

    fa = FastAPIAuth(auth)
    app.include_router(fa.oauth_router(base_url="https://app.example.com"))
    ```


## Back-channel logout: provider setup

- **Keycloak.** In the OIDC client's logout settings, turn off **Front channel logout** and set **Backchannel logout URL** to Beanie's back-channel URL. Enable **Backchannel logout session required** to include the session ID in the logout token. [Keycloak Server Administration Guide](https://www.keycloak.org/docs/latest/server_admin/index.html)
- **Auth0.** On an Enterprise plan, open the application settings and set **Back-Channel Logout URI** to Beanie's back-channel URL. Use an HTTPS address reachable from the Auth0 tenant. Check `backchannel_logout_supported` in the tenant's OIDC discovery document. [Auth0 back-channel logout setup](https://auth0.com/docs/authenticate/login/logout/back-channel-logout/configure-back-channel-logout)
- **Microsoft Entra ID.** Microsoft's single sign-out setup sends a browser `GET` to the front-channel logout URL. Use a front-channel handler for that flow. [Microsoft Entra single sign-out](https://learn.microsoft.com/en-us/entra/identity-platform/v2-protocols-oidc#single-sign-out)
- **Okta.** Okta Identity Engine documents browser-based front-channel logout. Okta's server-to-server Universal Logout depends on the application integration. Confirm that yours sends an OIDC `logout_token` form POST before registering Beanie's back-channel URL. [Okta front-channel logout](https://support.okta.com/help/s/article/how-to-enable-front-channel-single-logout-feature?language=en_US), [Okta Universal Logout FAQ](https://support.okta.com/help/s/article/frequently-asked-questions-on-identity-threat-protection-with-okta-ai?language=en_US)
- **Google.** Google uses RISC for account security notifications. [Google Cross-Account Protection](https://developers.google.com/identity/protocols/risc)

Verify delivery with your provider and check that the login ID token and logout token carry the same `sid` before relying on single-session logout.

## Check it with the real providers

Before shipping, run the login flow once end-to-end against each real provider:

1. Put the client id and the secret into your settings (never commit them).
2. Start the app on the registered address, open `/oauth/google/login` (or your provider route) and finish the login.
3. Verify that a user and a linked account were created, that the `beanie_oauth` cookie is cleared afterwards, and that a second login finds the same user.
4. Press cancel at the provider once and confirm the redirect to `?error=cancelled`.
