"""Feature tests for BEANI-2345 stage 2: one person record (`Principal`) and one evaluator (`Effective`)."""

from __future__ import annotations

import asyncio
from http.cookies import SimpleCookie
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase
from starlette.requests import Request

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    MFARealm,
    RightsSettings,
    Session,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.exceptions import AccessError, BeanieError
from beanie.fields import Sensitive
from beanie.notebook._guard import RightsProfile
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, SessionSettings
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._common import who_of
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.admin._notebook_rights import rights_profile_for
from beanie.platform.admin._panel_sessions import PanelSessions
from beanie.platform.admin._principal import principal_of
from beanie.platform.admin._security import Guard, KeyAuth
from beanie.platform.admin._sessions import SessionAuth
from beanie.platform.admin.embedded import CallableAuth, resolver_from_auth
from tests.support.admin import (
    EMBEDDED_SECRET,
    KEY,
    SERVER_SECRET,
    UNIT_PANEL_COOKIE,
    UNIT_SESSION_COOKIE,
    UNIT_TAG,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PANEL_SID_COOKIE = UNIT_PANEL_COOKIE
SERVICE_COLLECTION = "_beanie_admin"
PASSWORD = "a long enough password"

ANALYSTS = AccessRole(
    name="analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("orders"),),
    rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
    notebook_login="analysts",
)
NON_SENSITIVE_ANALYSTS = AccessRole(
    name="non_sensitive_analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    exclude=(Prefix("audit"),),
    rights={Right.READ, Right.QUERY, Right.EXPORT, Right.NOTEBOOK},
    notebook_login="analysts",
)
FINANCE = AccessRole(
    name="finance",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("salaries"),),
    rights={Right.READ, Right.EDIT},
)


class HostUser(User):
    display_name: str = ""


class HostIdentifier(Identifier):
    pass


class HostToken(Token):
    pass


class OrderEntry(Document):
    total: int

    class Settings:
        name = "orders"


class SalaryRecord(Document):
    employee: str
    amount: Sensitive[int]

    class Settings:
        name = "salaries"


def _http_scope(
    path: str = "/",
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    return {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": "",
        "scheme": "http",
        "query_string": b"",
        "headers": raw_headers,
    }


async def _run_guard(
    guard: Guard,
    *,
    method: str = "GET",
    path: str = "/",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, list[str]], bytes, dict[str, Any] | None]:
    captured_scope: dict[str, Any] | None = None
    status = 0
    response_headers: dict[str, list[str]] = {}
    body_parts: list[bytes] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        nonlocal captured_scope
        captured_scope = dict(scope)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    guard.app = inner

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        await asyncio.sleep(0)
        if message["type"] == "http.response.start":
            status = message["status"]
            for name, value in message.get("headers", []):
                response_headers.setdefault(
                    name.decode("latin-1").lower(), []
                ).append(value.decode("latin-1"))
        elif message["type"] == "http.response.body":
            body_parts.append(message.get("body", b""))

    req_headers = {"host": "localhost", **(headers or {})}
    await guard(
        _http_scope(path, method=method, headers=req_headers), receive, send
    )
    return status, response_headers, b"".join(body_parts), captured_scope


def _cookie_value(set_cookie_header: str, name: str) -> str:
    jar: SimpleCookie = SimpleCookie()
    jar.load(set_cookie_header)
    return jar[name].value


