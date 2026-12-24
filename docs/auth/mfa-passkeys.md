# MFA & Passkeys

Protect user accounts with TOTP authenticator apps, single-use recovery codes, and WebAuthn passkeys. All three are managed through `MFA` and `MFARealm`.

For initial `Auth` setup and secret rotation, see [Auth Overview & Quick Start](../batteries/auth.md).

## Multi-factor authentication: one MFA on every Auth

`MFA(auth, ...)` attaches second-factor verification to one `Auth`, typically the web application that checks the code. Background workers or CLI scripts share the same user collection: they cannot prompt for a code, but they must never let an MFA-enrolled user sign in with a password alone.

Give every `Auth` in the same realm the same `MFARealm` object so each process knows where enrollments live:

```python
from beanie.auth import MFA, Auth, MFARealm, Secrets, User

realm = MFARealm.required()  # people may have a second factor
web = Auth(user_model=User, secrets=Secrets(current=SECRET), mfa=realm)
mfa = MFA(web, issuer="Acme")  # only the web app checks the code
worker = Auth(user_model=User, secrets=Secrets(current=SECRET), mfa=realm)
```

- A login through `worker` for a user who has a confirmed factor is refused with `MFANotConfiguredError` and a hint (this account has an MFA factor, but this `Auth` has no MFA configured); a user without a factor logs in as before.
- A realm that has no MFA declares it explicitly: `Auth(..., mfa=MFARealm.disabled())`, and attaching `MFA(...)` to such an `Auth` raises `AuthSetupError`.
- Omitting `mfa=` (or passing `mfa=None`) raises `AuthSetupError` with a hint at construction time.
- `MFARealm.required(factor_model=MyFactor)` uses your custom enrollment model; `MFA(auth, ...)` on that `Auth` uses the same store, and passing a different `factor_model` raises `AuthSetupError`. The store is read at login and never in `init_beanie`: forgetting to include it in `document_models` raises `AuthSetupError` with a hint at the first login.
- When rotating the `Auth` secret, put the former secret in `Secrets(previous=...)` of the `Auth` (see [Secrets and their rotation](../batteries/auth.md#secrets-and-their-rotation)). `MFA(...)` takes no secret of its own.

## TOTP authenticator apps

TOTP works with any standard authenticator app (Google Authenticator, 1Password, Authy, Bitwarden) with no extra dependencies beyond `beanie[auth]`.

### Enrollment and verification

Starting TOTP enrollment with `await mfa.begin_totp(user, password=current_password)` (or `await mfa.begin_totp(user, principal=principal)` for a passwordless account) requires step-up proof on the asking session via `Auth.confirm_presence`, so a stolen or stale session cannot enroll an authenticator app even if the owner signed in elsewhere.

```python
# 1. Start enrollment (returns Enrollment with .secret and .uri for QR code)
enrollment = await mfa.begin_totp(user, password=current_password)
# Show enrollment.uri as a QR code or enrollment.secret for manual entry

# 2. Confirm with the first 6-digit code from the app -> enables MFA & returns recovery codes
recovery_codes = await mfa.confirm_totp(user, code="123456")

# 3. Verify a TOTP or recovery code directly
ok = await mfa.verify(user, code="654321")

# 4. Disable MFA (requires a valid TOTP or recovery code)
await mfa.disable(user, code="654321")
```

During interactive login with `FastAPIAuth` (`POST /login`), a user with an active factor receives `403 {"error": "mfa_required", "pending": "..."}` and completes sign-in via `POST /login/mfa` (or `await mfa.finish(pending, code)` directly). See [FastAPI routes](frameworks.md#the-routes).

## Recovery codes

Confirming TOTP enrollment (`confirm_totp`) or calling `await mfa.new_recovery_codes(user, code=...)` generates a fresh set of single-use recovery codes and replaces any previous set, so a person has exactly one active set.

Two requests for the same person at the same moment cannot both make a set: the first one makes it, and the second is refused with `RecoveryCodesConflictError` (code `recovery_codes_conflict`) and a hint, so the person keeps the codes of the first request. A request after the first one has finished replaces the set as usual.

The refusal comes from a guard per person in the collection `<recovery collection>_guard`. A host that dies in the middle holds the guard only for a lease, 60 seconds by default, counted by the clock of `Auth`; set it with `MFA(auth, issuer="Acme", recovery_lease=timedelta(seconds=30))` (a positive `timedelta`, otherwise `AuthSetupError`). The lease must be longer than the longest regeneration: after it ends the guard can be taken again while the first request still runs, and then both can make a set. The lease is counted by `Auth._now()`, the clock of `Auth`, never by the clock of the database server.

Turning the second factor off or generating new recovery codes also advances the user's `tokens_valid_after` boundary so previously issued JWT access tokens are invalidated.

## Passkeys (WebAuthn)

Passkeys live inside `MFA` and require the optional `auth-passkeys` extra:

```shell
pip install "beanie[auth-passkeys]"
```

Register `PasskeyCredential` and `PasskeyChallenge` in `init_beanie`, and pass `PasskeySettings` to `MFA(...)`:

```python
from beanie.auth import (
    MFA,
    Auth,
    MFARealm,
    PasskeyAuthentication,
    PasskeyChallenge,
    PasskeyChallengeOptions,
    PasskeyCredential,
    PasskeySettings,
    Secrets,
    User,
)
from beanie.exceptions import PasskeyError

auth = Auth(
    user_model=User,
    secrets=Secrets(current=SECRET),
    mfa=MFARealm.required(),
)
mfa = MFA(
    auth,
    issuer="Acme",
    passkeys=PasskeySettings(
        rp_id="example.com",
        origins=("https://example.com",),
    ),
)
```

`rp_id` and `origins` come only from `PasskeySettings` (never from HTTP request headers). Each ceremony uses a single-use, time-bounded challenge stored in `PasskeyChallenge` (`challenge_ttl`, 5 minutes by default), enforces user verification (`require_user_verification=True` by default), and rejects cloned or replayed `sign_count` values with `PasskeyError` (`code="passkey_failed"`) and a hint:

- **Registration:** `begin: PasskeyChallengeOptions = await mfa.passkey_registration_begin(user, password=current_password)` (or `principal=principal` for a passwordless account with a fresh asking session) enforces step-up proof via `Auth.confirm_presence` and returns `{handle, options}` for `navigator.credentials.create()`; `cred: PasskeyCredential = await mfa.passkey_registration_complete(user, handle=begin.handle, response=client_json, name="YubiKey")` verifies and stores the credential.
- **Authentication:** `begin = await mfa.passkey_authentication_begin(user)` starts a second-factor assertion for a known user, or `await mfa.passkey_authentication_begin()` (`user=None`) starts a passwordless discoverable login. `result: PasskeyAuthentication = await mfa.passkey_authentication_complete(handle=begin.handle, response=client_json, user=user)` verifies the signature, updates `sign_count` and `last_used_at`, and returns `(user, credential, amr, user_verified)`. Pass `proof = mfa.proof_from_provider(result.user, result.amr, policy="web")` to `await auth.login(result.user, policy="web", second_factor=proof)`.
- **Management:** `await mfa.passkey_list(user)` lists the user's credentials and `await mfa.passkey_remove(user, credential_id, password=current_password)` (or `principal=principal` for a passwordless account) enforces step-up proof before revoking one, raising `LastSignInMethodError` if removing a passwordless user's only remaining passkey would leave no sign-in method. Registered passkeys survive a password change (`set_password` / `reset_password`) unless explicitly removed with `passkey_remove`. Calling any passkey method without the `auth-passkeys` extra installed raises `MissingDependencyError` with the install hint.
