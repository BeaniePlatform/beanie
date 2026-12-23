"""
The tools of the MCP server, independent of any protocol library.

Four general tools cover the work instead of one tool per operation:

- `describe`: what exists and how to ask (database, collections, how to write
  a query, recipes, saved queries, the active limits),
- `query`: any read, written as a MongoDB aggregation pipeline, a recipe or a
  saved query,
- `saved`: keep, list, show and delete named queries,
- `change`: insert, change, update, delete and restore in the ways `query`
  and `object` (the steps of `_vocabulary.WRITE_STEPS`), only where your
  rights allow it.

Every tool takes and returns plain JSON-able dictionaries. A refused or
invalid request is an answer (`{"ok": false, "error": ..., "hint": ...}`),
never an exception, so the model can read what to change and try again.
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter, ValidationError

from beanie._codec.ejson import to_ejson
from beanie._modes import Mode, Way
from beanie._odm.utils.close_match import close_match, close_text
from beanie._odm.utils.error_text import public_parts, scrub_public_text
from beanie._rights_patterns import Matcher
from beanie.exceptions import (
    AccessError,
    ExternalError,
    HookError,
    JournalError,
    QueryError,
    QueryStoreUnavailableError,
    RevisionChangedError,
    StoredValueError,
    ToolArgumentError,
    ToolError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._principal import Principal
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._service import DataService, WriteResult
from beanie.platform.explore._code import read_code
from beanie.platform.explore._errors import suggestion
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._recipes import RecipeBook, builtin_recipes
from beanie.platform.explore._spec import SHAPE, parse_query
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp._code_help import code_page, code_summary
from beanie.platform.mcp._models_help import model_page, models_page
from beanie.platform.mcp._summary import summarize
from beanie.platform.mcp._vocabulary import (
    CHANGE_ARGUMENTS as CHANGE_ARGUMENTS,
)
from beanie.platform.mcp._vocabulary import (
    TOPICS,
    Step,
    StepName,
    change_description,
    describe_description,
    step_names,
    steps_for,
    steps_of,
    writes_page,
)
from beanie.platform.mcp._vocabulary import (
    step_arguments as step_arguments,
)

log = logging.getLogger("beanie.platform.mcp")

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

SAVED_ACTIONS = ("list", "show", "save", "delete")
# how a source of a query is called in a refusal
_SOURCE_NOUNS = {
    "code": "the code",
    "recipe": "the recipe",
    "saved": "the saved query",
}


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    schema: dict[str, Any]
    handler: Handler
    writes: bool = False


def _text(arguments: Mapping[str, Any], key: str, tool: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value:
        raise ToolArgumentError(
            f"{tool} needs '{key}' as text",
            argument=key,
            hint=f'Add "{key}" to the arguments.',
        )
    return value


def _documents(arguments: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The `documents` of an insert, each an object."""
    documents = arguments.get("documents")
    if not isinstance(documents, list):
        raise ToolArgumentError(
            "insert needs 'documents' as a list",
            argument="documents",
            hint='Pass "documents" as a list, for example [{"name": "ann"}].',
        )
    if not all(isinstance(item, Mapping) for item in documents):
        raise ToolArgumentError(
            "insert needs every document as an object",
            argument="documents",
            hint='For example {"documents": [{"name": "ann"}]}.',
        )
    return documents


def _mapping(
    arguments: Mapping[str, Any], key: str, tool: str
) -> dict[str, Any]:
    value = arguments.get(key)
    if not isinstance(value, dict):
        raise ToolArgumentError(
            f"{tool} needs '{key}' as an object",
            argument=key,
            hint=f'Add "{key}" to the arguments.',
        )
    return value


def _unset_names(arguments: Mapping[str, Any]) -> list[str]:
    """The fields a call asks to remove with `$unset` (a write by object
    cannot do that)."""
    update = arguments.get("update")
    unset = update.get("$unset") if isinstance(update, dict) else None
    return [str(name) for name in unset] if isinstance(unset, dict) else []