async def test_same_person_through_session_token_host_and_local_owner_gives_equal_principal(
    scratch_db: AsyncDatabase[Any],
) -> None:
    accounts = Accounts(scratch_db, SERVICE_COLLECTION)
    await accounts._start()
    await accounts.create_role(ANALYSTS)
    created = await accounts.create_user(
        "ann", [ANALYSTS.name], password=PASSWORD
    )
    session_secret = await accounts.sign_in("ann", PASSWORD)
    assert session_secret is not None

    token_limit = TokenLimit(
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=(Name("orders"),),
    )
    token_secret, _ = await accounts.create_token(
        "ann",
        "laptop",
        mode=token_limit.mode,
        rights=token_limit.rights,
        collections=token_limit.collections,
    )

    async def get_accounts() -> Accounts:
        await asyncio.sleep(0)
        return accounts

    # 1. Server session path
    session_auth = SessionAuth(
        get_accounts, SERVER_SECRET, secure=False, tag=UNIT_TAG
    )
    session_scope = _http_scope(
        headers={"cookie": f"{UNIT_SESSION_COOKIE}={session_secret}"}
    )
    from_session = await session_auth.identify(
        session_scope, {"cookie": f"{UNIT_SESSION_COOKIE}={session_secret}"}
    )
    assert isinstance(from_session, Principal)
    assert from_session.name == "ann"
    assert from_session.user_id == created.id

    # 2. Embedded host path via resolver_from_auth (session cookie)
    host_auth = Auth(
        user_model=accounts._models.user,
        identifier_model=accounts._models.identifier,
        token_model=accounts._models.token,
        identifiers=[Identifiers.username()],
        rights=RightsSettings(roles=[ANALYSTS]),
        tokens=TokenSettings(
            policies={
                "api": Bearer(ttl=None),
                "web": Session(),
            },
            prefixes={"api": token_secret[:3]},
        ),
        mfa=MFARealm.disabled(),
    )
    host_resolver = resolver_from_auth(
        host_auth, name_of=lambda user: user.name
    )
    session_cookie_name = host_auth.cookie_name
    host_session_request = Request(
        _http_scope(
            headers={"cookie": f"{session_cookie_name}={session_secret}"}
        )
    )
    from_host = await host_resolver(host_session_request)
    assert isinstance(from_host, Principal)
    assert from_session == from_host
    assert hash(from_session) == hash(from_host)
    assert from_session.holds(Right.READ, "orders") is True
    assert from_session.holds(Right.EDIT, "orders") is False
    assert from_session.holds(Right.NOTEBOOK) is True

    # 3. Token path (MCP find_token vs embedded host bearer token)
    from_token = await accounts.find_token(token_secret)
    assert isinstance(from_token, Principal)
    host_token_request = Request(
        _http_scope(headers={"authorization": f"Bearer {token_secret}"})
    )
    from_host_token = await host_resolver(host_token_request)
    assert isinstance(from_host_token, Principal)
    assert from_token == from_host_token
    assert hash(from_token) == hash(from_host_token)
    assert from_token != from_session
    assert from_token.holds(Right.READ, "orders") is True
    assert from_token.holds(Right.NOTEBOOK) is False

    # 4. Local owner path (KeyAuth vs Principal.owner)
    key_auth = KeyAuth(KEY)
    key_scope = _http_scope(headers={"cookie": f"beanie_admin_0={KEY}"})
    from_local = await key_auth.identify(
        key_scope, {"cookie": f"beanie_admin_0={KEY}"}
    )
    assert isinstance(from_local, Principal)
    assert from_local == Principal.owner(source="mcp")
    assert hash(from_local) == hash(Principal.owner(source="mcp"))
    assert from_local.local is True
    assert from_local.administrator is True
    assert from_local.holds(Right.MANAGE_USERS) is True


