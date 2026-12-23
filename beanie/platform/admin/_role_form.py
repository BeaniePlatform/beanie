"""
The role form.

A role is ONE `AccessRole`: the dropdown "Collections" says how it chooses
its collections (all, all non-sensitive, or the ones it selects by name or by
prefix), the dropdown "Mode" is its ceiling on them, the ticks are the rights
it holds, and the exclusions are collections it never reaches. The form sends
its whole state to `preview` on every change, so the summary sentences, the
number of collections each matcher reaches, the errors and the state of Save
all come from the same Python code as the save itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Matcher, Name, Prefix
from beanie.auth import ADMINISTRATOR, Role
from beanie.exceptions import AccessError, JournalError, NotFoundError
from beanie.notebook import _right as right
from beanie.platform.access import describe_error
from beanie.platform.access._account_log import (
    ADMIN_EXTRAS,
    DATA,
    logged_together,
    role_entries,
    with_notebook_right,
    word,
)
from beanie.platform.access._accounts import (
    Accounts,
)
from beanie.platform.access._presets import PRESETS, presets_of
from beanie.platform.access._role import AccessRole, Collections, Effective
from beanie.platform.access._role_texts import Line, summary
from beanie.platform.access._sensitive_warning import role_grant_warnings
from beanie.platform.admin._common import link

if TYPE_CHECKING:
    from beanie.platform.admin._account_pages import AccountPages

# the rights of administration: the form carries them along without a tick of
# its own (the presets fill them) until the board has a block for them
# Manage roles is not offered: only an administrator changes roles, the right
# is reserved
ADMIN_ORDER = (
    Right.MANAGE_USERS,
    Right.MANAGE_TOKENS,
    Right.APPROVE_ACCOUNTS,
)
ADMIN_TEXT = {
    Right.MANAGE_USERS: "May create, change and delete users.",
    Right.MANAGE_TOKENS: "May see and revoke the tokens of other people.",
    Right.APPROVE_ACCOUNTS: "Sees the list of people who signed in through a provider and wait, and lets them in with a role they could give themselves, or rejects them. It is never reached through a star.",
}
MODES = (Mode.READ_ONLY, Mode.NO_DELETE, Mode.FULL)


def _lines(text: str) -> list[str]:
    """The entries of a text: one on a line or several with commas."""
    found: list[str] = []
    for line in text.replace(",", "\n").splitlines():
        if line.strip() and line.strip() not in found:
            found.append(line.strip())
    return found


def matchers_of(names: str, prefixes: str) -> list[Matcher]:
    """The matchers two texts say: the collections by name, the collections
    by prefix (the two matchers of the roles, nothing else)."""
    return [
        *(Name(name=text) for text in _lines(names)),
        *(Prefix(prefix=text) for text in _lines(prefixes)),
    ]


def _texts(matchers: tuple[Matcher, ...] | list[Matcher]) -> tuple[str, str]:
    """The two texts of a list of matchers, for the form."""
    return (
        "\n".join(m.name for m in matchers if isinstance(m, Name)),
        "\n".join(m.prefix for m in matchers if isinstance(m, Prefix)),
    )


@dataclass(slots=True)
class Draft:
    """What the form says now."""

    name: str = ""
    # how the role chooses its collections, once for the whole role
    collections: Collections = Collections.ALL
    mode: Mode = Mode.READ_ONLY
    # the text of a dropdown value that is no value: an error of the form
    bad: list[str] = field(default_factory=list)
    rights: frozenset[Right] = frozenset()
    select: list[Matcher] = field(default_factory=list)
    exclude: list[Matcher] = field(default_factory=list)
    assistant: bool = False
    notebook: bool = False
    # the login of the notebook the role names; `login_in_form` is False when
    # the form had no field for it (no logins are configured): saving then
    # keeps the login the role has
    notebook_login: str | None = None
    login_in_form: bool = False
    # may be the pattern of a token
    for_tokens: bool = False
    replace: bool = False
    extra: frozenset[Right] = (
        frozenset()
    )  # the administration rights of a preset

    @property
    def per(self) -> bool:
        """Whether the role names its collections."""
        return self.collections is Collections.SELECTED

    @property
    def texts(self) -> dict[str, str]:
        """The four texts the form shows for the matchers."""
        names, prefixes = _texts(self.select)
        taken_names, taken_prefixes = _texts(self.exclude)
        return {
            "select_names": names,
            "select_prefixes": prefixes,
            "exclude_names": taken_names,
            "exclude_prefixes": taken_prefixes,
        }

    def extras(self) -> frozenset[Right]:
        found = set(self.extra)
        if self.assistant:
            found.add(Right.ASSISTANT)
        if self.notebook:
            found.add(Right.NOTEBOOK)
        return frozenset(found)

    def role(self) -> AccessRole:
        """The role this draft would save, or the `AccessError` that says
        why it is none (a list of collections that does not fit the way the
        role chooses them)."""
        return AccessRole(
            name=self.name or "draft",
            mode=self.mode,
            collections=self.collections,
            select=tuple(self.select),
            exclude=tuple(self.exclude),
            rights=self.rights | self.extras(),
            for_tokens=self.for_tokens,
            notebook_login=self.notebook_login if self.notebook else None,
        )


def _choice(asked: list[Any], what: str, enum: Any) -> tuple[Any, str | None]:
    """The value a posted form says for a dropdown. The role has ONE value: a
    form without the dropdown, or one that names several, is an error, not a
    pick."""
    words = ", ".join(item.value for item in enum)
    first = next(iter(enum))
    if not asked:
        return first, (
            f"{what} is missing: the form says it with the dropdown "
            f"{what}. Choose one of: {words}."
        )
    if len(asked) > 1:
        return first, (
            f"{what} takes one value for the whole role, not several "
            f"({', '.join(map(str, asked))}). Choose one of: {words}."
        )
    try:
        return enum(str(asked[0])), None
    except ValueError:
        return first, (
            f"{str(asked[0])!r} is not a value of {what}. Choose one of: "
            f"{words}."
        )


def parse(form: Mapping[str, Any], getlist: Any) -> Draft:
    """The draft a posted form describes."""
    by_name = {r.name: r for r in Right}
    collections, bad_collections = _choice(
        getlist("collections"), "Collections", Collections
    )
    mode, bad_mode = _choice(getlist("mode"), "Mode", Mode)
    return Draft(
        name=str(form.get("name", "")).strip(),
        collections=collections,
        mode=mode,
        bad=[text for text in (bad_collections, bad_mode) if text],
        rights=frozenset(
            by_name[n] for n in getlist("all") if by_name.get(n) in DATA
        ),
        select=matchers_of(
            str(form.get("select_names", "")),
            str(form.get("select_prefixes", "")),
        ),
        exclude=matchers_of(
            str(form.get("exclude_names", "")),
            str(form.get("exclude_prefixes", "")),
        ),
        assistant=form.get("assistant") == "on",
        notebook=form.get("notebook") == "on",
        notebook_login=str(form.get("notebook_login", "")).strip() or None,
        login_in_form="notebook_login" in form,
        for_tokens=form.get("for_tokens") == "on",
        replace=bool(form.get("replace")),
        extra=frozenset(
            by_name[n]
            for n in getlist("extra")
            if by_name.get(n) in ADMIN_EXTRAS
        ),
    )


def draft_of(role: Role) -> Draft:
    """The form of a role that exists, to change it."""
    access = role if isinstance(role, AccessRole) else None
    return Draft(
        name=role.name,
        collections=access.collections if access else Collections.ALL,
        mode=access.mode if access else Mode.FULL,
        rights=frozenset(
            r for r in role.rights if isinstance(r, Right) and r in DATA
        ),
        select=list(access.select) if access else [],
        exclude=list(access.exclude) if access else [],
        assistant=Right.ASSISTANT in role.rights,
        notebook=Right.NOTEBOOK in role.rights,
        notebook_login=access.notebook_login if access else None,
        login_in_form=True,
        for_tokens=access.for_tokens if access else False,
        replace=True,
        extra=frozenset(
            r
            for r in role.rights
            if isinstance(r, Right) and r in ADMIN_EXTRAS
        ),
    )


@dataclass(frozen=True, slots=True)
class RoleLine:
    """What the list of roles shows of one role."""

    presets: tuple[str, ...]
    words: str
    notebook: bool
    builtin: bool
    admin: bool


def _where(role: AccessRole) -> str:
    match role.collections:
        case Collections.ALL:
            return "all collections"
        case Collections.NON_SENSITIVE:
            return "non-sensitive collections"
        case Collections.SELECTED:
            return ", ".join(word(m) for m in role.select)


def listing(role: Role) -> RoleLine:
    """What the list of roles shows of one role: the presets it equals, its
    rights in a few words, and whether it holds the direct notebook."""
    notebook = Right.NOTEBOOK in role.rights or role is ADMINISTRATOR
    if not isinstance(role, AccessRole):
        return RoleLine(
            (role.name,) if role is ADMINISTRATOR else (),
            "everything" if role is ADMINISTRATOR else "nothing",
            notebook,
            role is ADMINISTRATOR,
            role is ADMINISTRATOR or bool(role.rights & ADMIN_EXTRAS),
        )
    held = ", ".join(r.label.lower() for r in DATA if r in role.rights)
    return RoleLine(
        presets_of(role),
        f"{_where(role)}, {role.mode.value}: {held or 'nothing'}",
        notebook,
        False,
        bool(role.rights & ADMIN_EXTRAS),
    )


@dataclass(slots=True)
class Checked:
    draft: Draft
    problems: list[str]
    lines: list[Any]
    role: AccessRole | None = None


def check(
    draft: Draft,
    giver: Effective,
    names: list[str],
    *,
    direct_on: bool,
    logins: Mapping[str, bool] | None = None,
    free: frozenset[str] = frozenset(),
) -> Checked:
    """Find what cannot be saved, count the matches, write the summary.
    `giver` is what the person at the form holds."""
    problems: list[str] = list(draft.bad)
    role: AccessRole | None = None
    try:
        role = draft.role()
    except AccessError as error:
        problems.append(f"{error.message}. {error.beanie_hint}")
    above = [
        r for r in DATA if r in draft.rights and r not in draft.mode.rights
    ]
    if above:
        problems.append(
            f"{', '.join(r.label for r in above)} is above the mode "
            f"{draft.mode.value}. Raise the mode, or untick it."
        )
    if (
        draft.notebook
        and draft.login_in_form
        and draft.notebook_login is not None
        and draft.notebook_login not in (logins or {})
    ):
        held = ", ".join(sorted(logins or {})) or "none"
        problems.append(
            f"The runners hold no notebook login named "
            f"{draft.notebook_login!r}. Choose one of: {held}."
        )
    if role is None:
        return Checked(draft, problems, [])
    problems += giver.problems(role)
    line = None
    if direct_on and Right.NOTEBOOK in role.rights:
        line = right.SUMMARY
        second = right.second_line(right.limits_of(role))
        if second:
            line += " " + second
    lines: list[Line] = summary(role, names, free, notebook_line=line)
    return Checked(draft, problems, lines, role)


class RoleForm:
    """The pages of the role form."""

    def __init__(self, pages: AccountPages) -> None:
        self.pages = pages

    # ------------------------------------------------------------ context

    async def names(self, request: Request) -> list[str]:
        service = await self.pages.state.ensure(request)
        if service is None:
            return []
        return await service.collection_names()

    def logins(self) -> Mapping[str, bool]:
        """The names of the logins the runners hold (AdminConfig)."""
        config = getattr(self.pages.state, "config", None)
        return dict(getattr(config, "notebook_logins", None) or {})

    def direct(self) -> dict[str, Any]:
        return self.pages.direct_texts()

    def context(
        self,
        request: Request,
        checked: Checked,
        *,
        editing: str | None = None,
        status_problems: list[str] | None = None,
    ) -> dict[str, Any]:
        draft = checked.draft
        role = checked.role
        found = presets_of(role) if role is not None else ()
        return {
            "warnings": role_grant_warnings(
                (
                    view.model
                    for view in self.pages.state.models.views.values()
                ),
                role,
            )
            if role is not None
            else [],
            "draft": draft,
            "texts": draft.texts,
            "data": DATA,
            "modes": MODES,
            "ticks": [(r, r in draft.rights) for r in DATA],
            "admin_rights": [
                {
                    "right": right,
                    "on": right in draft.extras(),
                    "text": ADMIN_TEXT[right],
                }
                for right in ADMIN_ORDER
            ],
            "lines": checked.lines,
            "problems": checked.problems + (status_problems or []),
            "presets": [
                {
                    "name": item.name,
                    "summary": item.summary,
                    "active": item.name in found,
                    "needs": item.needs_collections,
                    "mode": item.mode.value,
                    "rights": [
                        r.name
                        for r in sorted(
                            (r for r in item.rights if r in DATA),
                            key=DATA.index,
                        )
                    ],
                    "assistant": Right.ASSISTANT in item.rights,
                    "notebook": Right.NOTEBOOK in item.rights,
                    "extra": [
                        r.name for r in item.rights if r in ADMIN_EXTRAS
                    ],
                }
                for item in PRESETS
            ],
            "custom": not found,
            "direct": self.direct(),
            "logins": self.logins(),
            "holder": self.pages.whoever(request).holds(Right.NOTEBOOK),
            "builtin_names": [ADMINISTRATOR.name],
            "editing": editing,
            "urls": {
                "save": link(request, "/admin/roles/add"),
                "preview": link(request, "/admin/roles/preview"),
                "roles": link(request, "/admin/roles"),
                "users": link(request, "/admin/users"),
            },
            "blocked": len(checked.problems),
        }

    def checked(
        self, request: Request, draft: Draft, names: list[str]
    ) -> Checked:
        return check(
            draft,
            self.pages.giver(request),
            names,
            direct_on=bool(self.direct()["on"]),
            logins=self.logins(),
            free=self.pages.state.non_sensitive(),
        )

    # -------------------------------------------------------------- pages

    async def new(self, request: Request) -> Any:
        pages = self.pages
        if not pages.whoever(request).administrator:
            return await pages.forbid(request, Right.MANAGE_ROLES)
        accounts = await pages.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        editing = request.query_params.get("role")
        draft = Draft(rights=frozenset(DATA[:4]), assistant=True)
        if editing:
            try:
                draft = draft_of(await accounts.get_role(editing))
            except (AccessError, NotFoundError) as problem:
                return await pages.roles_page(
                    request,
                    accounts,
                    problems=[describe_error(problem)],
                    status=404,
                )
        return await self.page(request, draft, editing=editing)

    async def page(
        self,
        request: Request,
        draft: Draft,
        *,
        editing: str | None = None,
        problems: list[str] | None = None,
        status: int = 200,
    ) -> Any:
        checked = self.checked(request, draft, await self.names(request))
        return await self.pages.render(
            request,
            "role_form.html",
            status=status,
            **self.context(
                request, checked, editing=editing, status_problems=problems
            ),
        )

    async def preview(self, request: Request) -> Any:
        pages = self.pages
        if not pages.whoever(request).administrator:
            return await pages.forbid(request, Right.MANAGE_ROLES)
        form = await request.form()
        draft = parse(form, form.getlist)
        checked = self.checked(request, draft, await self.names(request))
        return await pages.render(
            request,
            "_role_live.html",
            answer=True,
            **self.context(request, checked),
        )

    async def save(
        self, request: Request, accounts: Accounts, form: Any
    ) -> Any:
        draft = parse(form, form.getlist)
        if not draft.login_in_form and draft.notebook and draft.name:
            known = await accounts.roles_by_name()
            before = known.get(draft.name)
            if isinstance(before, AccessRole) and before.notebook_login:
                draft.notebook_login = before.notebook_login
        editing = draft.name if draft.replace else None
        checked = self.checked(request, draft, await self.names(request))
        if checked.problems or checked.role is None:
            return await self.page(request, draft, editing=editing, status=400)
        try:
            await self.write(request, accounts, draft)
        except (AccessError, NotFoundError, JournalError) as problem:
            return await self.page(
                request,
                draft,
                editing=editing,
                problems=[describe_error(problem)],
                status=400,
            )
        flash = "updated" if draft.replace else "created"
        return RedirectResponse(
            link(request, "/admin/roles", [("flash", flash)]),
            status_code=303,
        )

    async def write(
        self, request: Request, accounts: Accounts, draft: Draft
    ) -> None:
        """Save the role. A change of the rights or of the collections is one
        entry of the edit log, written before the change, with the values
        before and after; the right to the direct notebook goes through its
        own entries."""
        pages = self.pages
        who = pages.whoever(request)
        known = await accounts.roles_by_name()
        before = known.get(draft.name)
        made = draft.role()
        if before is not None and not isinstance(before, AccessRole):
            raise AccessError(
                f"'{draft.name}' is a built-in role and cannot be changed",
                hint="Choose another name for your own role.",
            )
        # refused before any log entry
        replace_hint = "Open it with Change to edit it."
        await accounts.check_role_write(
            made, replace=draft.replace, replace_hint=replace_hint
        )
        if not draft.login_in_form and before is not None:
            # a form without the field keeps the login the role has while it
            # holds the right
            made = made.model_copy(
                update={
                    "notebook_login": before.notebook_login
                    if draft.notebook
                    else None
                }
            )
        if before is not None:
            made = made.model_copy(update={"description": before.description})
        pages.check_not_my_role(request, draft.name, made, before)
        pages.check_may_give(request, before)
        had = before is not None and right_held(before)
        pages.check_may_give(
            request,
            made,
            to_me=(
                draft.notebook
                and not had
                and draft.name in {r.name for r in who.roles}
            ),
        )

        async def save() -> None:
            await self.journal_changes(
                request,
                made,
                before,
                accounts,
                replace=draft.replace,
                replace_hint=replace_hint,
            )

        await with_notebook_right(
            pages.logger_for(request),
            had=had,
            gets=draft.notebook,
            kind="role",
            target=draft.name,
            change=save,
        )

    async def journal_changes(
        self,
        request: Request,
        made: AccessRole,
        before: AccessRole | None,
        accounts: Accounts,
        *,
        replace: bool = False,
        replace_hint: str | None = None,
    ) -> None:
        """Save the role. Each part that the save changes (the rights, the
        collections, the administration rights, the use by tokens) is one
        entry of the edit log with its value before and after, all written
        by the one `logged` around the one write. A save that changes nothing
        writes no entry."""

        async def write(
            action: str, detail: Mapping[str, Any], change: Any
        ) -> None:
            await self.pages.logged(request, action, detail, change)

        await logged_together(
            write,
            role_entries(before, made),
            lambda: accounts.create_role(
                made, replace=replace, replace_hint=replace_hint
            ),
        )


def right_held(role: Role) -> bool:
    """Whether a role holds the direct notebook."""
    return Right.NOTEBOOK in role.rights