EXAMPLES: list[dict[str, Any]] = [
    {
        "question": "revenue and order count per plan, biggest first",
        "query": {
            "collection": "orders",
            "pipeline": [
                {
                    "$group": {
                        "_id": "$plan",
                        "orders": {"$sum": 1},
                        "revenue": {"$sum": "$amount"},
                    }
                },
                {"$sort": {"revenue": -1}},
            ],
        },
    },
    {
        "question": "orders per month with the customer country",
        "query": {
            "collection": "orders",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "customers",
                        "localField": "customer_id",
                        "foreignField": "_id",
                        "as": "customer",
                    }
                },
                {"$unwind": "$customer"},
                {
                    "$group": {
                        "_id": {
                            "month": {
                                "$dateTrunc": {
                                    "date": "$created_at",
                                    "unit": "month",
                                }
                            },
                            "country": "$customer.country",
                        },
                        "orders": {"$sum": 1},
                    }
                },
            ],
        },
    },
    {
        "question": "the 10 most common statuses",
        "query": {
            "collection": "orders",
            "pipeline": [{"$sortByCount": "$status"}, {"$limit": 10}],
        },
    },
    {
        "question": "orders since a date, written as extended JSON",
        "query": {
            "collection": "orders",
            "pipeline": [
                {
                    "$match": {
                        "created_at": {
                            "$gte": {"$date": "2024-01-01T00:00:00Z"}
                        }
                    }
                },
                {"$count": "orders"},
            ],
        },
    },
    {
        "question": "running total of daily revenue",
        "query": {
            "collection": "orders",
            "pipeline": [
                {
                    "$group": {
                        "_id": {
                            "$dateTrunc": {
                                "date": "$created_at",
                                "unit": "day",
                            }
                        },
                        "revenue": {"$sum": "$amount"},
                    }
                },
                {
                    "$setWindowFields": {
                        "sortBy": {"_id": 1},
                        "output": {
                            "running": {
                                "$sum": "$revenue",
                                "window": {
                                    "documents": ["unbounded", "current"]
                                },
                            }
                        },
                    }
                },
            ],
        },
    },
]

CODE_HELP = code_summary()

LANGUAGE_TEXT = (
    "Write your question as a MongoDB aggregation pipeline ('collection' "
    "and 'pipeline'): it is the default form of this tool. Beanie or Frame "
    "code in 'code' is one more way: it is read as text, never run, and the "
    "answer shows the pipeline it gave. Use the code when its steps are "
    "shorter than the stages (explode, time_bucket, pivot, window columns) "
    "or when you know the Beanie models."
)

SHAPE_TEXT = (
    "A query is "
    + SHAPE
    + ": the collection to read, a MongoDB aggregation pipeline, and an "
    'optional "limit" for the rows returned. Write dates as extended JSON, '
    '{"$date": "2024-01-31T00:00:00Z"}, and ids as {"$oid": "..."}; the '
    "answers use the same form."
)


QUERY_PROPERTIES: dict[str, Any] = {
    "collection": {
        "type": "string",
        "description": "the collection to read, with a pipeline",
    },
    "pipeline": {
        "type": "array",
        "items": {"type": "object"},
        "description": "MongoDB aggregation stages, the default form of a "
        "query",
    },
    "code": {
        "type": "string",
        "description": "one more way: Beanie or Frame code, read as "
        "text and never run, for example "
        'frame("orders").filter({"plan": "pro"}).group_by("country")'
        ".agg(n=Count())",
    },
    "limit": {"type": "integer", "minimum": 1},
    "show": {
        "type": "object",
        "description": "how the client should draw the answer, never "
        'changes the data: {"as": "table"}, {"as": "documents"}, or '
        '{"as": "bars" or "line", "x": <field>, "y": <field>}',
    },
}


_MATCHERS = TypeAdapter(tuple[Matcher, ...])

_AUTH_TEXT = {
    "stdio": "not needed: the client that started this process is the user",
    "local": "none (local mode): anyone who can reach this loopback address "
    "may use it",
    "server": "a token for every client, tied to a user and a role",
}