async def test_embedded_host_returns_principal_and_guard_sets_csrf_and_renew_scope_keys(
    scratch_db: AsyncDatabase[Any],
) -> None:
    sessions = PanelSessions(scratch_db, SERVICE_COLLECTION, SessionSettings())

    async def get_sessions() -> PanelSessions:
        await asyncio.sleep(0)
        return sessions

    def resolve(request: Request) -> Principal | None:
        who = request.headers.get("x-site-user")
        if who == "ann":
            return Principal(name="ann", user_id="ann", roles=(ANALYSTS,))
        if who == "site-ann":
            return Principal(
                name="ann", user_id="ann", roles=(ANALYSTS,), session="site-42"
            )
        return None

    auth = CallableAuth(resolve, EMBEDDED_SECRET, get_sessions, tag=UNIT_TAG)
    guard = Guard(None, auth, limits=NotebookLimits())

    # First browser request: Principal in scope, CSRF and renew cookie in scope keys
    status, headers, _, scope = await _run_guard(
        guard, headers={"x-site-user": "ann"}
    )
    assert status == 200
    assert scope is not None
    principal = scope.get("beanie_principal")
    assert isinstance(principal, Principal)
    assert principal == Principal(name="ann", user_id="ann", roles=(ANALYSTS,))
    assert principal_of(Request(scope)) == principal

    csrf = scope.get("beanie_csrf_token")
    assert isinstance(csrf, str)
    assert len(csrf) > 0
    renew = scope.get("beanie_renew")
    assert isinstance(renew, str)
    assert f"{PANEL_SID_COOKIE}=" in renew
    assert any(
        f"{PANEL_SID_COOKIE}=" in line
        for line in headers.get("set-cookie", [])
    )

    # Second request with the panel cookie: no renew cookie, same CSRF
    sid = _cookie_value(renew, PANEL_SID_COOKIE)
    status2, headers2, _, scope2 = await _run_guard(
        guard,
        headers={
            "x-site-user": "ann",
            "cookie": f"{PANEL_SID_COOKIE}={sid}",
        },
    )
    assert status2 == 200
    assert scope2 is not None
    assert scope2.get("beanie_renew") is None
    assert "set-cookie" not in headers2
    assert scope2.get("beanie_csrf_token") == csrf

    # POST without CSRF is refused; POST with scope's CSRF succeeds
    bad_post, _, bad_body, _ = await _run_guard(
        guard,
        method="POST",
        headers={
            "x-site-user": "ann",
            "origin": "http://localhost",
            "cookie": f"{PANEL_SID_COOKIE}={sid}",
        },
    )
    assert bad_post == 403
    assert b"CSRF token is missing or wrong" in bad_body

    ok_post, _, _, _ = await _run_guard(
        guard,
        method="POST",
        headers={
            "x-site-user": "ann",
            "origin": "http://localhost",
            "cookie": f"{PANEL_SID_COOKIE}={sid}",
            "x-csrf-token": csrf,
        },
    )
    assert ok_post == 200

    # Host-managed session: no panel cookie, derived session key, deterministic CSRF
    s_status, s_headers, _, s_scope = await _run_guard(
        guard, headers={"x-site-user": "site-ann"}
    )
    assert s_status == 200
    assert s_scope is not None
    assert s_scope.get("beanie_renew") is None
    assert "set-cookie" not in s_headers
    site_csrf = s_scope.get("beanie_csrf_token")
    assert isinstance(site_csrf, str)
    assert site_csrf
    assert "site-42" not in site_csrf
    who_name, state_key = who_of(Request(s_scope))
    assert who_name == "ann"
    assert state_key
    assert state_key != "site-42"
    assert state_key != site_csrf

    # Session is not part of who the person is, and repr hides the session secret
    with_session = Principal(
        name="ann", user_id="ann", roles=(ANALYSTS,), session="site-42"
    )
    without_session = Principal(name="ann", user_id="ann", roles=(ANALYSTS,))
    assert with_session == without_session
    assert hash(with_session) == hash(without_session)
    assert "site-42" not in repr(with_session)

    # Blank name or blank session is refused with a BeanieError and hint
    with pytest.raises(BeanieError, match="not empty") as bad_name:
        Principal(name="   ", user_id="   ", roles=(ANALYSTS,))
    assert "name" in bad_name.value.beanie_hint.lower()

    with pytest.raises(BeanieError, match="not empty") as bad_session:
        Principal(name="ann", user_id="ann", roles=(ANALYSTS,), session="")
    assert "session" in bad_session.value.beanie_hint.lower()

    # Bearer API client: no session cookie, no CSRF required
    api_status, api_headers, _, api_scope = await _run_guard(
        guard,
        method="POST",
        headers={
            "x-site-user": "ann",
            "origin": "http://localhost",
            "authorization": "Bearer client-token",
        },
    )
    assert api_status == 200
    assert api_scope is not None
    assert api_scope.get("beanie_renew") is None
    assert not api_scope.get("beanie_csrf_token")
    assert "set-cookie" not in api_headers

    # Unauthenticated request (resolver returns None) refuses with 401 and ends panel session
    before_rows = [
        row
        async for row in scratch_db[
            f"{SERVICE_COLLECTION}_panel_sessions"
        ].find({})
    ]
    assert len(before_rows) == 1
    gone_status, gone_headers, gone_body, gone_scope = await _run_guard(
        guard,
        headers={"cookie": f"{PANEL_SID_COOKIE}={sid}"},
    )
    assert gone_status == 401
    assert b"you are not logged in" in gone_body
    assert gone_scope is None
    assert any(
        f"{PANEL_SID_COOKIE}=" in line and "max-age=0" in line.lower()
        for line in gone_headers.get("set-cookie", [])
    )
    after_rows = [
        row
        async for row in scratch_db[
            f"{SERVICE_COLLECTION}_panel_sessions"
        ].find({})
    ]
    assert after_rows == []


