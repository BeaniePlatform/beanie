"""
The Security log: the entries about people, rights and the history itself,
newest first, for administrators only.

They are the `security` entries of the journal (account changes, approvals,
notebook rights, `history retain` runs). They never expire, so the page
reaches back as far as the service collection does; it lists the newest
`LIMIT` of them and says so when there are more.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import HTMLResponse

from beanie._text import shorten
from beanie.exceptions import JournalError
from beanie.platform.access import describe_error
from beanie.platform.access._journal import Journal, JournalEntry
from beanie.platform.admin._common import person_name
from beanie.platform.admin._pages import DAMAGED_ROW

if TYPE_CHECKING:
    from beanie.platform.admin._account_pages import AccountPages

LIMIT = 200
DETAIL_CHARS = 160  # characters of the detail of an entry shown in a row


def _detail(detail: dict[str, Any]) -> str:
    """The detail of an entry as `key: value` pairs, cut at `DETAIL_CHARS`."""
    text = ", ".join(f"{key}: {value}" for key, value in detail.items())
    return shorten(text, DETAIL_CHARS)


def _row(entry: JournalEntry, people: Mapping[str, str]) -> dict[str, str]:
    """One line of the page; a damaged row shows its id and nothing else."""
    if entry.damaged_row() is not None:
        return {
            "at": "unknown",
            "user": "",
            "via": "",
            "action": f"row {entry.damaged_row()}",
            "status": DAMAGED_ROW,
            "detail": "",
        }
    return {
        "at": entry.at.strftime("%Y-%m-%d %H:%M:%S"),
        "user": person_name(entry.user or "", people),
        "via": entry.via,
        "action": entry.action,
        "status": entry.status,
        "detail": _detail(entry.detail),
    }


class SecurityLogPages:
    """The handler of the page."""

    def __init__(self, pages: AccountPages) -> None:
        self.pages = pages

    async def refuse(self, request: Request) -> HTMLResponse:
        return await self.pages.render(
            request,
            "error.html",
            status=403,
            heading="This is for administrators",
            message="Only an administrator can read the security log.",
        )

    async def show(self, request: Request) -> Any:
        if not self.pages.whoever(request).administrator:
            return await self.refuse(request)
        accounts = await self.pages.accounts_for(request)
        if isinstance(accounts, HTMLResponse):
            return accounts
        people = await self.pages.state.names()
        journal = Journal(
            accounts.database, self.pages.state.config.service_collection
        )
        try:
            found = await journal.security_entries(limit=LIMIT + 1)
        except JournalError as problem:
            return await self.pages.render(
                request,
                "security_log.html",
                status=503,
                rows=[],
                more=False,
                limit=LIMIT,
                problems=[describe_error(problem)],
            )
        rows = [_row(entry, people) for entry in found[:LIMIT]]
        return await self.pages.render(
            request,
            "security_log.html",
            rows=rows,
            more=len(found) > LIMIT,
            limit=LIMIT,
            problems=[],
        )