class Toolbox:
    def __init__(
        self,
        service: DataService,
        *,
        runner: QueryRunner | None = None,
        store: QueryStore | None = None,
        recipes: RecipeBook | None = None,
        models: Mapping[str, type[Any]] | None = None,
        auth: str | None = None,
        mode_note: str | None = None,
        owner_name: str | None = None,
        admin: bool = False,
        owner: str | None = None,
        principal: Principal | None = None,
    ) -> None:
        # who asks: the one object that every rule function and right check
        # receives, the one the toolbox was built with; the local mode
        # has the owner
        self.principal = principal
        # who the saved queries are kept for: the id of the person (`local`
        # in the local mode); `owner_name` is the name to show with them
        self.owner = owner
        self.auth = auth
        self.owner_name = owner_name
        self.admin = admin
        self.mode_note = mode_note
        self.service = service
        self.store = store or QueryStore()
        self.runner = runner or QueryRunner(service)
        self.recipes = recipes or builtin_recipes()
        self.models = dict(models or {})

    # ----------------------------------------------------------------- tools

    def tools(self) -> list[Tool]:
        tools = [
            self._describe_tool(),
            self._query_tool(),
            self._saved_tool(),
        ]
        if self._steps():
            tools.insert(3, self._change_tool())
        return tools

    async def call(self, name: str, arguments: Any) -> dict[str, Any]:
        await self.store.refresh()
        tools = {tool.name: tool for tool in self.tools()}
        tool = tools.get(name)
        if tool is None:
            return _failure(
                f"there is no tool '{name}'" + suggestion(name, tools),
                "Tools: " + ", ".join(tools),
            )
        if not isinstance(arguments, dict):
            return _failure(
                "the arguments must be an object",
                'For example {"topic": "database"}.',
            )
        refused = _refuse_arguments(tool, arguments)
        if refused is not None:
            return refused
        # a null is an argument that was left out, for every handler
        arguments = {k: v for k, v in arguments.items() if v is not None}
        try:
            result = await tool.handler(arguments)
        except (
            AccessError,
            QueryError,
            ToolError,
            HookError,
            JournalError,
            QueryStoreUnavailableError,
            RevisionChangedError,
            StoredValueError,
        ) as error:
            # the classes whose text a client may read; ToolError, a wrong
            # call that names no one argument, is shown too. The text is the
            # one the panel shows:
            # redacted and bounded. A journal that cannot be written says
            # that nothing was changed in its own text.
            if isinstance(error, JournalError | QueryStoreUnavailableError):
                # the cause (the driver's own text) stays in the log
                log.exception("the tool %s failed", name)
            message, hint = public_parts(error)
            return _failure(message, hint)
        except ExternalError as error:
            # the client sees the kind of the failure; the log has the rest
            log.exception("the tool %s failed", name)
            return _internal_failure(error)
        except Exception as error:
            log.exception("the tool %s failed", name)
            return _internal_failure(error)
        return {"ok": True, **result}

    # -------------------------------------------------------------- describe

    def _describe_tool(self) -> Tool:
        return Tool(
            "describe",
            describe_description(),
            {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "enum": [topic.name for topic in TOPICS],
                    },
                    "collection": {
                        "type": "string",
                        "description": "for topic 'collection'",
                    },
                    "model": {
                        "type": "string",
                        "description": "for topic 'models': one model in detail",
                    },
                    "recipe": {
                        "type": "string",
                        "description": "for topic 'recipes': one recipe in detail",
                    },
                },
            },
            self._describe,
        )

    async def _describe(self, arguments: dict[str, Any]) -> dict[str, Any]:
        topic = arguments.get("topic", "database")
        if topic == "database":
            return await self._database()
        if topic == "collection":
            return await self._collection(arguments)
        if topic == "query":
            return self._query_help()
        if topic == "models":
            return await self._models(arguments)
        if topic == "code":
            return code_page()
        if topic == "recipes":
            return self._recipes(arguments)
        if topic == "saved":
            return {"queries": await self.saved_list()}
        if topic == "policy":
            return self._policy()
        if topic == "writes":
            return writes_page(
                self._steps(),
                self.service.run_hooks & await self._open_collections(),
            )
        names = [known.name for known in TOPICS]
        raise _unknown(
            f"unknown topic {topic!r}",
            "topic",
            topic,
            names,
            "Topics: " + ", ".join(names),
        )

    async def _database(self) -> dict[str, Any]:
        infos = await self.service.collections()
        open_names = {info.name for info in infos}
        collections = []
        for info in infos:
            collections.append(
                {
                    "name": info.name,
                    "documents": await self.service.listed_count(info.name),
                    "can": sorted(r.value for r in info.rights),
                }
            )
        return {
            "database": self.service.database.name,
            "mode": self.service.policy.mode.value,
            "collections": collections,
            "saved": [q["name"] for q in self._saved_rows(open_names)],
            "recipes": self.recipes.names(),
            "next": "describe with topic 'collection' shows the fields of "
            "one collection; topic 'models' lists the models of the "
            "application; topic 'query' explains how to query.",
        }

    async def _collection(self, arguments: dict[str, Any]) -> dict[str, Any]:
        name = _text(arguments, "collection", "describe")
        available = {
            info.name: info for info in await self.service.collections()
        }
        _require_collection(name, available)
        schema = await self.service.schema(name)
        summary = summarize(
            schema,
            sees=lambda other: other in available,
        )
        return {
            "collection": name,
            "documents": await self.service.estimated_count(name),
            "can": sorted(r.value for r in available[name].rights),
            **summary,
        }

    async def _models(self, arguments: dict[str, Any]) -> dict[str, Any]:
        waiting = await self.service.not_created(
            {m.beanie_model.collection_name for m in self.models.values()}
        )
        readable = self._readable_models(
            await self._open_collections() | waiting
        )
        name = arguments.get("model")
        if name is None:
            return models_page(readable, self.service.run_hooks, waiting)
        if name not in readable:
            raise _unknown(
                f"there is no model '{name}'",
                "model",
                str(name),
                readable,
                "Models: " + (", ".join(sorted(readable)) or "none"),
            )
        return model_page(name, readable[name], readable)

    def _query_help(self) -> dict[str, Any]:
        policy = self.service.policy
        return {
            "language": LANGUAGE_TEXT,
            "shape": SHAPE_TEXT,
            "gate": [
                "JavaScript ($where, $function, $accumulator) is always "
                "refused, at any depth.",
                "$out and $merge are always refused: a read never writes.",
                "Stages that read the server itself ($currentOp, "
                "$listSessions, $changeStream, ...) are refused.",
                "$lookup, $unionWith and $graphLookup stay in this database "
                "and cannot reach denied collections.",
                f"At most {policy.max_pipeline_stages} stages in a pipeline.",
            ],
            "limits": {
                "default_limit": policy.default_limit,
                "max_limit": policy.max_limit,
                "max_time_ms": policy.max_time_ms,
            },
            "examples": copy.deepcopy(EXAMPLES),
            "code": copy.deepcopy(CODE_HELP),
            "notes": [
                "Use limit to bound the rows returned; answers say whether "
                "they were truncated or sampled.",
                'Add "plan_only": true to see the pipeline and its cost '
                "without running it.",
                "A refusal names the stage and says what to change.",
                "In a pipeline, $count over no rows gives no row. Frame "
                "count() in code gives a row with 0 (and no row inside a "
                "facet branch).",
            ],
        }

    def _recipes(self, arguments: dict[str, Any]) -> dict[str, Any]:
        name = arguments.get("recipe")
        if name:
            return self.recipes.describe(name)
        return {
            "recipes": [
                {
                    "name": n,
                    "summary": self.recipes.get(n).summary,
                    "params": [p.name for p in self.recipes.get(n).params],
                }
                for n in self.recipes.names()
            ]
        }

    def _privileges_state(self) -> str:
        privileges = self.service.privileges
        if privileges.failed:
            return (
                "unknown: the check of the database user's privileges "
                "failed, only the mode limits what can be done"
            )
        if privileges.restricted:
            return "restricted: the database user's privileges are applied"
        return (
            "not restricted: the server reports no limits for this user "
            "(or does not check), only the mode limits what can be done"
        )

    def _policy(self) -> dict[str, Any]:
        policy = self.service.policy
        return {
            "mode": policy.mode.value,
            "limits": {
                "default_limit": policy.default_limit,
                "max_limit": policy.max_limit,
                "max_skip": policy.max_skip,
                "max_time_ms": policy.max_time_ms,
                "max_response_bytes": policy.max_response_bytes,
                "max_string_len": policy.max_string_len,
                "max_pipeline_stages": policy.max_pipeline_stages,
                "max_affected": policy.max_affected,
                "scan_warn_docs": policy.scan_warn_docs,
                "max_scan_docs": policy.max_scan_docs,
            },
            "privileges": self._privileges_state(),
            "auth": _AUTH_TEXT.get(self.auth or "", "not known"),
            "mode_note": self.mode_note,
            # the names of what is closed are for an administrator only
            **(
                {
                    "denied_collections": list(
                        _MATCHERS.dump_python(policy.collections_deny)
                    )
                }
                if self.admin
                else {}
            ),
            "allow_regex": policy.allow_regex,
        }

    # ----------------------------------------------------------------- query

    def _query_tool(self) -> Tool:
        return Tool(
            "query",
            "Read data. Write the question as a MongoDB aggregation pipeline: "
            "'collection' and 'pipeline', "
            + SHAPE
            + ". Beanie or Frame code in 'code' is one more way (read as "
            "text and never run; use the models that describe lists, or "
            "frame(\"collection\"); describe topic 'code' lists every step). "
            'Write dates as {"$date": '
            '"2024-01-31T00:00:00Z"}. '
            "JavaScript ($where, $function, $accumulator) is always refused; "
            "$out and $merge are always refused; "
            "joins stay in this database. Use "
            "'limit' to bound the rows and 'show' to say how to draw the answer "
            "(table, documents, bars, line). Other inputs: "
            "'recipe' with 'args' (a ready-made question such as "
            "top_values) or 'saved' (the name of a saved query). Answers "
            "include the pipeline that ran (and the Frame code for it), "
            "whether they are exact, and "
            "warnings. Use plan_only to see the cost first. To keep a "
            "query use the tool 'saved' with action 'save'. "
            "See describe topic 'query' for the rules and examples.",
            {
                "type": "object",
                "properties": {
                    **copy.deepcopy(QUERY_PROPERTIES),
                    "recipe": {"type": "string"},
                    "args": {"type": "object"},
                    "saved": {"type": "string"},
                    "plan_only": {"type": "boolean"},
                    "with_deleted": {
                        "type": "boolean",
                        "description": "also read the documents that a soft delete marked as deleted (they are left out by default)",
                    },
                },
            },
            self._query,
        )

    async def _resolve(
        self, arguments: Mapping[str, Any], tool: str
    ) -> dict[str, Any]:
        given = [
            k
            for k in ("collection", "code", "recipe", "saved")
            if arguments.get(k)
        ]
        if len(given) != 1:
            raise ToolError(
                f"{tool} needs exactly one of collection (with pipeline), "
                "code, recipe or saved",
                hint="Use 'collection' with 'pipeline' for a query, 'code' "
                "for Beanie or Frame code, 'recipe' with 'args' for a "
                "ready-made question, or 'saved' for a name.",
            )
        source = given[0]
        if source != "collection" and arguments.get("pipeline") is not None:
            noun = _SOURCE_NOUNS[source]
            raise ToolError(
                f"'pipeline' cannot be used together with {noun}",
                hint=f"Use 'pipeline' only with 'collection'; {noun} "
                "already gives the whole query.",
            )
        query = await self._query_of(source, arguments)
        # the bounds and the drawing hint of the request, for every source
        for key in ("limit", "show"):
            if arguments.get(key) is not None:
                query[key] = arguments[key]
        try:
            json.dumps(query, allow_nan=False)
        except ValueError as error:
            # the answer repeats the query as JSON, which has no infinity
            # or NaN: refuse before the query runs, not after it was audited
            raise ToolError(
                "the query holds a number that JSON cannot carry (an "
                "infinity or NaN, for example 1e999)",
                hint="Use a finite number, or leave the condition out.",
            ) from error
        return query

    async def _query_of(
        self, source: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        if source == "collection":
            return {
                key: arguments[key]
                for key in ("collection", "pipeline")
                if arguments.get(key) is not None
            }
        if source == "code":
            models = self._readable_models(await self._open_collections())
            return read_code(arguments["code"], models=models).stored()
        if source == "recipe":
            args = arguments.get("args") or {}
            if not isinstance(args, dict):
                raise ToolArgumentError(
                    "'args' must be an object",
                    argument="args",
                    hint='Pass "args" as an object, for example '
                    + json.dumps(self.recipes.get(arguments["recipe"]).example)
                    + ".",
                )
            return self.recipes.expand(arguments["recipe"], args)
        return self.store.get(
            arguments["saved"],
            user=self.owner,
            admin=self.admin,
            on=await self._open_collections(),
        )

    def _readable_models(self, open_names: set[str]) -> dict[str, type[Any]]:
        """The models of the collections the reader may use: the names of
        the others are not shown, in a list or in a refusal."""
        return {
            name: model
            for name, model in self.models.items()
            if model.beanie_model.collection_name in open_names
        }

    def _python_of(self, arguments: dict[str, Any], parsed: Any) -> str:
        """The Frame code shown with an answer: the text of the recipe when
        the query was asked by a recipe, else the code printed from the
        pipeline."""
        if arguments.get("recipe"):
            return self.recipes.python(
                arguments["recipe"], arguments.get("args") or {}
            )
        return to_python(parsed)

    async def _query(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = await self._resolve(arguments, "query")
        parsed = parse_query(query)
        python = (
            arguments["code"]
            if arguments.get("code")
            else self._python_of(arguments, parsed)
        )
        if arguments.get("plan_only"):
            planned = await self.runner.plan(
                query, with_deleted=bool(arguments.get("with_deleted"))
            )
            return {
                "query": planned.query.to_dict(),
                "python": python,
                "cost": planned.cost.to_dict() if planned.cost else None,
                "warnings": list(
                    planned.cost.warnings if planned.cost else ()
                ),
            }
        result = await self.runner.run(
            query, with_deleted=bool(arguments.get("with_deleted"))
        )
        data = result.to_dict()
        data["python"] = python
        return data

    # ----------------------------------------------------------------- saved

    def _saved_tool(self) -> Tool:
        return Tool(
            "saved",
            "Manage saved query definitions only (does not modify or delete "
            "documents in any collection). Keep, list, show and delete named "
            "query templates; run one with the query tool and 'saved'. "
            "Actions: list, show (name), save (name with collection and "
            "pipeline, or recipe and args), delete (name — removes only the "
            "saved query definition, never collection documents).",
            {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(SAVED_ACTIONS),
                        "description": "list, show, save, or delete a saved "
                        "query definition (delete removes only the saved "
                        "query template, never documents in a collection)",
                    },
                    "name": {"type": "string"},
                    **copy.deepcopy(QUERY_PROPERTIES),
                    "recipe": {"type": "string"},
                    "args": {"type": "object"},
                    "description": {"type": "string"},
                },
                "required": ["action"],
            },
            self._saved,
            writes=True,
        )

    async def _open_collections(self) -> set[str]:
        """The collections this reader may see; the names of the others are
        never shown."""
        return set(await self.service.collection_names())

    async def saved_list(self) -> list[dict[str, Any]]:
        """The saved queries this reader may see: own ones, all for an
        administrator, and only on collections the reader can see."""
        return self._saved_rows(await self._open_collections())

    def _saved_rows(self, open_names: set[str]) -> list[dict[str, Any]]:
        found = []
        for row in self.store.entries(
            user=self.owner, admin=self.admin, on=open_names
        ):
            shown = {
                "name": row["address"],
                "description": row["description"],
                "collection": row["collection"],
            }
            if self.admin:
                shown["owner"] = row["owner_label"]
            found.append(shown)
        return found

    async def saved_exists(self, name: str) -> bool:
        """Whether the current owner already has a saved query named `name`,
        refreshing from the backing store first."""
        await self.store.refresh(0)
        open_names = await self._open_collections()
        return any(
            row["name"] == name
            for row in self.store.entries(
                user=self.owner, admin=False, on=open_names
            )
        )

    async def _saved(self, arguments: dict[str, Any]) -> dict[str, Any]:
        action = arguments.get("action")
        if action == "list":
            return {"queries": await self.saved_list()}
        if action == "show":
            return self.store.describe(
                _text(arguments, "name", "saved"),
                user=self.owner,
                admin=self.admin,
                on=await self._open_collections(),
            )
        if action == "save":
            name = _text(arguments, "name", "saved")
            query = await self._resolve(arguments, "saved")
            open_names = await self._open_collections()
            parsed = parse_query(query)
            for read in parsed.reads:
                _require_collection(read, open_names)
            self.service.require_query(parsed.collection, parsed.reads)
            await self.service.save_saved_query(
                self.store,
                name=name,
                query=query,
                collection=parsed.collection,
                description=arguments.get("description"),
                owner=self.owner,
                owner_name=self.owner_name,
                on=open_names,
            )
            return {"saved_as": name}
        if action == "delete":
            name = _text(arguments, "name", "saved")
            open_names = await self._open_collections()
            await self.service.delete_saved_query(
                self.store,
                name=name,
                owner=self.owner,
                admin=self.admin,
                on=open_names,
            )
            return {"deleted": name}
        raise _unknown(
            f"unknown action {action!r}",
            "action",
            str(action),
            SAVED_ACTIONS,
            "Actions: " + ", ".join(SAVED_ACTIONS),
        )

    # ---------------------------------------------------------------- change

    def _change_tool(self) -> Tool:
        steps = self._steps()
        return Tool(
            "change",
            change_description(steps),
            {
                "type": "object",
                "properties": {
                    "way": {
                        "type": "string",
                        "enum": [
                            way.value for way in Way if steps_of(way, steps)
                        ],
                    },
                    "step": {"type": "string", "enum": step_names(steps)},
                    "collection": {"type": "string"},
                    "documents": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "step insert: the documents to insert",
                    },
                    "filter": {
                        "type": "object",
                        "description": "a MongoDB filter",
                    },
                    "update": {
                        "type": "object",
                        "description": "way query, step update: operators "
                        "such as $set",
                    },
                    "set": {
                        "type": "object",
                        "description": "way object, step change: field and "
                        "new value",
                    },
                    "many": {"type": "boolean"},
                    "expected_count": {"type": "integer"},
                    "dry_run": {"type": "boolean"},
                    "hard": {
                        "type": "boolean",
                        "description": "step delete: remove the documents for good. Without it a model with soft delete only marks them as deleted",
                    },
                },
                "required": ["way", "step", "collection"],
            },
            self._change,
            writes=True,
        )

    def _steps(self) -> tuple[Step, ...]:
        """What `change` does in this mode: the steps its rights allow."""
        return steps_for(self.service.policy.rights_anywhere())

    async def _change(self, arguments: dict[str, Any]) -> dict[str, Any]:
        steps = self._steps()
        way = self._way(arguments, steps)
        step = self._step(arguments, way, steps)
        self._check_step_arguments(step, arguments)
        collection = _text(arguments, "collection", "change")
        options: dict[str, Any] = {"dry_run": bool(arguments.get("dry_run"))}
        try:
            if step.name is StepName.INSERT:
                outcome = await self.service.insert(
                    collection, _documents(arguments), **options
                )
            else:
                options["many"] = bool(arguments.get("many"))
                options["expected_count"] = arguments.get("expected_count")
                outcome = await self._change_by_filter(
                    way, step, collection, arguments, options
                )
        except ValidationError as error:
            # the model refused a document: the client reads the field and
            # pydantic's message (never the refused input; a message that a
            # validator of the model writes itself is shown as written)
            raise ToolArgumentError(
                describe_error(error),
                argument="set"
                if step.name is StepName.CHANGE
                else "documents",
                hint="Correct the fields named and send the request again.",
            ) from error
        return {
            "operation": outcome.operation,
            "way": outcome.way.value,
            "matched": outcome.matched,
            "affected": outcome.affected,
            "dry_run": outcome.dry_run,
            "ids": to_ejson(outcome.ids),
            "notes": list(outcome.notes),
            "cost": outcome.cost.to_dict() if outcome.cost else None,
            "warnings": [
                *(outcome.cost.warnings if outcome.cost else ()),
                *outcome.warnings,
            ],
        }

    def _way(self, arguments: Mapping[str, Any], steps: Sequence[Step]) -> Way:
        offered = [way.value for way in Way if steps_of(way, steps)]
        given = arguments.get("way")
        if given not in offered:
            raise _unknown(
                f"unknown way {given!r}"
                if given is not None
                else "change needs 'way'",
                "way",
                str(given),
                offered,
                "Ways: " + ", ".join(offered),
            )
        return Way(given)

    def _step(
        self, arguments: Mapping[str, Any], way: Way, steps: Sequence[Step]
    ) -> Step:
        offered = steps_of(way, steps)
        given = arguments.get("step")
        for step in steps:
            if step.way is way and step.name == given:
                return step
        raise _unknown(
            f"unknown step {given!r} for the way '{way.value}'"
            if given is not None
            else "change needs 'step'",
            "step",
            str(given),
            offered,
            f"Steps of the way '{way.value}': " + ", ".join(offered),
        )

    @staticmethod
    def _check_step_arguments(
        step: Step, arguments: Mapping[str, Any]
    ) -> None:
        """Refuse any argument that `step` does not use, from the shared
        `step_arguments` table."""
        if step.name is StepName.CHANGE:
            removed = _unset_names(arguments)
            if removed:
                raise ToolArgumentError(
                    "; ".join(DataService.removal_problems(removed)),
                    argument="update",
                    hint=DataService.REMOVAL_HINT,
                )
        allowed = step_arguments(step.name)
        for name, value in arguments.items():
            if value is not None and name not in allowed:
                raise ToolArgumentError(
                    f"step '{step.name}' does not use '{name}'",
                    argument=name,
                    hint=(
                        f"Remove '{name}'. Arguments for step "
                        f"'{step.name}': " + ", ".join(allowed) + "."
                    ),
                )

    async def _change_by_filter(
        self,
        way: Way,
        step: Step,
        collection: str,
        arguments: Mapping[str, Any],
        options: dict[str, Any],
    ) -> WriteResult:
        filter = _mapping(arguments, "filter", "change")
        if step.name is StepName.UPDATE:
            return await self.service.update(
                collection,
                filter,
                _mapping(arguments, "update", "change"),
                **options,
            )
        if step.name is StepName.CHANGE:
            return await self.service.change(
                collection,
                filter,
                _mapping(arguments, "set", "change"),
                **options,
            )
        if step.name is StepName.RESTORE:
            return await self.service.restore(
                collection, filter, way=way, **options
            )
        return await self.service.delete(
            collection,
            filter,
            hard=bool(arguments.get("hard")),
            way=way,
            **options,
        )


