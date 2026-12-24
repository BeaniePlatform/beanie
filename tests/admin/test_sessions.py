"""Feature tests for server-mode sessions, secret derivation/rotation, rate limiting, and SessionAuth."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import AutoReconnect

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR, Secrets
from beanie.auth._tokens import hash_secret
from beanie.exceptions import AdminSettingsError, AuthUnavailableError
from beanie.executors._admin_server import AdminSettings, admin_command
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, SessionSettings
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._security import SCOPE_CSRF, SCOPE_RENEW
from beanie.platform.admin._sessions import (
    SessionAuth,
    cookie_header,
    csrf_for,
    login_csrf,
    session_cookie_name,
    session_secret,
)
from beanie.platform.admin.embedded import CallableAuth
from tests.support.admin import (
    SERVER_SECRET,
    UNIT_SESSION_COOKIE,
    UNIT_TAG,
    open_admin_client,
    write_admin_config,
)
from tests.support.admin_flow import sign_in

pytestmark = pytest.mark.feature

OLD_SECRET = "o" * 40
NEW_SECRET = "n" * 40


def _expected_key(secret: str, label: str) -> bytes:
    return hmac.new(
        secret.encode(),
        b"beanie.auth.secrets:" + label.encode(),
        hashlib.sha256,
    ).digest()


def _mac(key: bytes, text: bytes) -> str:
    return hmac.new(key, text, hashlib.sha256).hexdigest()


class _NoStore:
    async def note_notebook(
        self,
        name: str,
        notebook: bool,
        *,
        roles: Any = (),
        limit: Any = None,
    ) -> None:
        return None


def _embedded_for(secret: str | Secrets) -> CallableAuth:
    async def sessions() -> _NoStore:
        return await asyncio.sleep(0, _NoStore())

    return CallableAuth(
        lambda request: Principal(
            name="ann", user_id="ann", session="site-sid"
        ),
        secret,
        sessions,
        tag=UNIT_TAG,
    )


def _getter(accounts: Accounts) -> Callable[[], Any]:
    async def get() -> Accounts:
        await asyncio.sleep(0)
        return accounts

    return get


def _headers(token: str | None = None) -> dict[str, str]:
    """The cookie of a session of a panel that uses secure cookies (every
    test below that signs in does), so the `__Host-` name at the root."""
    name = session_cookie_name(secure=True, path="/", tag=UNIT_TAG)
    return {"cookie": f"{name}={token}"} if token else {}


def _scope(
    path: str = "/", method: str = "GET", root: str = "", query: bytes = b""
) -> dict[str, Any]:
    return {
        "path": root + path,
        "method": method,
        "root_path": root,
        "query_string": query,
    }


def test_secret_derivation_purpose_isolation_and_rotation() -> None:
    secrets = Secrets(current=NEW_SECRET)
    assert secrets.derive("admin.csrf") == _expected_key(
        NEW_SECRET, "admin.csrf"
    )
    assert secrets.derive("admin.login") == _expected_key(
        NEW_SECRET, "admin.login"
    )
    assert csrf_for(secrets, "sid-1") == _mac(
        _expected_key(NEW_SECRET, "admin.csrf"), b"sid-1"
    )
    assert login_csrf(secrets) == _mac(
        _expected_key(NEW_SECRET, "admin.login"), b"login"
    )
    assert csrf_for(NEW_SECRET, "sid-1") == csrf_for(secrets, "sid-1")
    assert login_csrf(NEW_SECRET) == login_csrf(secrets)
    assert secrets.derive("admin.csrf") != secrets.derive("admin.login")
    assert secrets.derive("admin.csrf") != secrets.derive(
        "admin.embedded-csrf"
    )
    assert csrf_for(secrets, "login") != login_csrf(secrets)
    assert csrf_for(SERVER_SECRET, "a") != csrf_for(SERVER_SECRET, "b")

    rotated = Secrets(current=NEW_SECRET, previous=(OLD_SECRET,))
    assert csrf_for(rotated, "sid-1") == csrf_for(secrets, "sid-1")
    assert csrf_for(rotated, "sid-1") != csrf_for(
        Secrets(current=OLD_SECRET), "sid-1"
    )
    assert login_csrf(rotated) != login_csrf(Secrets(current=OLD_SECRET))

    auth = SessionAuth(lambda: None, secrets, secure=False, tag=UNIT_TAG)
    assert auth.public_csrf == _mac(
        _expected_key(NEW_SECRET, "admin.login"), b"login"
    )
    assert (
        SessionAuth(
            lambda: None, NEW_SECRET, secure=False, tag=UNIT_TAG
        ).public_csrf
        == auth.public_csrf
    )

    assert len(csrf_for("a" * 32, "sid-1")) == 64
    assert len(login_csrf("a" * 32)) == 64
    utf8_32 = "é" * 16  # 16 chars, 32 UTF-8 bytes
    assert csrf_for(utf8_32, "sid-1") == csrf_for(
        Secrets(current=utf8_32), "sid-1"
    )
    assert login_csrf(utf8_32) == login_csrf(Secrets(current=utf8_32))
    for bad in ("", "short", "a" * 31, "é" * 15):
        with pytest.raises(AdminSettingsError, match="at least 32") as short_c:
            csrf_for(bad, "sid-1")
        assert "longer secret" in short_c.value.beanie_hint
        with pytest.raises(AdminSettingsError, match="at least 32") as short_l:
            login_csrf(bad)
        assert "longer secret" in short_l.value.beanie_hint


async def test_embedded_tokens_derive_from_current_secret_and_rotate() -> None:
    before_scope: dict[str, Any] = {"type": "http", "headers": []}
    after_scope: dict[str, Any] = {"type": "http", "headers": []}
    before = await _embedded_for(Secrets(current=OLD_SECRET)).identify(
        before_scope, {}
    )
    after = await _embedded_for(
        Secrets(current=NEW_SECRET, previous=(OLD_SECRET,))
    ).identify(after_scope, {})
    assert before is not None
    assert after is not None
    key = _expected_key(NEW_SECRET, "admin.embedded-csrf")
    assert after_scope[SCOPE_CSRF] == _mac(key, b"csrf\0site-sid")
    # the key of what the panel keeps for a session does not depend on the
    # secret, so a rotation of the secret leaves it where it was
    assert after.session == before.session
    assert after.session is not None
    assert len(after.session) == 64
    assert "site-sid" not in after.session
    assert after_scope[SCOPE_CSRF] != after.session
    assert after_scope[SCOPE_CSRF] != before_scope[SCOPE_CSRF]

    str_scope: dict[str, Any] = {"type": "http", "headers": []}
    sec_scope: dict[str, Any] = {"type": "http", "headers": []}
    from_str = await _embedded_for(NEW_SECRET).identify(str_scope, {})
    from_sec = await _embedded_for(Secrets(current=NEW_SECRET)).identify(
        sec_scope, {}
    )
    assert from_str is not None
    assert from_sec is not None
    assert str_scope[SCOPE_CSRF] == sec_scope[SCOPE_CSRF]
    assert from_str.session == from_sec.session


def test_cookie_header_and_secret_extraction() -> None:
    header = cookie_header("value", path="/admin", secure=True, tag=UNIT_TAG)
    for part in ("HttpOnly", "SameSite=Strict", "Secure", "Path=/admin"):
        assert part in header
    assert "Secure" not in cookie_header(
        "v", path="/", secure=False, tag=UNIT_TAG
    )
    assert "Max-Age=0" in cookie_header(
        "", path="/", secure=True, tag=UNIT_TAG, expire=True
    )
    plain = {"secure": False, "path": "/", "tag": UNIT_TAG}
    assert (
        session_secret(
            {"cookie": f"x=1; {UNIT_SESSION_COOKIE}=bns_abc"}, **plain
        )
        == "bns_abc"
    )
    assert session_secret({"cookie": "x=1"}, **plain) is None
    assert session_secret({}, **plain) is None
    assert cookie_header("v", path="/", secure=True, tag=UNIT_TAG).startswith(
        f"__Host-{UNIT_SESSION_COOKIE}=v;"
    )
    # under a path prefix the browser refuses the prefix, so the plain name
    assert cookie_header(
        "v", path="/admin", secure=True, tag=UNIT_TAG
    ).startswith(f"{UNIT_SESSION_COOKIE}=v;")
    assert cookie_header("v", path="/", secure=False, tag=UNIT_TAG).startswith(
        f"{UNIT_SESSION_COOKIE}=v;"
    )


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    support = AccessRole(
        name="support",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("payments"),),
        rights={Right.READ, Right.QUERY},
    )
    await found.create_role(support)
    await found.create_user("ann", [support.name], password="a long password")
    return found


async def test_session_auth_lifecycle_with_real_accounts(
    accounts: Accounts,
) -> None:
    auth = SessionAuth(
        _getter(accounts), SERVER_SECRET, secure=True, tag=UNIT_TAG
    )

    first = await accounts.sign_in("ann", "a long password")
    second = await accounts.sign_in("ann", "a long password")
    assert first is not None
    assert second is not None
    assert first.startswith("bns_")

    one_scope = _scope()
    two_scope = _scope()
    one = await auth.identify(one_scope, _headers(first))
    two = await auth.identify(two_scope, _headers(second))
    assert one is not None
    assert two is not None
    assert one.name == "ann"
    assert [r.name for r in one.roles] == ["support"]
    assert one.effective.mode_on("orders") == Mode.READ_ONLY
    assert one.effective.sees("payments") is False
    assert one.administrator is False
    assert one_scope[SCOPE_CSRF]
    assert one_scope[SCOPE_CSRF] != two_scope[SCOPE_CSRF]
    assert one_scope.get(SCOPE_RENEW) is None

    assert await accounts.sign_in("ann", "not the password") is None
    assert await accounts.sign_in("ghost", "a long password") is None

    assert await auth.identify(_scope(), _headers()) is None
    assert await auth.identify(_scope(), _headers("junk")) is None
    assert await auth.identify(_scope(), _headers("bns_" + "x" * 43)) is None

    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
    )
    await accounts.create_role(editor)
    await accounts.create_user(
        "bob", [editor.name], password="bob long password"
    )
    api_secret, _ = await accounts.create_token("bob", "laptop")
    assert await auth.identify(_scope(), _headers(api_secret)) is None

    await accounts.sign_out(first)
    assert await auth.identify(_scope(), _headers(first)) is None
    assert await auth.identify(_scope(), _headers(second)) is not None

    await accounts.set_password("ann", "another long password")
    assert await auth.identify(_scope(), _headers(second)) is None

    bob_token = await accounts.sign_in("bob", "bob long password")
    assert bob_token is not None
    bob_id = await auth.identify(_scope(), _headers(bob_token))
    assert bob_id is not None
    assert bob_id.effective.top_mode() == Mode.NO_DELETE
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY},
    )
    await accounts.create_role(viewer)
    await accounts.set_roles("bob", [viewer.name])
    bob_after = await auth.identify(_scope(), _headers(bob_token))
    assert bob_after is not None
    assert bob_after.effective.top_mode() == Mode.READ_ONLY

    await accounts.delete_user("bob")
    assert await auth.identify(_scope(), _headers(bob_token)) is None


async def test_expired_idle_and_absolute_sessions_are_rejected(
    accounts: Accounts,
) -> None:
    idle = await accounts.sign_in("ann", "a long password")
    old = await accounts.sign_in("ann", "a long password")
    assert idle is not None
    assert old is not None
    rows = accounts._models.token
    gone = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
    for secret, field in ((idle, "expires_at"), (old, "absolute_at")):
        row = await rows.find_one({"secret_hash": hash_secret(secret)})
        assert row is not None
        await row.set({field: gone})
    auth = SessionAuth(
        _getter(accounts), SERVER_SECRET, secure=True, tag=UNIT_TAG
    )
    assert await auth.identify(_scope(), _headers(idle)) is None
    assert await auth.identify(_scope(), _headers(old)) is None


def test_session_settings_refuses_idle_greater_than_absolute() -> None:
    invalid_cases: tuple[dict[str, dt.timedelta], ...] = (
        {"idle": dt.timedelta(hours=12), "absolute": dt.timedelta(hours=1)},
        {"idle": dt.timedelta(hours=12)},
        {"absolute": dt.timedelta(minutes=10)},
    )
    for kwargs in invalid_cases:
        with pytest.raises(
            AdminSettingsError, match=r"idle.*exceed.*absolute"
        ) as raised:
            SessionSettings(**kwargs)
        hint = raised.value.beanie_hint.lower()
        assert "idle" in hint
        assert "absolute" in hint
    equal = SessionSettings(
        idle=dt.timedelta(hours=2), absolute=dt.timedelta(hours=2)
    )
    assert equal.idle == dt.timedelta(hours=2)
    assert equal.absolute == dt.timedelta(hours=2)

    bogus: dict[str, Any] = {"bogus": 1}
    with pytest.raises(ValidationError, match="extra_forbidden"):
        SessionSettings(**bogus)

    with pytest.raises(ValidationError, match=r"idle.*exceed.*absolute"):
        SessionSettings.model_validate(
            {
                "idle": dt.timedelta(hours=12),
                "absolute": dt.timedelta(hours=1),
            }
        )


async def test_admin_state_wires_session_timeouts_into_server_accounts(
    scratch_db: AsyncDatabase[Any],
) -> None:
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        session=SessionSettings(
            idle=dt.timedelta(minutes=15), absolute=dt.timedelta(hours=4)
        ),
    )
    state = AdminState(config, database=scratch_db)
    accounts = await state.accounts()
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY},
    )
    await accounts.create_role(viewer)
    await accounts.create_user(
        "ann", [viewer.name], password="a long password"
    )
    secret = await accounts.sign_in("ann", "a long password")
    assert secret is not None
    row = await accounts._models.token.find_one(
        {"secret_hash": hash_secret(secret)}
    )
    assert row is not None
    assert row.expires_at is not None
    assert row.absolute_at is not None
    assert abs(
        (row.expires_at - row.created_at) - dt.timedelta(minutes=15)
    ) <= dt.timedelta(seconds=1)
    assert abs(
        (row.absolute_at - row.created_at) - dt.timedelta(hours=4)
    ) <= dt.timedelta(seconds=1)


async def test_refuse_redirects_pages_and_returns_401_for_api_or_posts(
    accounts: Accounts,
) -> None:
    auth = SessionAuth(
        _getter(accounts), SERVER_SECRET, secure=True, tag=UNIT_TAG
    )

    page_sent: list[dict[str, Any]] = []

    async def capture_page(msg: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        page_sent.append(msg)

    refusal = await auth.refuse(
        _scope("/c/orders", query=b"f=a|is|1", root="/admin"),
        # under a prefix the name is the plain one, not the `__Host-` one
        {"cookie": f"{UNIT_SESSION_COOKIE}=stale-secret"},
    )
    await refusal({}, None, capture_page)
    assert page_sent[0]["status"] == 303
    kept = dict(page_sent[0]["headers"])
    assert kept[b"location"].startswith(b"/admin/login?next=")
    assert b"%2Fc%2Forders%3Ff%3Da%7Cis%7C1" in kept[b"location"]
    assert b"Max-Age=0" in kept[b"set-cookie"]

    # a request with no cookie of this panel has nothing to end
    bare_sent: list[dict[str, Any]] = []

    async def capture_bare(msg: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        bare_sent.append(msg)

    bare = await auth.refuse(_scope("/"), _headers())
    await bare({}, None, capture_bare)
    assert b"set-cookie" not in dict(bare_sent[0]["headers"])

    for path, method in (("/api/v1/status", "GET"), ("/c/orders", "POST")):
        api_sent: list[dict[str, Any]] = []

        async def capture_api(
            msg: dict[str, Any], target: list[dict[str, Any]] = api_sent
        ) -> None:
            await asyncio.sleep(0)
            target.append(msg)

        api_refusal = await auth.refuse(_scope(path, method), _headers())
        await api_refusal({}, None, capture_api)
        assert api_sent[0]["status"] == 401


async def test_short_secret_and_unavailable_session_store_raise_expected_errors(
    scratch_db: AsyncDatabase[Any],
) -> None:
    for bad in ("", "short", "a" * 31, "é" * 15):
        with pytest.raises(AdminSettingsError, match="at least 32") as short:
            SessionAuth(
                _getter(Accounts(scratch_db)), bad, secure=True, tag=UNIT_TAG
            )
        assert "longer secret" in short.value.beanie_hint
        with pytest.raises(AdminSettingsError, match="at least 32") as emb:
            CallableAuth(lambda *_: None, bad, lambda *_: None, tag=UNIT_TAG)
        assert "longer secret" in emb.value.beanie_hint
    for exact in ("a" * 32, "é" * 16):
        assert (
            SessionAuth(
                _getter(Accounts(scratch_db)), exact, secure=True, tag=UNIT_TAG
            )
            is not None
        )
        assert (
            CallableAuth(lambda *_: None, exact, lambda *_: None, tag=UNIT_TAG)
            is not None
        )

    async def down() -> Accounts:
        await asyncio.sleep(0)
        raise AutoReconnect("the server went away")

    auth = SessionAuth(down, SERVER_SECRET, secure=True, tag=UNIT_TAG)
    with pytest.raises(AuthUnavailableError, match="did not answer") as caught:
        await auth.identify(_scope(), _headers("bns_" + "x" * 43))
    assert "did not answer" in caught.value.message
    assert "Try again" in caught.value.beanie_hint
    assert caught.value.beanie_code == "sessions_unavailable"
    assert isinstance(caught.value.__cause__, AutoReconnect)


async def _stored_session_spans(
    database: AsyncDatabase[Any], *args: str
) -> tuple[dt.timedelta, dt.timedelta]:
    """Log in over HTTP to a panel whose config is built from the command
    line words `args` (the file and the flags, as `beanie admin --run
    server` reads them) and give the spans of the stored session, to the
    second (the database keeps milliseconds)."""
    ctx = admin_command.make_context("admin", list(args))
    config = AdminSettings.from_context(ctx).build_config(
        ctx, run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
    )
    accounts = Accounts(database)
    await accounts._start(indexes=True)
    await accounts.create_user(
        "root", [ADMINISTRATOR.name], password="a long password"
    )
    async with open_admin_client(
        database, config=config, signed_in=False
    ) as client:
        await sign_in(client, "root", "a long password", SERVER_SECRET)
    rows = [
        row
        async for row in database[f"{config.service_collection}_tokens"].find(
            {"kind": "session"}
        )
    ]
    assert len(rows) == 1
    created = rows[0]["created_at"]
    return (
        dt.timedelta(
            seconds=round((rows[0]["expires_at"] - created).total_seconds())
        ),
        dt.timedelta(
            seconds=round((rows[0]["absolute_at"] - created).total_seconds())
        ),
    )


@pytest.mark.parametrize(
    "words, expected",
    [
        (
            (
                "--session-idle-timeout",
                "PT15M",
                "--session-absolute-timeout",
                "PT4H",
            ),
            (dt.timedelta(minutes=15), dt.timedelta(hours=4)),
        ),
        (
            ("--session-absolute-timeout", "PT6H"),
            (dt.timedelta(minutes=30), dt.timedelta(hours=6)),
        ),
        (
            ("--session-idle-timeout", "PT9H"),
            (dt.timedelta(hours=9), dt.timedelta(hours=10)),
        ),
        (
            ("--session-idle-timeout", "PT30M"),
            (dt.timedelta(minutes=30), dt.timedelta(hours=10)),
        ),
        ((), (dt.timedelta(minutes=30), dt.timedelta(hours=10))),
    ],
    ids=[
        "both flags",
        "one flag keeps the other default",
        "idle below the default absolute",
        "a value equal to the default idle",
        "no flag",
    ],
)
async def test_the_session_of_a_server_login_has_the_spans_of_the_command(
    scratch_db: AsyncDatabase[Any],
    words: tuple[str, ...],
    expected: tuple[dt.timedelta, dt.timedelta],
) -> None:
    spans = await _stored_session_spans(scratch_db, *words)
    assert spans == expected


async def test_all_admin_doors_share_30m_idle_and_10h_absolute_default(
    scratch_db: AsyncDatabase[Any],
) -> None:
    expected_idle = dt.timedelta(minutes=30)
    expected_absolute = dt.timedelta(hours=10)

    settings = SessionSettings()
    assert settings.idle == expected_idle
    assert settings.absolute == expected_absolute

    config = AdminConfig(run=RunMode.SERVER, secret=SERVER_SECRET)
    assert config.session.idle == expected_idle
    assert config.session.absolute == expected_absolute

    ctx = admin_command.make_context("admin", [])
    cli_config = AdminSettings.from_context(ctx).build_config(
        ctx, run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
    )
    assert cli_config.session.idle == expected_idle
    assert cli_config.session.absolute == expected_absolute

    direct = Accounts(scratch_db, collection="direct_panel")
    await direct._start(indexes=True)
    await direct.create_user(
        "direct_root", [ADMINISTRATOR.name], password="a long password"
    )
    direct_secret = await direct.sign_in("direct_root", "a long password")
    assert direct_secret is not None
    direct_row = await scratch_db["direct_panel_tokens"].find_one(
        {"kind": "session"}
    )
    assert direct_row is not None
    assert (
        dt.timedelta(
            seconds=round(
                (
                    direct_row["expires_at"] - direct_row["created_at"]
                ).total_seconds()
            )
        )
        == expected_idle
    )
    assert (
        dt.timedelta(
            seconds=round(
                (
                    direct_row["absolute_at"] - direct_row["created_at"]
                ).total_seconds()
            )
        )
        == expected_absolute
    )

    state = AdminState(config, database=scratch_db)
    accounts = await state.accounts()
    await accounts.create_user(
        "root", [ADMINISTRATOR.name], password="a long password"
    )
    secret = await accounts.sign_in("root", "a long password")
    assert secret is not None
    row = await scratch_db[f"{config.service_collection}_tokens"].find_one(
        {"kind": "session"}
    )
    assert row is not None
    assert (
        dt.timedelta(
            seconds=round(
                (row["expires_at"] - row["created_at"]).total_seconds()
            )
        )
        == expected_idle
    )
    assert (
        dt.timedelta(
            seconds=round(
                (row["absolute_at"] - row["created_at"]).total_seconds()
            )
        )
        == expected_absolute
    )

    embedded_state = AdminState(
        AdminConfig(run=RunMode.EMBEDDED, secret=SERVER_SECRET),
        database=scratch_db,
    )
    panel_sessions = await embedded_state.panel_sessions()
    await panel_sessions.start("ann", "read")
    panel_row = await scratch_db[
        f"{config.service_collection}_panel_sessions"
    ].find_one({})
    assert panel_row is not None
    assert (
        dt.timedelta(
            seconds=round(
                (panel_row["expires"] - panel_row["created"]).total_seconds()
            )
        )
        == expected_idle
    )


async def test_the_session_of_a_server_login_has_the_spans_of_the_file(
    scratch_db: AsyncDatabase[Any], tmp_path: Path
) -> None:
    path = write_admin_config(
        tmp_path,
        '[admin]\nsession_idle_timeout = "PT15M"\n'
        'session_absolute_timeout = "PT4H"\n',
    )
    spans = await _stored_session_spans(scratch_db, "--config", path)
    assert spans == (dt.timedelta(minutes=15), dt.timedelta(hours=4))