async def test_session_and_key_guards_set_principal_and_csrf_scope_keys(
    scratch_db: AsyncDatabase[Any],
) -> None:
    # Missing principal raises AccessError with specific hint
    with pytest.raises(AccessError, match="no principal") as caught:
        principal_of(Request(_http_scope()))
    assert "guard" in caught.value.beanie_hint.lower()

    # KeyAuth through Guard
    key_guard = Guard(None, KeyAuth(KEY), limits=NotebookLimits())
    k_status, _, _, k_scope = await _run_guard(
        key_guard, headers={"cookie": f"beanie_admin_0={KEY}"}
    )
    assert k_status == 200
    assert k_scope is not None
    assert k_scope.get("beanie_principal") == Principal.owner()
    k_csrf = k_scope.get("beanie_csrf_token")
    assert isinstance(k_csrf, str)
    assert len(k_csrf) > 0
    assert k_scope.get("beanie_renew") is None
    assert principal_of(Request(k_scope)) == Principal.owner()

    k_bad, _, k_body, _ = await _run_guard(
        key_guard,
        method="POST",
        headers={
            "origin": "http://localhost",
            "cookie": f"beanie_admin_0={KEY}",
        },
    )
    assert k_bad == 403
    assert b"CSRF token is missing or wrong" in k_body

    k_ok, _, _, _ = await _run_guard(
        key_guard,
        method="POST",
        headers={
            "origin": "http://localhost",
            "cookie": f"beanie_admin_0={KEY}",
            "x-csrf-token": k_csrf,
        },
    )
    assert k_ok == 200

    # SessionAuth through Guard
    accounts = Accounts(scratch_db, SERVICE_COLLECTION)
    await accounts._start()
    await accounts.create_role(ANALYSTS)
    await accounts.create_user("ann", [ANALYSTS.name], password=PASSWORD)
    secret = await accounts.sign_in("ann", PASSWORD)
    assert secret is not None

    async def get_accounts() -> Accounts:
        await asyncio.sleep(0)
        return accounts

    session_guard = Guard(
        None,
        SessionAuth(get_accounts, SERVER_SECRET, secure=False, tag=UNIT_TAG),
        limits=NotebookLimits(),
    )
    s_status, _, _, s_scope = await _run_guard(
        session_guard, headers={"cookie": f"{UNIT_SESSION_COOKIE}={secret}"}
    )
    assert s_status == 200
    assert s_scope is not None
    s_principal = s_scope.get("beanie_principal")
    assert isinstance(s_principal, Principal)
    assert s_principal.name == "ann"
    assert s_principal.roles == (ANALYSTS,)
    s_csrf = s_scope.get("beanie_csrf_token")
    assert isinstance(s_csrf, str)
    assert len(s_csrf) > 0
    assert s_scope.get("beanie_renew") is None


