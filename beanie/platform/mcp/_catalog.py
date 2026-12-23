"""
MCP resources and prompts.

Resources are read-only documents a client can fetch without calling a tool:
the guide to writing a query, the limits in force, the collections with their
fields, the recipes and the saved queries. Prompts are ready-made starting
points: one for each recipe, and one for exploring a collection.

Nothing here reads data by itself. Every resource is produced by the same
`describe` tool the assistant would call, so denied
collections stay hidden, and a refused request is an error with the same
hint.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, unquote

from beanie._optional import missing

try:
    from mcp import types
    from mcp.shared.exceptions import MCPError
except ModuleNotFoundError as error:
    raise missing(error) from error

from beanie._odm.utils.error_text import public_text, scrub_public_text
from beanie.exceptions import AccessError, QueryError
from beanie.platform.explore._recipes import Recipe
from beanie.platform.mcp._toolbox import Toolbox

SCHEME = "beanie://"
JSON = "application/json"
EXPLORE = "explore"
INVALID_PARAMS = -32602
RESOURCE_NOT_FOUND = -32002
INVALID_REQUEST = -32600

_FIXED = {
    "query": ("describe", {"topic": "query"}),
    "policy": ("describe", {"topic": "policy"}),
    "collections": ("describe", {}),
}


def _mcp_error(code: int, message: str) -> MCPError:
    return MCPError(code, scrub_public_text(message))


def _answered(answer: dict[str, Any], what: str, code: int) -> dict[str, Any]:
    """The answer of a tool, or the refusal as an error that carries its
    text and its hint (`what` is the text when the answer has none)."""
    if answer.get("ok"):
        return answer
    message = str(answer.get("error", what))
    if answer.get("hint"):
        message += f" {answer['hint']}"
    raise _mcp_error(code, message)


class Catalog:
    def __init__(self, toolbox: Toolbox) -> None:
        self.toolbox = toolbox

    # ------------------------------------------------------------ resources

    async def resources(self) -> list[types.Resource]:
        found = [
            _resource(
                "query", "how to write a query, the gate rules, examples"
            ),
            _resource("policy", "what is allowed and the limits in force"),
            _resource("collections", "the collections you may use"),
        ]
        database = _answered(
            await self.toolbox.call("describe", {}),
            "cannot list the resources",
            INVALID_REQUEST,
        )
        for collection in database.get("collections", ()):
            name = collection["name"]
            found.append(
                _resource(
                    _path("collection", name),
                    f"fields, types and indexes of {name}",
                )
            )
        for name in self.toolbox.recipes.names():
            found.append(
                _resource(
                    _path("recipe", name),
                    self.toolbox.recipes.get(name).summary,
                )
            )
        # the same list the saved tool gives: own queries only, and none on a
        # collection the reader cannot see
        for item in await self.toolbox.saved_list():
            found.append(
                _resource(
                    _path("saved", item["name"]),
                    item["description"] or "a saved query",
                )
            )
        return found

    def templates(self) -> list[types.ResourceTemplate]:
        return [
            types.ResourceTemplate(
                name=kind,
                uri_template=f"{SCHEME}{kind}/{{name}}",
                description=text,
                mime_type=JSON,
            )
            for kind, text in (
                ("collection", "one collection and its fields"),
                ("saved", "one saved query"),
                ("recipe", "one recipe"),
            )
        ]

    async def read(self, uri: str) -> types.ReadResourceResult:
        tool, arguments = self._route(uri)
        answer = _answered(
            await self.toolbox.call(tool, arguments),
            f"cannot read {uri}",
            RESOURCE_NOT_FOUND,
        )
        text = json.dumps(answer, indent=2, allow_nan=False)
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(uri=uri, mime_type=JSON, text=text)
            ]
        )

    def _route(self, uri: str) -> tuple[str, dict[str, Any]]:
        if not uri.startswith(SCHEME):
            raise _mcp_error(
                INVALID_PARAMS,
                f"unknown resource {uri!r}; resources start with {SCHEME}",
            )
        path = uri[len(SCHEME) :]
        if path in _FIXED:
            tool, arguments = _FIXED[path]
            return tool, dict(arguments)
        kind, _, name = path.partition("/")
        if kind == "collection" and name:
            return "describe", {
                "topic": "collection",
                "collection": unquote(name),
            }
        if kind == "recipe" and name:
            return "describe", {"topic": "recipes", "recipe": unquote(name)}
        if kind == "saved" and name:
            return "saved", {"action": "show", "name": unquote(name)}
        raise _mcp_error(
            INVALID_PARAMS,
            f"unknown resource {uri!r}; known: query, policy, "
            "collections, collection/<name>, recipe/<name>, saved/<name>",
        )

    # -------------------------------------------------------------- prompts

    def prompts(self) -> list[types.Prompt]:
        found = [
            types.Prompt(
                name=EXPLORE,
                description="Get to know a collection and suggest questions "
                "to ask about it.",
                arguments=[
                    types.PromptArgument(
                        name="collection",
                        description="the collection to explore",
                        required=True,
                    )
                ],
            )
        ]
        for name in self.toolbox.recipes.names():
            recipe = self.toolbox.recipes.get(name)
            found.append(
                types.Prompt(
                    name=name,
                    description=recipe.summary,
                    arguments=[
                        types.PromptArgument(
                            name=param.name,
                            description=param.description or None,
                            required=param.required,
                        )
                        for param in recipe.params
                    ],
                )
            )
        return found

    def prompt(
        self, name: str, arguments: Mapping[str, str] | None
    ) -> types.GetPromptResult:
        given = dict(arguments or {})
        if name == EXPLORE:
            return _explore(given)
        if name not in self.toolbox.recipes.names():
            raise _mcp_error(
                INVALID_PARAMS,
                f"no prompt {name!r}; prompts: "
                + ", ".join([EXPLORE, *self.toolbox.recipes.names()]),
            )
        recipe = self.toolbox.recipes.get(name)
        args = _typed(recipe, given)
        try:
            # Expanding now makes a wrong argument an error here, not later.
            self.toolbox.recipes.expand(name, args)
        except (AccessError, QueryError) as error:
            raise MCPError(INVALID_PARAMS, public_text(error)) from error
        call = json.dumps({"recipe": name, "args": args})
        return _message(
            recipe.summary,
            "Use the `query` tool with these arguments to answer: "
            f"{recipe.summary}.\n\n{call}\n\nThen explain the answer, "
            "including whether it is exact or sampled.",
        )


def _explore(given: dict[str, str]) -> types.GetPromptResult:
    collection = given.get("collection")
    if not collection:
        raise _mcp_error(INVALID_PARAMS, "the argument 'collection' is needed")
    return _message(
        f"Explore {collection}",
        "Call the `describe` tool with topic 'collection' and collection "
        f"'{collection}' to see its fields. Then use the `query` tool to "
        "look at a few documents and the most common values of the main "
        "fields, and suggest three useful questions to ask about this data.",
    )


def _path(kind: str, name: str) -> str:
    """The address part of a named resource: the name is percent-encoded, so
    a space, a slash or a percent sign in it stays one name."""
    return f"{kind}/{quote(name, safe='')}"


def _resource(path: str, description: str) -> types.Resource:
    return types.Resource(
        name=unquote(path),
        uri=f"{SCHEME}{path}",
        description=description,
        mime_type=JSON,
    )


def _message(description: str, text: str) -> types.GetPromptResult:
    return types.GetPromptResult(
        description=description,
        messages=[
            types.PromptMessage(
                role="user", content=types.TextContent(type="text", text=text)
            )
        ],
    )


def _typed(recipe: Recipe, given: Mapping[str, str]) -> dict[str, Any]:
    """Prompt arguments arrive as text; whole numbers become numbers."""
    ints = {param.name for param in recipe.params if param.kind == "int"}
    typed: dict[str, Any] = {}
    for key, value in given.items():
        if key in ints:
            try:
                typed[key] = int(value)
            except ValueError as error:
                raise _mcp_error(
                    INVALID_PARAMS,
                    f"'{key}' must be a whole number, got {value!r}",
                ) from error
        else:
            typed[key] = value
    return typed
