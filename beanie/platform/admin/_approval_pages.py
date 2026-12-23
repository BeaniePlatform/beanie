"""
The page of the people who wait for approval.

Only a person whose role holds `$admin:approve` sees it (an administrator
does not, unless the role names the right). Approve gives a role the approver
could give themselves; every decision is ONE entry of the edit log, written
before the change, and a decision that cannot be logged is not made. What
expires is removed when the list is read, with an entry of the user `system`.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from beanie._rights import Right
from beanie._time import utcnow
from beanie.auth import Role
from beanie.exceptions import (
    AccessError,
    JournalError,
    NotFoundError,
    PolicyError,
    RoleNotFoundError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._approvals import (
    REJECTED,
    WAITING,
    Approvals,
    Approver,
)
from beanie.platform.access._approvals import Request as Waiting
from beanie.platform.access._audited import audited
from beanie.platform.admin._common import link

if TYPE_CHECKING:
    from beanie.platform.admin._account_pages import AccountPages

FLASH = {
    "approved": "The person was let in.",
    "rejected": "The request was rejected.",
    "restored": "The request waits again.",
}
NO_LOG = (
    "the edit log is not available, so nothing was decided: a decision about "
    "who may come in is always written down"
)


class ApprovalPages:
    """The handlers of the page, one method each."""

    def __init__(self, pages: AccountPages) -> None:
        self.pages = pages

    # ---------------------------------------------------------- context

    def now(self) -> dt.datetime:
        return utcnow()

    def holder(self, request: Request) -> bool:
        return self.pages.whoever(request).holds(Right.APPROVE_ACCOUNTS)

    def approvals(self, accounts: Accounts) -> Approvals:
        config = self.pages.state.config
        return Approvals(
            accounts.database,
            config.service_collection,
            max_waiting=config.max_waiting,
            approval_days=config.approval_days,
            rejected_days=config.approval_rejected_days,
            around=self.expiring,
        )

    def approver(self, request: Request) -> Approver:
        who = self.pages.whoever(request)
        return Approver(uid=who.user_id, email=who.name)

    async def expiring(self, found: Waiting, delete: Any) -> bool:
        """What ran out is written down as the system BEFORE it is removed
        (the entry of the log first, then the removal)."""
        return bool(
            await audited(
                self.pages.state.journal,
                user="system",
                action="expire_account",
                collection="",
                doc_ids=[],
                detail=self.detail(found, status=found.status),
                write=delete,
                affected=lambda done: 1 if done else 0,
                security=True,
            )
        )

    @staticmethod
    def detail(found: Waiting, **more: Any) -> dict[str, Any]:
        """What an entry keeps: who asked and where from, never a token."""
        return {
            "provider": found.provider,
            "email": found.email,
            "request": found.id,
            "via": "panel",
            **more,
        }

    async def offered(
        self, request: Request, accounts: Accounts
    ) -> list[Role]:
        """The roles this approver could give themselves."""
        return [
            role
            for role in await accounts.roles()
            if not self.pages.give_problems(request, role)
        ]

    # ------------------------------------------------------------ pages

    async def page(
        self,
        request: Request,
        accounts: Accounts,
        *,
        problems: list[str] | None = None,
        status: int = 200,
        flash: str | None = None,
    ) -> HTMLResponse:
        approvals = self.approvals(accounts)
        now = self.now()
        roles = await self.offered(request, accounts)
        default = self.pages.state.config.approval_default_role
        names = [role.name for role in roles]
        chosen = default if default in names else ""
        return await self.pages.render(
            request,
            "approvals.html",
            status=status,
            waiting=await approvals.waiting(now=now),
            rejected=await approvals.rejected(now=now),
            roles=names,
            chosen=chosen,
            problems=problems or [],
            flash=FLASH.get(flash or ""),
            urls={
                key: link(request, f"/admin/approvals/{key}")
                for key in ("approve", "reject", "restore")
            },
        )

    async def show(self, request: Request, flash: str | None = None) -> Any:
        if not self.holder(request):
            return await self.refuse(request)
        accounts = await self.pages.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        return await self.page(request, accounts, flash=flash)

    async def refuse(self, request: Request) -> HTMLResponse:
        return await self.pages.render(
            request,
            "error.html",
            status=403,
            heading="This is for people who approve accounts",
            message="You need the right Approve accounts.",
        )

    def act(self, action: str) -> Any:
        async def handler(request: Request) -> Any:
            return await self.decide(request, action)

        return handler

    async def decide(self, request: Request, action: str) -> Any:
        if not self.holder(request):
            return await self.refuse(request)
        accounts = await self.pages.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        form = await request.form()
        approvals = self.approvals(accounts)
        who = self.approver(request)
        now = self.now()
        try:
            journal = self.pages.state.journal
            if journal is None:
                raise AccessError(
                    NO_LOG,
                    hint="Configure the edit log (the journal) of the panel, then decide again.",
                )
            target = str(form.get("id", ""))
            found = await approvals.check(
                target,
                who,
                now=now,
                status=REJECTED if action == "restore" else WAITING,
            )
            if action == "approve":
                role = str(form.get("role", ""))
                target_role = await self.check_role(request, accounts, role)

                async def approve_entry() -> None:
                    await audited(
                        journal,
                        user=self.pages.whoever(request).person_key,
                        action="approve_account",
                        collection="",
                        doc_ids=[],
                        detail=self.detail(found, role=role),
                        write=lambda: approvals.approve(
                            target, role, who, now=now
                        ),
                        affected=lambda _: 1,
                        security=True,
                    )

                await self.pages.with_notebook_grant(
                    request,
                    gets=self.pages.holds_notebook(target_role),
                    target=found.email,
                    change=approve_entry,
                )
            elif action == "reject":
                await audited(
                    journal,
                    user=self.pages.whoever(request).person_key,
                    action="reject_account",
                    collection="",
                    doc_ids=[],
                    detail=self.detail(found),
                    write=lambda: approvals.reject(target, who, now=now),
                    affected=lambda _: 1,
                    security=True,
                )
            else:
                await audited(
                    journal,
                    user=self.pages.whoever(request).person_key,
                    action="restore_account",
                    collection="",
                    doc_ids=[],
                    detail=self.detail(found),
                    write=lambda: approvals.restore(target, who, now=now),
                    affected=lambda _: 1,
                    security=True,
                )
        except (AccessError, NotFoundError, JournalError) as problem:
            return await self.page(
                request,
                accounts,
                problems=[describe_error(problem)],
                status=400,
            )
        done = {"approve": "approved", "reject": "rejected"}.get(
            action, "restored"
        )
        return RedirectResponse(
            link(request, "/admin/approvals", [("flash", done)]),
            status_code=303,
        )

    async def check_role(
        self, request: Request, accounts: Accounts, role: str
    ) -> Role:
        """The role must exist and be within what the approver may give."""
        known = await accounts.roles_by_name()
        if not role:
            raise AccessError(
                "choose a role before approving",
                hint="Roles: " + ", ".join(known) + ".",
            )
        if role not in known:
            raise RoleNotFoundError(
                f"there is no role '{role}'",
                hint="Roles: " + ", ".join(known) + ".",
            )
        target = known[role]
        problems = self.pages.give_problems(request, target)
        if problems:
            if self.pages.holds_notebook(target):
                self.pages.check_may_give(request, target, to_me=False)
            raise PolicyError(
                problems[0],
                hint="Ask a person who holds the rights, or choose rights that you hold.",
            )
        return target