async def test_rights_decision_reuses_single_effective_across_policy_and_notebook() -> (
    None
):
    async with init(OrderEntry, SalaryRecord) as throwaway:
        db = throwaway.database
        await db["orders"].insert_one({"total": 10})
        await db["salaries"].insert_one({"employee": "ann", "amount": 5})
        await db["audit_log"].insert_one({"event": "login"})

        accounts = Accounts(db, SERVICE_COLLECTION)
        await accounts._start()
        await accounts.create_role(NON_SENSITIVE_ANALYSTS)
        await accounts.create_role(FINANCE)
        ann = await accounts.create_user(
            "ann",
            [NON_SENSITIVE_ANALYSTS.name, FINANCE.name],
            password=PASSWORD,
        )

        state = AdminState(
            AdminConfig(
                mode=Mode.FULL, run=RunMode.SERVER, secret=SERVER_SECRET
            ),
            uri=None,
            database_name=db.name,
            database=db,
        )
        state.models = ModelCatalog.build([OrderEntry, SalaryRecord], None)
        non_sensitive = state.non_sensitive()
        assert "orders" in non_sensitive
        assert "salaries" not in non_sensitive

        principal = Principal.of(
            "ann",
            [NON_SENSITIVE_ANALYSTS, FINANCE],
            non_sensitive=non_sensitive,
        )
        policy = state._policy(principal)
        # Single evaluator: Policy reuses Principal.effective directly, no second merge
        assert policy.person is principal.effective

        # Policy and Principal agree on every collection
        assert policy.rights_of("orders") == frozenset(
            {Right.READ, Right.QUERY, Right.EXPORT}
        )
        assert policy.rights_of("salaries") == frozenset(
            {Right.READ, Right.EDIT}
        )
        assert policy.rights_of("audit_log") == frozenset()
        assert principal.holds(Right.EDIT, "salaries") is True
        assert principal.holds(Right.DELETE, "salaries") is False
        assert principal.holds(Right.READ, "audit_log") is False

        # Real HTTP requests build Principal without ModelCatalog (non_sensitive=frozenset());
        # state._policy must still apply state.non_sensitive() for Collections.NON_SENSITIVE.
        from_guard = Principal.of("ann", [NON_SENSITIVE_ANALYSTS, FINANCE])
        assert from_guard.non_sensitive == frozenset()
        guard_policy = state._policy(from_guard)
        assert guard_policy.rights_of("orders") == frozenset(
            {Right.READ, Right.QUERY, Right.EXPORT}
        )
        assert guard_policy.rights_of("salaries") == frozenset(
            {Right.READ, Right.EDIT}
        )
        assert guard_policy.rights_of("audit_log") == frozenset()

        ns_only_policy = state._policy(
            Principal.of("bob", [NON_SENSITIVE_ANALYSTS])
        )
        assert ns_only_policy.rights_of("orders") == frozenset(
            {Right.READ, Right.QUERY, Right.EXPORT}
        )
        assert ns_only_policy.rights_of("salaries") == frozenset()
        assert ns_only_policy.rights_of("audit_log") == frozenset()

        # AdminState.ensure isolates cached DataService between full and token-limited Principals
        full_req = Request({**_http_scope(), "beanie_principal": from_guard})
        limited_principal = Principal.of(
            "ann",
            [NON_SENSITIVE_ANALYSTS, FINANCE],
            limit=TokenLimit(
                mode=Mode.READ_ONLY,
                rights={Right.READ},
                collections=(Name("orders"),),
            ),
        )
        limited_req = Request(
            {**_http_scope(), "beanie_principal": limited_principal}
        )
        full_service = await state.ensure(full_req)
        limited_service = await state.ensure(limited_req)
        assert full_service is not None
        assert limited_service is not None
        assert full_service is not limited_service
        assert full_service.policy.rights_of("salaries") == frozenset(
            {Right.READ, Right.EDIT}
        )
        assert limited_service.policy.rights_of("salaries") == frozenset()
        assert limited_service.policy.rights_of("orders") == frozenset(
            {Right.READ}
        )

        # Notebook rights profile uses the same Principal / Effective path
        produce = rights_profile_for(state, RunMode.SERVER)
        profile = RightsProfile.model_validate_json(await produce(str(ann.id)))
        assert profile.held["orders"] == frozenset(
            {Right.READ, Right.QUERY, Right.EXPORT}
        )
        assert profile.held["salaries"] == frozenset({Right.READ, Right.EDIT})
        assert "audit_log" not in profile.held
        assert profile.sensitive["orders"] is False
        assert profile.sensitive["salaries"] is True