def _require_collection(
    name: Any, available: Collection[str], *, argument: str = "collection"
) -> None:
    """Refuse a collection the reader may not use; one answer for a name
    that does not exist and one that is closed."""
    if name not in available:
        raise _unknown(
            f"there is no collection '{name}'",
            argument,
            str(name),
            available,
            "Collections: "
            + (", ".join(sorted(available)) or "none")
            + ". A collection is shown only with a model: give it with "
            "--models (make the models with `beanie generate models` or "
            "`beanie generate app`).",
        )


def _unknown(
    text: str,
    argument: str,
    word: str,
    choices: Iterable[str],
    hint: str,
) -> ToolArgumentError:
    """The error of a word that is not one of the choices: the close name is
    looked up once, and it is in the text and in `did_you_mean`."""
    close = close_match(word, choices)
    return ToolArgumentError(
        text + close_text(close),
        argument=argument,
        did_you_mean=close,
        hint=hint,
    )


# The flags, the numbers and the texts are checked here: they are the ones
# that read wrong without an error (`bool("false")`, `str(["a"])`). An object
# or a list is refused by the tool that reads it, with its own words.
@dataclass(frozen=True, slots=True)
class _Kind:
    types: tuple[type, ...]
    words: str
    tail: str = ""


_KINDS = {
    "boolean": _Kind(
        (bool,),
        "true or false",
        " (a flag is `true` or `false` without quotes)",
    ),
    "integer": _Kind((int,), "a whole number"),
    "string": _Kind((str,), "text"),
}


