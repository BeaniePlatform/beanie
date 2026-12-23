"""
The Keys page: the provider keys of the person, from the environment and
typed for one session.

A key travels in a form, once. It is never put back into a page: not on an
error, not in a notice. The notices that come in an address are codes that
map to fixed texts. In the shared modes a key is accepted over HTTPS only (or
over plain HTTP when the operator set `insecure_cookies` in [tls]), and every
change is written to the edit log before it is made.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from beanie._modes import RunMode
from beanie.exceptions import JournalError, ProviderKeyError
from beanie.platform.access import describe_error
from beanie.platform.admin._common import Render, link, who, who_of
from beanie.platform.admin._features import assistant_off, feature_off
from beanie.platform.admin._keys import KEY_ID, ProviderKeys, Who
from beanie.platform.admin._security import SCOPE_PRINCIPAL

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

DONE = {
    "key-saved": "The key was saved.",
    "key-deleted": "The key was deleted.",
}


def channel_ok(scheme: str, run: RunMode, secure_cookies: bool) -> bool:
    """Whether a key may be sent here: not in the clear on a network."""
    return run is RunMode.LOCAL or scheme == "https" or not secure_cookies


def provider_name(text: str) -> str:
    """The provider as typed, in the form the keys are kept under."""
    return text.strip().lower()


def logged_provider(text: str) -> str:
    """A provider name for the edit log: a real one, or "?" (it may be a key)."""
    name = provider_name(text)
    return name if KEY_ID.match(name) else "?"


class KeyPages:
    """The handlers of these pages, one method each."""

    def __init__(
        self, state: AdminState, render: Render, run: RunMode
    ) -> None:
        self.state = state
        self.render = render
        self.run = run
        self.logged = run is not RunMode.LOCAL

    async def page(
        self,
        request: Request,
        *,
        problem: str | None = None,
        done: str | None = None,
        note: str | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        keys: ProviderKeys = self.state.keys
        all_rows = await keys.rows(who_of(request))
        configured = [
            row
            for row in all_rows
            if row.env_name or row.session_masked or row.unreadable
        ]
        providers = [row.provider for row in all_rows]
        return await self.render(
            request,
            "keys.html",
            status=status,
            tab="keys",
            problem=problem,
            done=note or DONE.get(done or ""),
            rows=configured,
            providers=providers,
            plain=not channel_ok(
                request.url.scheme, self.run, self.state.config.secure_cookies
            ),
        )

    async def audit(self, request: Request, action: str, **detail: str) -> Any:
        """Write the log entry before a change. Returns what to close later."""
        if not self.logged or self.state.journal is None:
            return None
        return await self.state.journal.begin(
            action=action,
            collection="",
            doc_ids=[],
            detail=detail,
            user=who(request),
        )

    async def close(self, entry: Any, ok: bool) -> None:
        if entry is not None and self.state.journal is not None:
            await self.state.journal.finish(entry, ok=ok, affected=0)

    async def guarded(
        self,
        request: Request,
        action: str,
        work: Callable[[ProviderKeys, Who], Awaitable[None]],
        done: str,
        *,
        sensitive: bool = True,
        **detail: str,
    ) -> Any:
        """Run one change: check the channel, log it, do it, say how it went."""
        if sensitive and not channel_ok(
            request.url.scheme, self.run, self.state.config.secure_cookies
        ):
            return await self.page(
                request,
                problem="A key is only accepted over HTTPS.",
                status=400,
            )
        try:
            entry = await self.audit(request, action, **detail)
        except JournalError as error:
            return await self.page(
                request, problem=describe_error(error), status=400
            )
        try:
            await work(self.state.keys, who_of(request))
        except ProviderKeyError as error:
            await self.close(entry, False)
            return await self.page(
                request, problem=describe_error(error), status=400
            )
        await self.close(entry, True)
        return RedirectResponse(
            link(request, "/keys", [("done", done)]), status_code=303
        )

    async def refuse(self, request: Request) -> HTMLResponse | None:
        """Refuse when the assistant is off or the person lacks its right."""
        off = assistant_off(
            self.state, self.run, request.scope.get(SCOPE_PRINCIPAL)
        )
        return (
            None
            if off is None
            else await feature_off(self.render, request, off)
        )

    async def keys_page(
        self, request: Request, done: str | None = None
    ) -> Any:
        refusal = await self.refuse(request)
        if refusal is not None:
            return refusal
        return await self.page(request, done=done)

    async def key_add(
        self,
        request: Request,
        provider: str = Form(""),
        key: str = Form(""),
    ) -> Any:
        refusal = await self.refuse(request)
        if refusal is not None:
            return refusal

        async def work(keys: ProviderKeys, who: Who) -> None:
            await keys.save(who, provider_name(provider), key)

        return await self.guarded(
            request,
            "key.add",
            work,
            "key-saved",
            provider=logged_provider(provider),
        )

    async def key_delete(
        self, request: Request, provider: str = Form("")
    ) -> Any:
        refusal = await self.refuse(request)
        if refusal is not None:
            return refusal

        async def work(keys: ProviderKeys, who: Who) -> None:
            await keys.delete(who, provider_name(provider))

        return await self.guarded(
            request,
            "key.delete",
            work,
            "key-deleted",
            sensitive=False,
            provider=logged_provider(provider),
        )


def add_key_routes(
    app: FastAPI, state: AdminState, render: Render, run: RunMode
) -> None:
    pages = KeyPages(state, render, run)
    app.get("/keys", response_class=HTMLResponse, response_model=None)(
        pages.keys_page
    )
    app.post("/keys/add", response_class=HTMLResponse, response_model=None)(
        pages.key_add
    )
    app.post("/keys/delete", response_class=HTMLResponse, response_model=None)(
        pages.key_delete
    )