async def test_resolver_from_auth_returns_principal_for_administrator_and_token_limit() -> (
    None
):
    async with init(HostUser, HostIdentifier, HostToken):
        auth = Auth(
            user_model=HostUser,
            identifier_model=HostIdentifier,
            token_model=HostToken,
            identifiers=[Identifiers.email()],
            rights=RightsSettings(roles=[ANALYSTS]),
            tokens=TokenSettings(policies={"api": Bearer()}),
            mfa=MFARealm.disabled(),
        )
        boss = await auth.register(
            identifiers={"email": "boss@example.com"},
            password=PASSWORD,
            roles=[ADMINISTRATOR.name],
            display_name="Boss",
        )
        full_issued = await auth.login(boss, policy="api")
        limit = TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ},
            collections=(Name("orders"),),
        )
        narrow_secret = await auth.create_token(
            boss,
            mode=limit.mode,
            rights=limit.rights,
            collections=limit.collections,
            policy="api",
        )

        resolver = resolver_from_auth(auth, name_of=lambda u: u.display_name)

        assert await resolver(Request(_http_scope())) is None

        full_principal = await resolver(
            Request(
                _http_scope(
                    headers={"authorization": f"Bearer {full_issued.token}"}
                )
            )
        )
        assert isinstance(full_principal, Principal)
        assert full_principal.name == "Boss"
        assert full_principal.user_id == str(boss.id)
        assert full_principal.administrator is True
        assert full_principal.holds(Right.MANAGE_USERS) is True

        narrow_principal = await resolver(
            Request(
                _http_scope(
                    headers={"authorization": f"Bearer {narrow_secret}"}
                )
            )
        )
        assert isinstance(narrow_principal, Principal)
        assert narrow_principal.name == "Boss"
        assert narrow_principal.user_id == str(boss.id)
        assert narrow_principal.limit == limit
        assert narrow_principal.administrator is False
        assert narrow_principal.holds(Right.READ, "orders") is True
        assert narrow_principal.holds(Right.EDIT, "orders") is False
        assert narrow_principal.holds(Right.MANAGE_USERS) is False

        # Inactive user gets no access from resolver_from_auth
        ann = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=[ANALYSTS.name],
            display_name="Ann",
        )
        ann_issued = await auth.login(ann, policy="api")
        ann_req = Request(
            _http_scope(
                headers={"authorization": f"Bearer {ann_issued.token}"}
            )
        )
        active_ann = await resolver(ann_req)
        assert isinstance(active_ann, Principal)
        assert active_ann.holds(Right.READ, "orders") is True

        ann.is_active = False
        await ann.save()
        assert await resolver(ann_req) is None

        # Custom authorizer hook is_administrator(found) grants ADMINISTRATOR
        class _HostAuthorizer:
            def __init__(self, admin_id: str) -> None:
                self._admin_id = admin_id
                self.roles = {"analysts": ANALYSTS}

            def is_administrator(self, subject: Any) -> bool:
                target = getattr(subject, "user", subject)
                return str(target.id) == self._admin_id

            def can(self, principal: Any, right: Any) -> bool:
                return self.is_administrator(principal)

        custom_auth = Auth(
            user_model=HostUser,
            identifier_model=HostIdentifier,
            token_model=HostToken,
            identifiers=[Identifiers.email()],
            authorizer=_HostAuthorizer(str(boss.id)),
            tokens=TokenSettings(policies={"api": Bearer()}),
            mfa=MFARealm.disabled(),
        )
        custom_user = await custom_auth.register(
            identifiers={"email": "boss-custom@example.com"},
            password=PASSWORD,
            roles=[],
            display_name="CustomBoss",
        )
        custom_auth.authorizer._admin_id = str(custom_user.id)
        custom_issued = await custom_auth.login(custom_user, policy="api")
        custom_resolver = resolver_from_auth(
            custom_auth, name_of=lambda u: u.display_name
        )
        custom_principal = await custom_resolver(
            Request(
                _http_scope(
                    headers={"authorization": f"Bearer {custom_issued.token}"}
                )
            )
        )
        assert isinstance(custom_principal, Principal)
        assert custom_principal.administrator is True
        assert ADMINISTRATOR in custom_principal.roles


