"""
The pages of the server mode: logging in and out, a person's own tokens and
password, and for people with an admin role the users and the roles.

Wrong logins all look the same (a wrong name and a wrong password cannot be
told apart, by the answer or by the time it takes), and too many of them lock
the name and the address for a while.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pymongo.errors import PyMongoError

from beanie._modes import NotebookMode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie._time import utcnow
from beanie.auth import ADMINISTRATOR, Role, TokenLimit
from beanie.auth._web import safe_next
from beanie.exceptions import (
    AccessError,
    NotFoundError,
    RoleNotFoundError,
    TooManyAttemptsError,
    UsageError,
)
from beanie.notebook import _right as right
from beanie.platform.access import _account_log as log
from beanie.platform.access import describe_error
from beanie.platform.access._accounts import (
    DEFAULT_TOKEN_EXPIRY,
    Accounts,
    parse_expiry,
)
from beanie.platform.access._principal import Principal
from beanie.platform.access._role import Effective, effective
from beanie.platform.admin._common import Render, link, who, who_of
from beanie.platform.admin._role_form import RoleForm, listing, matchers_of
from beanie.platform.admin._security import SCOPE_PRINCIPAL
from beanie.platform.admin._security_log_pages import SecurityLogPages
from beanie.platform.admin._sessions import (
    LOGIN_PATH,
    SessionAuth,
    cookie_header,
    session_secret,
)

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

WRONG = "The name or the password is wrong."
EXPIRY_CHOICES = (
    (DEFAULT_TOKEN_EXPIRY, "in 90 days"),
    ("30d", "in 30 days"),
    ("1y", "in a year"),
    ("never", "never"),
)
ALLOWED_EXPIRIES = frozenset(value for value, _ in EXPIRY_CHOICES)
FLASH = {
    "changed": "The password was changed.",
    "created": "Done.",
    "updated": "The role was changed.",
    "deleted": "Deleted.",
    "revoked": "The token was revoked.",
}


# how the form groups the rights of a token (two columns on the page)
RIGHT_GROUPS = (
    (
        "Read",
        (Right.READ, Right.QUERY, Right.EXPORT, Right.HISTORY),
    ),
    ("Write", (Right.CREATE, Right.EDIT)),
    ("Delete", (Right.DELETE,)),
)


def named_rights(values: list[Any]) -> list[Right]:
    """The rights a form names by their stored names; one that is not in the
    list of rights is an error of the form."""
    known = {right.value: right for right in Right}
    found = []
    for value in values:
        right = known.get(str(value))
        if right is None:
            raise AccessError(
                f"{str(value)!r} is not a right of the list",
                hint="Pick a right from the list on the page.",
            )
        found.append(right)
    return found


SAME_AS_PERSON = "Same as its person"


def describe_limit(limit: TokenLimit | None) -> list[str]:
    """What a token holds, in words, for a list: no limit is "the same as
    its person", else its rights by their labels and the collections it is
    cut to."""
    if limit is None:
        return [SAME_AS_PERSON]
    found = [
        r.label if isinstance(r, Right) else r.value
        for r in sorted(limit.rights, key=lambda r: r.value)
    ]
    if limit.collections is not None:
        found.append(
            "on: "
            + (
                ", ".join(
                    m.name if isinstance(m, Name) else f"{m.prefix}..."
                    for m in limit.collections
                )
                or "no collection"
            )
        )
    return found


async def same_account(
    accounts: Accounts, name: str, other: str | None
) -> bool:
    """Whether two names are one account. Accounts are found by their
    canonical name, so this looks both up and compares what is stored; it does
    not repeat the rule of the accounts (and follows it when it changes). A
    name that is no account is nobody."""
    if other is None:
        return False
    try:
        first = await accounts.get_user(name)
        second = await accounts.get_user(other)
    except (AccessError, NotFoundError):
        return False
    return first.name == second.name


async def settled(result: Any) -> Any:
    """The value of a throttle call, whether it is plain or awaitable."""
    if inspect.isawaitable(result):
        return await result
    return result


def ends_tokens(form: Any, *, other: bool) -> bool:
    """
    Whether a new password also ends the API tokens of the person. The box is
    ticked: yes. A browser sends nothing for a box that is off, so the page
    adds a marker (`end_tokens_shown`) that says the box was there: a marker
    and no box is "off". With neither (a request that is not from the page)
    the default is the safe one for the case: ending the tokens when an
    administrator resets another person's password (`other`), keeping them
    when a person changes their own.
    """
    if form.get("end_tokens") is not None:
        return True
    if form.get("end_tokens_shown") is not None:
        return False
    return other


OWN_ROLE = "you cannot change the role that you hold yourself"


def form_roles(form: Any, known: Mapping[str, Role]) -> list[Role]:
    """The roles of the field `role` of a form (a multi-select), as the
    objects `Accounts` stores: all that were sent; none at all, or a name
    that is no role, is refused."""
    names = [str(r) for r in form.getlist("role")]
    unknown = [n for n in names if n not in known]
    if unknown:
        raise RoleNotFoundError(
            f"there is no role '{unknown[0]}'",
            hint="Roles: " + ", ".join(known) + ".",
        )
    return [known[n] for n in names]


class AccountPages:
    """The handlers of these pages, one method each."""

    def __init__(
        self,
        state: AdminState,
        render: Render,
        auth: SessionAuth,
    ) -> None:
        self.state = state
        self.render = render
        self.auth = auth
        self.role_form = RoleForm(self)

    def user_route(self, action: str) -> Callable[..., Any]:
        """The handler of one of the forms of the Users page."""

        async def handler(request: Request) -> Any:
            return await self.user_action(request, action)

        return handler

    def root_of(self, request: Request) -> str:
        return request.scope.get("root_path", "").rstrip("/")

    def whoever(self, request: Request) -> Principal:
        found: Principal = request.scope[SCOPE_PRINCIPAL]
        return found

    async def accounts_for(self, request: Request) -> Accounts | HTMLResponse:
        try:
            return await self.state.accounts()
        except (AccessError, NotFoundError, PyMongoError) as problem:
            return await self.render(
                request,
                "error.html",
                status=503,
                heading="The database cannot be reached",
                message=describe_error(problem),
            )

    def session_cookie(self, request: Request, secret: str) -> str:
        return cookie_header(
            secret,
            path=self.auth.cookie_path(request.scope),
            secure=self.auth.secure,
            tag=self.auth.tag,
        )

    # ------------------------------------------------------------------ login

    async def login_page(
        self,
        request: Request,
        *,
        target: str | None,
        problems: list[str] | None = None,
        status: int = 200,
        retry: int | None = None,
    ) -> HTMLResponse:
        response = await self.render(
            request,
            "login.html",
            status=status,
            target=target or "",
            problems=problems or [],
        )
        if retry is not None:
            response.headers["retry-after"] = str(retry)
        return response

    async def login_form(
        self, request: Request, next: str | None = None
    ) -> Any:
        return await self.login_page(request, target=next)

    async def login(self, request: Request) -> Any:
        form = await request.form()
        name = str(form.get("username", "")).strip()[:64]
        password = str(form.get("password", ""))
        target = str(form.get("next", "")) or None
        address = request.client.host if request.client else "unknown"
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        try:
            secret = await accounts.sign_in(
                name,
                password,
                address=address,
                user_agent=request.headers.get("user-agent"),
            )
        except TooManyAttemptsError as locked:
            minutes = max(1, int(locked.wait // 60) + 1)
            return await self.login_page(
                request,
                target=target,
                problems=[
                    f"Too many wrong attempts. Try again in {minutes} "
                    f"minute{'s' if minutes != 1 else ''}."
                ],
                status=429,
                retry=int(locked.wait) + 1,
            )
        if secret is None:
            return await self.login_page(
                request, target=target, problems=[WRONG], status=401
            )
        response = RedirectResponse(
            safe_next(target, self.root_of(request)), status_code=303
        )
        response.headers.append(
            "set-cookie", self.session_cookie(request, secret)
        )
        return response

    async def logout(self, request: Request) -> Any:
        secret = session_secret(
            dict(request.headers),
            secure=self.auth.secure,
            path=self.auth.cookie_path(request.scope),
            tag=self.auth.tag,
        )
        if secret is not None:
            accounts = await self.accounts_for(request)
            if not isinstance(accounts, HTMLResponse):
                await accounts.sign_out(secret)
        await self.state.keys.end_session(who_of(request))
        if self.state.notebooks is not None:
            await self.state.notebooks.end_session(who(request))
        response = RedirectResponse(
            f"{self.root_of(request)}{LOGIN_PATH}", status_code=303
        )
        response.headers.append(
            "set-cookie",
            cookie_header(
                "",
                path=self.auth.cookie_path(request.scope),
                secure=self.auth.secure,
                tag=self.auth.tag,
                expire=True,
            ),
        )
        return response

    # ----------------------------------------------------------------- tokens

    def in_days(self, day: dt.date, today: dt.date) -> tuple[str, str]:
        """When a token expires, in words, and how urgent that is."""
        gap = (day - today).days
        if gap < 0:
            return f"expired {day.day} {day:%b}", "danger"
        if gap == 0:
            return "today", "warn"
        text = f"in {gap} day{'s' if gap != 1 else ''}"
        return text, "warn" if gap <= 14 else "muted"

    def used_text(self, when: dt.datetime | None, now: dt.datetime) -> str:
        if when is None:
            return "never used"
        gap = (now.date() - when.date()).days
        clock = when.strftime("%H:%M")
        if gap == 0:
            return f"today, {clock}"
        if gap == 1:
            return f"yesterday, {clock}"
        return f"{when.day} {when:%b}, {clock}"

    async def tokens_page(
        self,
        request: Request,
        accounts: Accounts,
        *,
        created: dict[str, str] | None = None,
        problems: list[str] | None = None,
        status: int = 200,
        flash: str | None = None,
    ) -> HTMLResponse:
        person = self.whoever(request)
        found = await accounts.tokens(person.name or "")
        now = utcnow()
        today = now.date()
        rows = []
        for token in found:
            if token.expires is None:
                expires, tone = "never", "muted"
            else:
                expires, tone = self.in_days(token.expires, today)
            rows.append(
                {
                    "name": token.name,
                    "rights": describe_limit(token.limit),
                    "expires": expires,
                    "expires_tone": tone,
                    "used": (
                        "just created"
                        if created
                        and created["name"] == token.name
                        and token.last_used is None
                        else self.used_text(token.last_used, now)
                    ),
                }
            )
        held = self.giver(request).rights_somewhere()
        choices = []
        any_off = False
        for title, members in RIGHT_GROUPS:
            items = []
            for one in members:
                off = one not in held
                any_off = any_off or off
                items.append(
                    {
                        "value": one.value,
                        "title": one.label,
                        "disabled": off,
                        "checked": one in (Right.READ, Right.QUERY)
                        and not off,
                    }
                )
            choices.append({"title": title, "items": items})
        if created is not None:
            name = self.state.connected_name() or "beanie"
            created = {
                **created,
                "snippet": "\n".join(
                    [
                        '{ "mcpServers": { ' + json.dumps(name) + ": {",
                        '    "url": '
                        + json.dumps(
                            self.state.config.mcp_url
                            or "https://YOUR-MCP-SERVER/mcp"
                        )
                        + ",",
                        '    "headers": { "Authorization": "Bearer '
                        + created["secret"][:9]
                        + '…" } } } }',
                    ]
                ),
            }
        return await self.render(
            request,
            "tokens.html",
            status=status,
            tokens=rows,
            right_choices=choices,
            above_role=(
                "Grey rights are above your roles "
                f"({', '.join(role.name for role in person.roles)})."
                if any_off
                else ""
            ),
            expiry_choices=list(EXPIRY_CHOICES),
            default_expiry=DEFAULT_TOKEN_EXPIRY,
            created=created,
            problems=problems or [],
            flash=FLASH.get(flash or ""),
            revoke_url=link(request, "/account/tokens/revoke"),
            create_url=link(request, "/account/tokens"),
        )

    async def tokens(self, request: Request, flash: str | None = None) -> Any:
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        return await self.tokens_page(request, accounts, flash=flash)

    async def create_token(self, request: Request) -> Any:
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        form = await request.form()
        person = self.whoever(request)
        label = str(form.get("name", "")).strip()
        try:
            raw_expiry = str(form.get("expires", DEFAULT_TOKEN_EXPIRY))
            if raw_expiry not in ALLOWED_EXPIRIES:
                raise AccessError(
                    "choose one of the expiry times offered",
                    hint="Pick one of the expiry times in the list.",
                )
            until = parse_expiry(raw_expiry, utcnow().date())
            if form.get("mode") is not None:
                raise AccessError(
                    "the field mode is gone: a token gets its rights in one "
                    "of three ways",
                    hint="Choose Same as mine, or Choose rights.",
                )
            way = str(form.get("way", "mine"))
            holder = person.name or ""
            secret_box: list[str] = []
            if way == "mine":

                async def create_mine() -> None:
                    secret_value, _ = await accounts.create_token(
                        holder, label, expires=until
                    )
                    secret_box.append(secret_value)

                await self.logged(
                    request, *log.token_created(holder, label), create_mine
                )
            elif way == "rights":
                if not form.getlist("right"):
                    raise AccessError(
                        "Choose at least one right.",
                        hint="Tick a right the token may use, or choose "
                        "Same as mine.",
                    )
                listed = matchers_of(
                    str(form.get("collection_names", "")),
                    str(form.get("collection_prefixes", "")),
                )
                chosen_rights = named_rights(form.getlist("right"))

                async def create_scoped() -> None:
                    secret_value, _ = await accounts.create_token(
                        holder,
                        label,
                        rights=chosen_rights,
                        collections=listed or None,
                        expires=until,
                        non_sensitive=self.state.non_sensitive(),
                    )
                    secret_box.append(secret_value)

                await self.logged(
                    request, *log.token_created(holder, label), create_scoped
                )
            else:
                raise AccessError(
                    "choose one of the ways offered",
                    hint="Pick one of the options in the list.",
                )
            secret = secret_box[0]
        except (AccessError, NotFoundError) as problem:
            return await self.tokens_page(
                request,
                accounts,
                problems=[describe_error(problem)],
                status=400,
            )
        return await self.tokens_page(
            request,
            accounts,
            created={"name": label, "secret": secret},
        )

    async def revoke(self, request: Request) -> Any:
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        form = await request.form()
        try:
            await accounts.revoke_token(
                self.whoever(request).name or "", str(form.get("name", ""))
            )
        except (AccessError, NotFoundError) as problem:
            return await self.tokens_page(
                request,
                accounts,
                problems=[describe_error(problem)],
                status=400,
            )
        return RedirectResponse(
            link(request, "/account/tokens", [("flash", "revoked")]),
            status_code=303,
        )

    # ------------------------------------------------ the tokens of everyone

    async def all_tokens_page(
        self,
        request: Request,
        accounts: Accounts,
        *,
        problems: list[str] | None = None,
        status: int = 200,
        flash: str | None = None,
    ) -> HTMLResponse:
        now = utcnow()
        today = now.date()
        rows = []
        for token in await accounts.all_tokens():
            if token.expires is None:
                expires, tone = "never", "muted"
            else:
                expires, tone = self.in_days(token.expires, today)
            rows.append(
                {
                    "user": token.user,
                    "name": token.name,
                    "rights": describe_limit(token.limit),
                    "expires": expires,
                    "expires_tone": tone,
                    "used": self.used_text(token.last_used, now),
                }
            )
        return await self.render(
            request,
            "all_tokens.html",
            status=status,
            tokens=rows,
            problems=problems or [],
            flash=FLASH.get(flash or ""),
            revoke_url=link(request, "/admin/tokens/revoke"),
        )

    async def all_tokens(
        self, request: Request, flash: str | None = None
    ) -> Any:
        if not self.holds(request, Right.MANAGE_TOKENS):
            return await self.forbid(request, Right.MANAGE_TOKENS)
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        return await self.all_tokens_page(request, accounts, flash=flash)

    async def revoke_any(self, request: Request) -> Any:
        if not self.holds(request, Right.MANAGE_TOKENS):
            return await self.forbid(request, Right.MANAGE_TOKENS)
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        form = await request.form()
        owner, token_name = (
            str(form.get("user", "")),
            str(form.get("name", "")),
        )
        try:
            await self.logged(
                request,
                *log.token_revoked(owner, token_name),
                lambda: accounts.revoke_token(owner, token_name),
            )
        except (AccessError, NotFoundError) as problem:
            return await self.all_tokens_page(
                request,
                accounts,
                problems=[describe_error(problem)],
                status=400,
            )
        return RedirectResponse(
            link(request, "/admin/tokens", [("flash", "revoked")]),
            status_code=303,
        )

    # --------------------------------------------------------------- password

    async def password_form(
        self, request: Request, flash: str | None = None
    ) -> Any:
        return await self.render(
            request,
            "password.html",
            problems=[],
            flash=FLASH.get(flash or ""),
            action=link(request, "/account/password"),
        )

    async def render_password(
        self,
        request: Request,
        problems: list[str],
        *,
        status: int = 400,
        retry: int | None = None,
    ) -> HTMLResponse:
        response = await self.render(
            request,
            "password.html",
            status=status,
            problems=problems,
            flash=None,
            action=link(request, "/account/password"),
        )
        if retry is not None:
            response.headers["retry-after"] = str(retry)
        return response

    async def change_password(self, request: Request) -> Any:
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        person = self.whoever(request)
        name = person.name or ""
        form = await request.form()
        current = str(form.get("current", ""))
        new = str(form.get("new", ""))
        address = request.client.host if request.client else "unknown"
        problems: list[str] = []
        # the wrong tries of this page are counted for the name only: the
        # address is the one the login counts, and a person who mistypes
        # here must not bring the lock of the login closer for everybody
        # behind the same address
        who = f"password:{name}"
        limiter = accounts.auth.throttle
        wait = await settled(limiter.wait(who, None))
        if wait > 0:
            minutes = max(1, int(wait // 60) + 1)
            return await self.render_password(
                request,
                [
                    f"Too many wrong attempts. Try again in {minutes} "
                    f"minute{'s' if minutes != 1 else ''}."
                ],
                status=429,
                retry=int(wait) + 1,
            )
        if not await accounts.check_password(name, current):
            await settled(limiter.failed(who, None))
            problems.append("The current password is wrong.")
        else:
            await settled(limiter.succeeded(who))
            if new != str(form.get("again", "")):
                problems.append("The two new passwords are not the same.")
            else:
                try:
                    await accounts.set_password(
                        name,
                        new,
                        end_tokens=ends_tokens(form, other=False),
                    )
                except (AccessError, NotFoundError) as problem:
                    problems.append(describe_error(problem))
        if problems:
            return await self.render_password(request, problems)
        response = RedirectResponse(
            link(request, "/account/password", [("flash", "changed")]),
            status_code=303,
        )
        # the old sessions end with the old password; this one carries on
        try:
            secret = await accounts.sign_in(name, new, address=address)
        except TooManyAttemptsError:
            # the password is changed; the sign-in of this session waits, and
            # the person signs in again later
            secret = None
        if secret is not None:
            response.headers.append(
                "set-cookie", self.session_cookie(request, secret)
            )
        return response

    # ------------------------------------------------------------------ admin

    async def forbid(
        self, request: Request, right: Right = Right.MANAGE_USERS
    ) -> HTMLResponse:
        """The 403 of the Users and Roles pages: it names the right."""
        return await self.render(
            request,
            "error.html",
            status=403,
            heading="This is for administrators"
            if right is Right.MANAGE_ROLES
            else "This is for people who manage "
            + {Right.MANAGE_TOKENS: "tokens"}.get(right, "users"),
            message=(
                "Only an administrator can create, change and delete roles."
                if right is Right.MANAGE_ROLES
                else f"You need the right {right.label}."
            ),
        )

    def holds(self, request: Request, right: Right) -> bool:
        return self.whoever(request).holds(right)

    async def users_page(
        self,
        request: Request,
        accounts: Accounts,
        *,
        problems: list[str] | None = None,
        status: int = 200,
        flash: str | None = None,
    ) -> HTMLResponse:
        roles = await accounts.roles()
        return await self.render(
            request,
            "users.html",
            status=status,
            users=[
                {"name": user.name, "roles": list(user.roles)}
                for user in await accounts.users()
            ],
            roles=[r.name for r in roles],
            problems=problems or [],
            flash=FLASH.get(flash or ""),
            self_name=self.whoever(request).name,
            urls={
                key: link(request, f"/admin/users/{key}")
                for key in ("add", "role", "password", "delete")
            },
        )

    async def users(self, request: Request, flash: str | None = None) -> Any:
        if not self.holds(request, Right.MANAGE_USERS):
            return await self.forbid(request)
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        return await self.users_page(request, accounts, flash=flash)

    async def user_action(self, request: Request, action: str) -> Any:
        if not self.holds(request, Right.MANAGE_USERS):
            return await self.forbid(request)
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        form = await request.form()
        name = str(form.get("name", "")).strip()
        me = self.whoever(request).name
        actions = {
            "add": self.user_add,
            "role": self.user_role,
            "password": self.user_password,
            "delete": self.user_delete,
        }
        try:
            do = actions.get(action)
            if do is None:
                raise UsageError(
                    f"unknown action of the Users page: {action}",
                    hint="The Users page has the actions add, role, password and delete.",
                )
            await do(request, accounts, form, name, me)
        except (AccessError, NotFoundError) as problem:
            return await self.users_page(
                request,
                accounts,
                problems=[describe_error(problem)],
                status=400,
            )
        return RedirectResponse(
            link(request, "/admin/users", [("flash", "created")]),
            status_code=303,
        )

    async def user_add(
        self,
        request: Request,
        accounts: Accounts,
        form: Any,
        name: str,
        me: str | None,
    ) -> None:
        password = str(form.get("password", "")) or None
        known = await accounts.roles_by_name()
        given = form_roles(form, known)
        given_names = [role.name for role in given]
        giver = self.giver(request)
        Accounts.check_grant(giver, given, to_me=False)

        async def create() -> None:
            await self.logged(
                request,
                *log.user_added(name, given_names),
                lambda: accounts.create_user(
                    name, given_names, password=password, giver=giver
                ),
            )

        gets = log.roles_hold_notebook(given)
        await log.with_notebook_right(
            self.logger_for(request),
            had=False,
            gets=gets,
            kind="user",
            target=name,
            change=create,
        )

    async def user_role(
        self,
        request: Request,
        accounts: Accounts,
        form: Any,
        name: str,
        me: str | None,
    ) -> None:
        target = await accounts.get_user(name)
        roles = await accounts.roles_by_name()
        new_roles = form_roles(form, roles)
        new_names = [role.name for role in new_roles]
        giver = self.giver(request)
        gets = log.roles_hold_notebook(new_roles)
        had = log.named_roles_hold_notebook(target.roles, roles)
        to_me = gets and await same_account(accounts, name, me)
        Accounts.check_grant(giver, new_roles, to_me=to_me)
        # a role that cannot be read counts as holding everything:
        # only a person who holds everything may go on and repair it
        self.check_may_give_roles(request, target.roles, roles)

        await log.logged_with_notebook_right(
            self.logger_for(request),
            log.user_roles(name, target.roles, new_names),
            had=had,
            gets=gets,
            kind="user",
            target=name,
            check=lambda: accounts.keep_an_administrator(name, new_names),
            change=lambda: accounts.set_roles_keeping_an_administrator(
                name, new_names, roles, giver=giver, to_me=to_me
            ),
        )

    async def user_password(
        self,
        request: Request,
        accounts: Accounts,
        form: Any,
        name: str,
        me: str | None,
    ) -> None:
        if await same_account(accounts, name, me):
            raise AccessError(
                "you cannot change your own password here",
                hint="Use the page "
                + link(request, "/account/password")
                + ": it asks for the current password.",
            )
        held = await self.roles_held_by(accounts, name)
        roles = await accounts.roles_by_name()
        self.check_may_give_roles(request, held, roles)
        password = str(form.get("password", ""))
        await self.logged(
            request,
            *log.user_password(name),
            lambda: accounts.set_password(
                name, password, end_tokens=ends_tokens(form, other=True)
            ),
        )

    async def user_delete(
        self,
        request: Request,
        accounts: Accounts,
        form: Any,
        name: str,
        me: str | None,
    ) -> None:
        if await same_account(accounts, name, me):
            raise AccessError(
                "you cannot remove yourself",
                hint="Ask another administrator to remove you.",
            )
        target = await accounts.get_user(name)
        roles = await accounts.roles_by_name()
        self.check_may_give_roles(request, target.roles, roles)

        await log.logged_with_notebook_right(
            self.logger_for(request),
            log.user_deleted(name, target.roles),
            had=log.named_roles_hold_notebook(target.roles, roles),
            gets=False,
            kind="user",
            target=name,
            check=lambda: accounts.keep_an_administrator(name, None),
            change=lambda: accounts.delete_user_keeping_an_administrator(name),
        )

    # -- one right does not give a bigger role ------------------------------

    def giver(self, request: Request) -> Effective:
        """What the person who asks holds, with the index of the
        collections, so what they may give is judged on what they reach."""
        who = self.whoever(request)
        return effective(
            who.roles,
            limit=who.limit,
            non_sensitive=self.state.non_sensitive(),
        )

    def give_problems(self, request: Request, target: Role) -> list[str]:
        """What the person who asks may not give with this role, in words
        (empty: all of it). Delegates to the shared `Accounts.grant_problems`."""
        return Accounts.grant_problems(self.giver(request), target)

    def check_may_give(
        self, request: Request, target: Role | None, *, to_me: bool = False
    ) -> None:
        """Refuse a change that hands out what the person does not hold: a
        role they lack rights, collections, ceiling, or notebook login of, or
        a person who holds such a role. No target hands out nothing."""
        if target is not None:
            Accounts.check_grant(self.giver(request), [target], to_me=to_me)

    def check_not_my_role(
        self,
        request: Request,
        role_name: str,
        after: Role | None = None,
        before: Role | None = None,
    ) -> None:
        """Only an administrator may change their own role; a save that
        changes nothing (the same role as before) is no change."""
        if role_name not in {r.name for r in self.whoever(request).roles}:
            return
        if after is not None and after == before:
            return
        if not self.giver(request).administrator:
            raise AccessError(
                OWN_ROLE, hint="Ask another administrator to change this role."
            )

    async def roles_held_by(
        self, accounts: Accounts, user: str
    ) -> tuple[str, ...]:
        """The roles of a user; none when they cannot be read."""
        try:
            return (await accounts.get_user(user)).roles
        except (AccessError, NotFoundError):
            return ()

    def check_may_give_roles(
        self,
        request: Request,
        names: Sequence[str],
        known: Mapping[str, Role],
    ) -> None:
        """`check_may_give` for every role of a person: the giver must hold
        all of them. A role that cannot be read, or no role at all, counts
        as holding everything (the administrator). `known` are the roles the
        request already read."""
        targets: Sequence[str | None] = names or (None,)
        for name in targets:
            target = None if name is None else known.get(name)
            self.check_may_give(request, target or ADMINISTRATOR)

    async def logged(
        self,
        request: Request,
        action: str,
        detail: Mapping[str, Any],
        change: Callable[[], Any],
    ) -> None:
        """Make a change of people, roles or tokens and write it in the edit
        log: the entry is written BEFORE the change (a change that cannot be
        written is not made) and closed with its result. The one place for
        every such change. The detail names the target and never a secret."""
        await log.log_change(
            self.state.journal,
            user=self.whoever(request).person_key,
            action=action,
            detail=detail,
            change=lambda: settled(change()),
        )

    def logger_for(self, request: Request) -> log.Logger:
        """The edit-log `Logger` bound to the person making `request`."""

        async def write(
            action: str, detail: Mapping[str, Any], change: log.Change
        ) -> None:
            await self.logged(request, action, detail, change)

        return write

    def holds_notebook(self, role: Role) -> bool:
        """Whether `role` holds the direct notebook right."""
        return log.holds_notebook(role)

    async def with_notebook_grant(
        self,
        request: Request,
        *,
        gets: bool,
        target: str,
        change: log.Change,
    ) -> None:
        """Run `change`, wrapping it in a security `grant` entry when `gets`."""
        await log.with_notebook_right(
            self.logger_for(request),
            had=False,
            gets=gets,
            kind="user",
            target=target,
            change=change,
        )

    def direct_texts(self) -> dict[str, Any]:
        """The words of the right, and whether this server has the kind."""
        return {
            **right.texts(),
            "on": self.state.notebook_mode is NotebookMode.CONTAINER,
            "second_for": lambda role: right.second_line(
                right.limits_of(role)
            ),
        }

    async def roles_page(
        self,
        request: Request,
        accounts: Accounts,
        *,
        problems: list[str] | None = None,
        status: int = 200,
        flash: str | None = None,
    ) -> HTMLResponse:
        roles = await accounts.roles()
        shown = {role.name: listing(role) for role in roles}
        return await self.render(
            request,
            "roles.html",
            status=status,
            roles=roles,
            lines=shown,
            problems=problems or [],
            flash=FLASH.get(flash or ""),
            direct=self.direct_texts(),
            holder=self.whoever(request).holds(Right.NOTEBOOK),
            urls={
                key: link(request, f"/admin/roles/{key}")
                for key in ("add", "delete", "new")
            },
        )

    async def roles(self, request: Request, flash: str | None = None) -> Any:
        if not self.whoever(request).administrator:
            return await self.forbid(request, Right.MANAGE_ROLES)
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        return await self.roles_page(request, accounts, flash=flash)

    async def add_role(self, request: Request) -> Any:
        if not self.whoever(request).administrator:
            return await self.forbid(request, Right.MANAGE_ROLES)
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        form = await request.form()
        return await self.role_form.save(request, accounts, form)

    async def delete_role(self, request: Request) -> Any:
        if not self.whoever(request).administrator:
            return await self.forbid(request, Right.MANAGE_ROLES)
        accounts = await self.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        form = await request.form()
        name = str(form.get("name", ""))
        try:
            known = await accounts.roles_by_name()
            self.check_not_my_role(request, name)
            self.check_may_give(request, known.get(name))

            async def remove() -> None:
                await self.logged(
                    request,
                    *log.role_deleted(name),
                    lambda: accounts.delete_role(name),
                )

            await log.with_notebook_right(
                self.logger_for(request),
                had=log.named_roles_hold_notebook((name,), known),
                gets=False,
                kind="role",
                target=name,
                change=remove,
            )
        except (AccessError, NotFoundError) as problem:
            return await self.roles_page(
                request,
                accounts,
                problems=[describe_error(problem)],
                status=400,
            )
        return RedirectResponse(
            link(request, "/admin/roles", [("flash", "deleted")]),
            status_code=303,
        )


def add_account_routes(
    app: FastAPI,
    state: AdminState,
    render: Render,
    auth: SessionAuth,
) -> None:
    pages = AccountPages(state, render, auth)
    app.get(
        "/admin/security", response_class=HTMLResponse, response_model=None
    )(SecurityLogPages(pages).show)
    app.get("/login", response_class=HTMLResponse)(pages.login_form)
    app.post("/login", response_class=HTMLResponse, response_model=None)(
        pages.login
    )
    app.post("/logout", response_class=HTMLResponse, response_model=None)(
        pages.logout
    )
    app.get(
        "/account/tokens", response_class=HTMLResponse, response_model=None
    )(pages.tokens)
    app.post(
        "/account/tokens", response_class=HTMLResponse, response_model=None
    )(pages.create_token)
    app.post(
        "/account/tokens/revoke",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.revoke)
    app.get("/admin/tokens", response_class=HTMLResponse, response_model=None)(
        pages.all_tokens
    )
    app.post(
        "/admin/tokens/revoke",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.revoke_any)
    app.get(
        "/account/password", response_class=HTMLResponse, response_model=None
    )(pages.password_form)
    app.post(
        "/account/password", response_class=HTMLResponse, response_model=None
    )(pages.change_password)
    app.get("/admin/users", response_class=HTMLResponse, response_model=None)(
        pages.users
    )
    app.get("/admin/roles", response_class=HTMLResponse, response_model=None)(
        pages.roles
    )
    app.get(
        "/admin/roles/new", response_class=HTMLResponse, response_model=None
    )(pages.role_form.new)
    app.post(
        "/admin/roles/preview",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.role_form.preview)
    app.post(
        "/admin/roles/add", response_class=HTMLResponse, response_model=None
    )(pages.add_role)
    app.post(
        "/admin/roles/delete", response_class=HTMLResponse, response_model=None
    )(pages.delete_role)
    for key in ("add", "role", "password", "delete"):
        app.post(
            f"/admin/users/{key}",
            response_class=HTMLResponse,
            response_model=None,
        )(pages.user_route(key))
