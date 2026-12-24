"""
The chat panel: the assistant on every screen.

The panel is a fragment that the page loads when it is opened and replaces
after each question. A person has several chats, kept by the `ChatStore` of
the panel (in memory in the local run, in the database otherwise); the page
says which chat it shows in every form, so no process holds the choice.
Everything the assistant does goes through the data service of the person,
so their role decides what it can see and do.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse

from beanie._modes import RunMode
from beanie.exceptions import (
    AccessError,
    AssistantError,
    NotFoundError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._journal import Actor
from beanie.platform.admin._assistant import (
    CHAT_PROVIDERS,
    DEFAULT_MODELS,
    KEYLESS,
    MAX_PROMPT,
    MODES,
    Assistant,
    Chat,
    ModelFactory,
    context_line,
    default_model_factory,
    modes_for,
    page_context,
    writes_logged,
)
from beanie.platform.admin._assistant_off import ASSISTANT_ROUTES, off_notice
from beanie.platform.admin._chat_store import (
    ChatStore,
    keep,
    working,
)
from beanie.platform.admin._common import (
    Render,
    link,
    name_of,
    who,
    who_of,
)
from beanie.platform.admin._features import assistant_off
from beanie.platform.admin._keys import Secret
from beanie.platform.admin._security import SCOPE_PRINCIPAL
from beanie.platform.admin._shell import viewer_of
from beanie.platform.mcp._toolbox import Toolbox

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

NO_RIGHT = "Your role cannot change data"
NO_HISTORY = (
    "The edit log is off, so the assistant cannot change data. Turn the "
    "history on: AdminConfig(history=True), or history = true at the top of "
    "the config file."
)


def mode_notes(limit: int) -> dict[str, str]:
    """What each mode does, in words, for the panel."""
    return {
        "read": "Read: the assistant only reads. It cannot change anything. "
        "This is where every chat starts.",
        "write": "Write: every change is shown first and waits for you to "
        "approve it, one by one. Every change goes to the edit log.",
        "auto": "Auto: changes run without asking and go to the edit log. "
        "A change with no filter or of more than "
        f"{limit} documents, and a delete that cannot be undone, waits for "
        "you at the end of the answer.",
    }


def _pinned_provider(chat: Chat) -> str | None:
    """The provider a chat is already bound to, or None if the chat is empty."""
    if chat.provider and (chat.turns or chat.history or chat.waiting):
        return chat.provider
    return None


def _missing_key_message(provider: str) -> str:
    return (
        f"This chat is bound to {provider}, whose key is no longer "
        f"available. Add a key for {provider} on the Keys page, or start "
        "a new chat to use another provider."
    )


class AssistantPages:
    """The handlers of these pages, one method each."""

    def __init__(
        self,
        state: AdminState,
        render: Render,
        run: RunMode,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self.state = state
        self.render = render
        self.run = run
        self.model_factory = model_factory
        self.assistant = Assistant(
            model_factory=model_factory or default_model_factory,
            max_rows=int(state.config.analysis_max_rows),
            auto_limit=int(state.config.assistant_auto_limit),
        )

    def refuse(self, request: Request) -> HTMLResponse | None:
        off = assistant_off(
            self.state, self.run, request.scope.get(SCOPE_PRINCIPAL)
        )
        return None if off is None else off_notice(off.reason)

    async def setup(
        self,
        request: Request,
    ) -> tuple[set[str], Any, Toolbox, dict[str, str]] | HTMLResponse:
        refusal = self.refuse(request)
        if refusal is not None:
            return refusal
        service = await self.state.ensure(
            request, actor=Actor(via="assistant")
        )
        keys = self.state.keys
        if service is None:
            return HTMLResponse(
                '<p class="notice notice-danger" role="alert">'
                "The database cannot be reached.</p>",
                status_code=503,
            )
        principal = request.scope.get(SCOPE_PRINCIPAL)
        names = await service.collection_names()
        reachable = set(names)
        visible = {
            name: link(request, f"/c/{quote(name, safe='')}/analysis")
            for name in names
        }
        toolbox = Toolbox(
            service,
            store=self.state.saved_store(request),
            models={
                view.model.__name__: view.model
                for name, view in self.state.models.views.items()
                if name in reachable
            },
            auth=self.run if self.run is RunMode.SERVER else None,
            owner_name=name_of(request),
            owner=viewer_of(request)["user"],
            admin=bool(principal and principal.administrator),
        )
        allowed = modes_for(toolbox)
        request.state.chat_modes = allowed
        request.state.chat_why = (
            NO_HISTORY if not writes_logged(toolbox) else NO_RIGHT
        )
        return reachable, keys, toolbox, visible

    async def open_chat(
        self, request: Request, chat_id: str
    ) -> tuple[ChatStore, Chat]:
        """The chat the page names; the one used last when it names none; a
        new one (not saved yet) when there is none, or the one named is gone.
        A mode the role no longer allows is Read."""
        store = await self.state.chat_store()
        found = await store.get(who(request), chat_id or None)
        chat = found if found is not None else Chat()
        if chat.mode not in request.state.chat_modes:
            chat.mode = "read"
        return store, chat

    async def _available_providers(self, keys: Any, who: Any) -> list[str]:
        keyed = await keys.available(
            who, [p for p in CHAT_PROVIDERS if p not in KEYLESS]
        )
        return [p for p in CHAT_PROVIDERS if p in KEYLESS or p in keyed]

    async def settle(self, keys: Any, who: Any, chat: Chat) -> list[str]:
        """The providers the person can use, and a provider and model set.

        A chat that already has turns, history, or a waiting change stays
        bound to its provider even when that provider's key is gone, so
        opening the panel never silently rebinds it.
        """
        available = await self._available_providers(keys, who)
        if _pinned_provider(chat) is not None:
            return available
        if chat.provider not in available:
            chat.provider = available[0] if available else None
            chat.model = None
        if chat.provider and not chat.model:
            chat.model = DEFAULT_MODELS.get(chat.provider)
        return available

    @staticmethod
    def _select_provider_for_ask(
        chat: Chat,
        available: list[str],
        requested_provider: str,
        requested_model: str,
    ) -> str | None:
        """Apply or refuse the requested provider and model for an ask.

        Returns a user-facing error with a hint when the request must be
        refused, or None when `chat` is ready to run.
        """
        wanted = requested_provider.strip()
        wanted_model = requested_model.strip()[:100]
        pinned = _pinned_provider(chat)
        if pinned is not None:
            if wanted and wanted != pinned:
                return (
                    f"This chat is bound to {pinned} and cannot switch to "
                    f"{wanted}, because its history would be sent to "
                    f"{wanted}. Start a new chat to use another provider."
                )
            if pinned not in available:
                return _missing_key_message(pinned)
            if wanted_model:
                chat.model = wanted_model
            return None
        if wanted and wanted not in available:
            return (
                f"Provider {wanted!r} is not available. Choose one of the "
                "listed providers, or add a key on the Keys page."
            )
        previous_provider = chat.provider
        previous_model = chat.model
        if wanted and wanted != previous_provider:
            stale_models = {
                previous_model,
                DEFAULT_MODELS.get(previous_provider or ""),
            }
            chat.provider = wanted
            chat.model = (
                wanted_model
                if wanted_model and wanted_model not in stale_models
                else DEFAULT_MODELS.get(wanted)
            )
            return None
        if wanted_model:
            chat.model = wanted_model
        return None

    async def panel(
        self,
        request: Request,
        keys: Any,
        store: ChatStore,
        chat: Chat,
        *,
        problem: str | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        available = await self.settle(keys, who_of(request), chat)
        return await self.render(
            request,
            "_chat.html",
            status=status,
            fragment=True,
            chat=chat,
            chats=await store.sessions(who(request)),
            keeps=span_words(store.ttl),
            where=store.kept,
            turns=chat.turns,
            pending=chat.pending,
            can_approve="write" in request.state.chat_modes,
            chat_why=request.state.chat_why,
            providers=available,
            needs_key=(
                chat.provider not in KEYLESS
                and not any(p not in KEYLESS for p in available)
            ),
            problem=problem,
            max_prompt=MAX_PROMPT,
            defaults=DEFAULT_MODELS,
            keys_url=link(request, "/keys"),
            keyless=KEYLESS,
            modes=[
                {
                    "name": name,
                    "on": name == chat.mode,
                    "allowed": name in request.state.chat_modes,
                    "why": request.state.chat_why,
                }
                for name in MODES
            ],
            mode_notes=mode_notes(self.assistant.auto_limit),
        )

    async def key_for(self, keys: Any, who: Any, chat: Chat) -> Secret | None:
        if chat.provider in KEYLESS or chat.provider is None:
            return None
        found: Secret | None = await keys.resolve(who, chat.provider)
        return found

    async def show(self, request: Request, chat: str = "") -> Any:
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        _, keys, _, _ = found
        store, current = await self.open_chat(request, chat)
        return await self.panel(request, keys, store, current)

    async def context(self, request: Request, page_url: str = "") -> Any:
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        reachable = found[0]
        return await self.render(
            request,
            "_chat_context.html",
            fragment=True,
            ctx=context_line(page_url[:500], reachable),
        )

    async def ask(
        self,
        request: Request,
        text: str = Form(""),
        page_url: str = Form(""),
        selected: str = Form(""),
        provider: str = Form(""),
        model: str = Form(""),
        chat: str = Form(""),
    ) -> Any:
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        reachable, keys, toolbox, visible = found
        who_key = who_of(request)
        store, current = await self.open_chat(request, chat)
        busy = self.busy(current, store)
        if busy is not None:
            # before anything of the chat changes: the history with the data
            # must not go to another provider at the next decision
            return await self.panel(
                request, keys, store, current, problem=busy, status=400
            )
        available = await self.settle(keys, who_key, current)
        refusal_reason = self._select_provider_for_ask(
            current, available, provider, model
        )
        if refusal_reason is not None:
            return await self.panel(
                request,
                keys,
                store,
                current,
                problem=refusal_reason,
                status=400,
            )
        key = await self.key_for(keys, who_key, current)
        try:
            async with working(store, who(request), current):
                await self.assistant.ask(
                    current,
                    text,
                    toolbox=toolbox,
                    visible=visible,
                    key=key,
                    context=page_context(
                        page_url[:500], selected[:500], reachable
                    ),
                )
        except (AssistantError, AccessError, NotFoundError) as error:
            return await self.panel(
                request,
                keys,
                store,
                current,
                problem=describe_error(error),
                status=400,
            )
        return await self.panel(request, keys, store, current)

    async def decide(
        self,
        request: Request,
        verdict: str = Form(""),
        call: str = Form(""),
        chat: str = Form(""),
    ) -> Any:
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        _, keys, toolbox, visible = found
        who_key = who_of(request)
        store, current = await self.open_chat(request, chat)
        approve = verdict == "approve"
        if (
            approve
            and current.pending is not None
            and "write" not in request.state.chat_modes
        ):
            return await self.panel(
                request,
                keys,
                store,
                current,
                problem=(
                    f"This change cannot be approved any more "
                    f"({request.state.chat_why}). Reject it or ask an "
                    "administrator to restore your role."
                ),
                status=400,
            )

        if current.waiting and current.provider is not None:
            available = await self._available_providers(keys, who_key)
            if current.provider not in available:
                return await self.panel(
                    request,
                    keys,
                    store,
                    current,
                    problem=_missing_key_message(current.provider),
                    status=400,
                )

        async def persist_commit() -> None:
            await store.save(who(request), current)

        try:
            async with working(store, who(request), current):
                await self.assistant.decide(
                    current,
                    approve,
                    toolbox=toolbox,
                    visible=visible,
                    key=await self.key_for(keys, who_key, current),
                    call_id=call or None,
                    on_commit=persist_commit,
                )
        except (AssistantError, AccessError, NotFoundError) as error:
            return await self.panel(
                request,
                keys,
                store,
                current,
                problem=describe_error(error),
                status=400,
            )
        return await self.panel(request, keys, store, current)

    @staticmethod
    def busy(chat: Chat, store: ChatStore) -> str | None:
        """Why the chat cannot be changed now: a change waits for the person,
        or a question is being answered."""
        if chat.waiting:
            return "approve or refuse the change first"
        if chat.busy(store.now()):
            return "wait for the answer first"
        return None

    async def pick_mode(
        self,
        request: Request,
        mode: str = Form(""),
        chat: str = Form(""),
        agreed: str = Form(""),
    ) -> Any:
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        _, keys, _, _ = found
        store, current = await self.open_chat(request, chat)
        busy = self.busy(current, store)
        if busy is not None:
            # the answer to a change that waits runs in the mode it was asked
            # in: another mode would run it without the `change` tool
            return await self.panel(
                request, keys, store, current, problem=busy, status=400
            )
        if mode in request.state.chat_modes:
            if mode == "auto" and current.mode != "auto" and agreed != "yes":
                return await self.panel(
                    request,
                    keys,
                    store,
                    current,
                    problem="Auto mode is turned on only after you agree to "
                    "its warning. Press Auto and confirm.",
                    status=400,
                )
            current.mode = mode
        await keep(store, who(request), current)
        return await self.panel(request, keys, store, current)

    async def new(self, request: Request, chat: str = Form("")) -> Any:
        """Another chat, with the provider, model and mode of this one; the
        chats there are stay."""
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        _, keys, _, _ = found
        store, old = await self.open_chat(request, chat)
        fresh = Chat(provider=old.provider, model=old.model, mode=old.mode)
        await keep(store, who(request), fresh)
        return await self.panel(request, keys, store, fresh)

    async def drop(self, request: Request, chat: str = Form("")) -> Any:
        """Remove one chat. A chat a request runs on stays."""
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        _, keys, _, _ = found
        store = await self.state.chat_store()
        problem = None
        if not await store.drop(who(request), chat):
            problem = "That chat was not removed: it is gone or still working."
        store, shown = await self.open_chat(request, "")
        return await self.panel(
            request,
            keys,
            store,
            shown,
            problem=problem,
            status=400 if problem else 200,
        )

    async def clear(self, request: Request) -> Any:
        """Remove every chat of the person that no request runs on."""
        found = await self.setup(request)
        if isinstance(found, HTMLResponse):
            return found
        _, keys, _, _ = found
        store = await self.state.chat_store()
        await store.clear(who(request))
        store, shown = await self.open_chat(request, "")
        return await self.panel(request, keys, store, shown)


def span_words(span: dt.timedelta) -> str:
    """A time span in words for the panel: the largest whole unit."""
    seconds = int(span.total_seconds())
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds % size == 0:
            count = seconds // size
            return f"{count} {name}{'' if count == 1 else 's'}"
    return f"{seconds} seconds"


def add_assistant_routes(
    app: FastAPI,
    state: AdminState,
    render: Render,
    run: RunMode,
    model_factory: ModelFactory | None = None,
) -> None:
    pages = AssistantPages(state, render, run, model_factory)
    for method, path, name in ASSISTANT_ROUTES:
        getattr(app, method)(
            path, response_class=HTMLResponse, response_model=None
        )(getattr(pages, name))