async def test_principal_of_rejects_local_owner_in_server_mode_and_binds_non_sensitive() -> (
    None
):
    from types import SimpleNamespace

    async with init(OrderEntry, SalaryRecord) as throwaway:
        db = throwaway.database
        state = AdminState(
            AdminConfig(
                mode=Mode.FULL, run=RunMode.SERVER, secret=SERVER_SECRET
            ),
            uri=None,
            database_name=db.name,
            database=db,
        )
        state.models = ModelCatalog.build([OrderEntry, SalaryRecord], None)
        app = SimpleNamespace(
            state=SimpleNamespace(run=RunMode.SERVER, admin=state)
        )

        with pytest.raises(AccessError, match="local mode") as caught:
            principal_of(
                Request(
                    {
                        **_http_scope(),
                        "app": app,
                        "beanie_principal": Principal.owner(),
                    }
                )
            )
        assert "local mode" in caught.value.beanie_hint

        unbound = Principal.of("ann", [NON_SENSITIVE_ANALYSTS])
        assert unbound.non_sensitive == frozenset()
        bound = principal_of(
            Request(
                {
                    **_http_scope(),
                    "app": app,
                    "beanie_principal": unbound,
                }
            )
        )
        assert "orders" in bound.non_sensitive
        assert "salaries" not in bound.non_sensitive


async def test_account_pages_role_guards_logout_and_approvals_badge(
    scratch_db: AsyncDatabase[Any],
) -> None:
    from beanie.platform.admin._account_pages import AccountPages
    from beanie.platform.admin._app import PageRenderer

    accounts = Accounts(scratch_db, SERVICE_COLLECTION)
    await accounts._start(indexes=True)
    await accounts.create_role(ANALYSTS)
    approver_role = AccessRole(
        name="approver",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.APPROVE_ACCOUNTS},
    )
    await accounts.create_role(approver_role)

    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        service_collection=SERVICE_COLLECTION,
    )
    state = AdminState(
        config=config, database_name=scratch_db.name, database=scratch_db
    )
    ended: list[str] = []

    class _Notebooks:
        async def end_session(self, owner: str) -> None:
            await asyncio.sleep(0)
            ended.append(owner)

    state.notebooks = _Notebooks()
    auth = SessionAuth(
        state.accounts, SERVER_SECRET, secure=False, tag=UNIT_TAG
    )
    render = PageRenderer(state, config, auth, "server")
    pages = AccountPages(state, render, auth)

    def _req(
        principal: Principal,
        *,
        method: str = "GET",
        path: str = "/admin/roles",
        body: bytes = b"",
    ) -> Request:
        async def receive() -> dict[str, Any]:
            await asyncio.sleep(0)
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(
            {
                **_http_scope(
                    path,
                    method=method,
                    headers={
                        "content-type": "application/x-www-form-urlencoded"
                    },
                ),
                "beanie_principal": principal,
            },
            receive=receive,
        )

    plain = Principal(name="ann", user_id="ann", roles=(ANALYSTS,))
    boss = Principal(name="root", user_id="root", roles=(ADMINISTRATOR,))
    approver = Principal(name="mod", user_id="mod", roles=(approver_role,))

    # Non-admin refused on roles / add_role / delete_role
    assert (await pages.roles(_req(plain))).status_code == 403
    assert (
        await pages.add_role(_req(plain, method="POST"))
    ).status_code == 403
    assert (
        await pages.delete_role(_req(plain, method="POST"))
    ).status_code == 403

    # Admin allowed on roles / add_role / delete_role
    assert (await pages.roles(_req(boss))).status_code == 200
    assert (
        await pages.add_role(_req(boss, method="POST", body=b"name="))
    ).status_code == 400
    assert (
        await pages.delete_role(
            _req(boss, method="POST", body=b"name=missing")
        )
    ).status_code == 400

    # Logout closes notebook session for the principal
    out = await pages.logout(_req(plain, method="POST", path="/logout"))
    assert out.status_code == 303
    assert ended == ["ann"]

    # Server page render counts waiting approvals when principal holds APPROVE_ACCOUNTS
    rendered = await render(
        _req(approver, path="/"), "error.html", heading="x", message="y"
    )
    assert rendered.status_code == 200