# An argument that a tool had and does not have any more, with what to do.
_MOVED = {
    "save_as": "To keep a query use the tool 'saved' with the action "
    "'save', a name and the same query.",
}


def _normal(name: str) -> str:
    return name.replace("_", "").replace("-", "").lower()


def _refuse_arguments(
    tool: Tool, arguments: Mapping[str, Any]
) -> dict[str, Any] | None:
    """A name the tool does not know, or a value of the wrong type, is
    refused. A string "false" must never read as true and an unknown name
    (`dryRun`) must never be dropped: both used to turn a dry run of a delete
    into a real one."""
    properties: Mapping[str, Any] = tool.schema.get("properties", {})
    for name, value in arguments.items():
        spec = properties.get(name)
        if spec is None:
            near = next(
                (
                    known
                    for known in properties
                    if _normal(known) == _normal(name)
                ),
                None,
            )
            if name in _MOVED:
                return _failure(
                    f"the tool '{tool.name}' has no argument '{name}'",
                    _MOVED[name],
                )
            return _failure(
                f"the tool '{tool.name}' has no argument '{name}'"
                + (
                    f"; did you mean '{near}'?"
                    if near
                    else suggestion(name, properties)
                ),
                "Arguments: " + ", ".join(properties) + ".",
            )
        if value is None:
            # some clients send null for an optional argument they leave out
            continue
        kind = _KINDS.get(spec.get("type", ""))
        if kind is None:
            continue
        right = isinstance(value, kind.types) and (
            kind.types == (bool,) or not isinstance(value, bool)
        )
        if not right:
            return _failure(
                f"'{name}' must be {kind.words}",
                f"Pass '{name}' as {kind.words}, not as another type"
                f"{kind.tail}.",
            )
    return None


def _failure(message: str, hint: str | None) -> dict[str, Any]:
    return {
        "ok": False,
        "error": scrub_public_text(message),
        "hint": scrub_public_text(hint) if hint else None,
    }


def _internal_failure(error: Exception) -> dict[str, Any]:
    """Never let a bug in a tool reach the protocol layer; say only what kind
    of failure it was."""
    return _failure(
        "the request could not be processed because of an internal "
        f"error ({type(error).__name__})",
        "Check the arguments against the tool's schema.",
    )


__all__ = ["Mode", "Tool", "Toolbox"]
