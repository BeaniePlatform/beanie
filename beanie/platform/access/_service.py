"""
The one place that touches the database.

Everything an agent or a web page asks of the data goes through
`DataService`. Reads are limited and shaped. Writes are checked
against the mode, the database user's privileges and the number of documents
they would change before anything happens. Every call, allowed or refused,
produces an audit event.

Writes count the matching documents first and then write, so the count is a
guard against mistakes, not a transaction: documents added in between can
still be matched.
"""

from __future__ import annotations

import copy
import re
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeVar, cast

from pymongo.asynchronous.command_cursor import AsyncCommandCursor
from pymongo.asynchronous.cursor import AsyncCursor
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import (
    ExecutionTimeout,
    PyMongoError,
)

from beanie._codec.ejson import from_ejson
from beanie._modes import Way
from beanie._odm import binding
from beanie._odm.privileges import Privileges
from beanie._odm.queries.capabilities import allows
from beanie._odm.queries.commands import ExplainVerbosity
from beanie._odm.queries.scope import (
    deleted_key_of,
    scope_stages,
)
from beanie._pipeline import name_of, pipeline_sources, source_of
from beanie._rights import WRITE_RIGHTS, Right
from beanie._sensitive import hidden_paths
from beanie.database import Database
from beanie.exceptions import (
    AccessError,
    MalformedQueryError,
    PolicyError,
    QueryStoreUnavailableError,
)
from beanie.platform.access._audit import AuditSink
from beanie.platform.access._audited import audited
from beanie.platform.access._cost_gate import (
    check_skip,
    explain_pipeline,
)
from beanie.platform.access._ejson import coerce_ids
from beanie.platform.access._journal import Actor, JournalStore
from beanie.platform.access._policy import Policy, missing_tool_error
from beanie.platform.access._response import ResponseShaper
from beanie.platform.access._results import (
    CollectionInfo,
    Explained,
    Page,
    WriteResult,
)
from beanie.platform.access._scoped import scoped_find
from beanie.platform.access._shape import (
    _id_kind,
    _overlap,
    _read_detail,
    _sort_spec,
    _updated_paths,
)
from beanie.platform.access._trail import Trail
from beanie.platform.access._validate import (
    validate_filter,
    validate_pipeline,
    validate_projection,
)
from beanie.platform.access._writes import (
    Writes,
)
from beanie.platform.explore import parse_query
from beanie.platform.introspection._heuristics import (
    mark_paths,
    mark_sensitive,
)
from beanie.platform.introspection._inspector import (
    _read_indexes,
    _read_search_indexes,
)
from beanie.platform.introspection._ir import CollectionSchema, TypeRef
from beanie.platform.introspection._models import from_models

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany
    from beanie.documents import Document
    from beanie.platform.explore._store import QueryStore

_T = TypeVar("_T")

# Stages that pass on the documents with their `_id` as it is.
_KEEPS_IDS = frozenset(
    {"$match", "$sort", "$limit", "$skip", "$sample", "$lookup", "$unset"}
)


class DataService:
    REMOVAL_HINT = (
        "A write by object assigns values. To remove a field, write by "
        'query: way "query", step "update" with {"$unset": {"field": ""}}.'
    )

    @staticmethod
    def removal_problems(names: Iterable[str]) -> list[str]:
        """The refusal of a write by object that would remove fields, one
        line for each name: the MCP server says it in these words."""
        return [
            f"{name}: a field cannot be removed here; clear its value instead"
            for name in names
        ]

    def __init__(
        self,
        database: AsyncDatabase[Any],
        policy: Policy | None = None,
        *,
        privileges: Privileges | None = None,
        audit: AuditSink | None = None,
        user: str | None = None,
        models: Mapping[str, type[Document]],
        run_hooks: Collection[str] = (),
        journal: JournalStore | None = None,
        actor: Actor | None = None,
    ) -> None:
        self.user = user
        # the journal of the changes: when there is one, every write
        # that is really made writes its entry first and closes it after, and
        # a journal that cannot be written means the write is not made
        self.journal = journal
        self.actor = actor or Actor()
        # The class of each modeled collection, by collection name: every
        # write goes through the model (revision, cache reset), and a
        # collection that is not here cannot be written. A child of a class
        # family stands for its root: the root is the model of the
        # collection and each document is written as the class it names.
        self.models: dict[str, type[Document]] = {
            name: binding.root_of(model) for name, model in models.items()
        }
        # Collections of models with soft delete: a delete there marks the
        # rows and a read leaves the marked rows out. Each has the
        # stored name of its mark; the models are the one source.
        self.soft_delete: dict[str, str] = {
            name: deleted_key_of(model)
            for name, model in self.models.items()
            if binding.has_soft_delete(model)
        }
        # the collections whose hooks the person turned on
        # ([collections.NAME] run_hooks): a write by object runs hooks only here
        self.run_hooks = frozenset(run_hooks)
        # A collection that has no model is invisible: not listed, not read,
        # not joined.
        self.database = database
        self._version: tuple[int, ...] | None = None
        # the handle of the database: the ODM calls of this service run in it
        self.handle = Database(database)
        self.policy = policy or Policy()
        self.privileges = privileges or Privileges()
        self.schemas = self._declared_schemas()
        self.audit = audit

    # ------------------------------------------------------------ plumbing

    def for_request(
        self,
        *,
        user: str | None = None,
        actor: Actor | None = None,
        journal: JournalStore | None = None,
    ) -> DataService:
        """
        A copy of this service for one request. `user` is who the audit names
        for the copy (this service's own user when not given). The copy shares
        the schemas and the policy with this one.
        """
        clone = copy.copy(self)
        if user is not None:
            clone.user = user
        if actor is not None:
            clone.actor = actor
        if journal is not None:
            clone.journal = journal
        return clone

    def _query(
        self,
        collection: str,
        filter: Mapping[str, Any],
        *,
        with_deleted: bool,
        **options: Any,
    ) -> FindMany[Any]:
        """The query of the model of a collection for a read of this service:
        the rows of the whole class family, the rows a soft delete marked
        only with `with_deleted`, under the time limit of the policy. Call
        it after `_require`: a collection without a model is refused there."""
        return scoped_find(
            self.database,
            self.models[collection],
            filter,
            with_deleted=with_deleted,
            max_time_ms=self.policy.max_time_ms,
            **options,
        )

    def _scope_of(
        self, collection: str | None, with_deleted: bool
    ) -> list[dict[str, Any]]:
        """The `$match` that leaves out of a joined collection the rows its
        model scopes out: the rows of a class no model of the family knows,
        and the rows a soft delete marked unless `with_deleted` (none for a
        join that names no collection)."""
        if collection not in self.models:
            return []
        return scope_stages(
            self.models[collection],
            with_children=True,
            with_deleted=with_deleted,
        )

    def _scoped_joins(
        self, stages: list[dict[str, Any]], with_deleted: bool
    ) -> list[dict[str, Any]]:
        """The pipeline with the rows the model of each collection it joins
        from scopes out left out, sub-pipelines included."""
        found: list[dict[str, Any]] = []
        for stage in stages:
            name, spec = next(iter(stage.items()), (None, None))
            if name == "$lookup" and isinstance(spec, Mapping):
                found.append({name: self._lookup_scoped(spec, with_deleted)})
            elif name == "$unionWith":
                found.append(self._union_scoped(spec, with_deleted))
            elif name == "$graphLookup" and isinstance(spec, Mapping):
                found.append({name: self._graph_scoped(spec, with_deleted)})
            elif name == "$facet" and isinstance(spec, Mapping):
                found.append(
                    {
                        name: {
                            key: self._scoped_joins(list(sub), with_deleted)
                            if isinstance(sub, list)
                            else sub
                            for key, sub in spec.items()
                        }
                    }
                )
            else:
                found.append(stage)
        return found

    def _lookup_scoped(
        self, spec: Mapping[str, Any], with_deleted: bool
    ) -> dict[str, Any]:
        """A `$lookup` that joins the scoped rows only. The scope goes into
        the `pipeline` of the join, also for the form with `localField` and
        `foreignField` (a server of 5.0 or later takes both)."""
        body = dict(spec)
        sub = body.get("pipeline")
        if isinstance(sub, list):
            sub = self._scoped_joins(list(sub), with_deleted)
        scope = self._scope_of(name_of(body.get("from")), with_deleted)
        if scope or sub is not None:
            body["pipeline"] = [*scope, *(sub or [])]
        return body

    def _union_scoped(self, spec: Any, with_deleted: bool) -> dict[str, Any]:
        if isinstance(spec, str):
            body: dict[str, Any] = {"coll": spec}
        elif isinstance(spec, Mapping):
            body = dict(spec)
        else:
            return {"$unionWith": spec}
        sub = body.get("pipeline")
        sub = (
            self._scoped_joins(list(sub), with_deleted)
            if isinstance(sub, list)
            else []
        )
        scope = self._scope_of(name_of(body.get("coll")), with_deleted)
        sub = [*scope, *sub]
        if sub or isinstance(spec, Mapping):
            body["pipeline"] = sub
            return {"$unionWith": body}
        return {"$unionWith": spec}

    def _graph_scoped(
        self, spec: Mapping[str, Any], with_deleted: bool
    ) -> dict[str, Any]:
        body = dict(spec)
        scope = self._scope_of(name_of(body.get("from")), with_deleted)
        if not scope:
            return body
        live = scope[0]["$match"]
        existing = body.get("restrictSearchWithMatch")
        body["restrictSearchWithMatch"] = (
            {"$and": [dict(existing), live]} if existing else live
        )
        return body

    def _modeled(self, collection: str) -> bool:
        return collection in self.models

    def _granted(self, collection: str) -> dict[str, frozenset[Right]] | None:
        return self.privileges.granted(
            self.database.name, [collection], self.soft_delete
        )

    def rights(self, collection: str) -> frozenset[Right]:
        """
        What this service may do with a collection, as rights: the data
        rights of the policy, with the real rights of the database login.
        A collection without a model gives none; a read-only model (such
        as a `View`) holds no write rights.
        """
        model = self.models.get(collection)
        if model is None:
            return frozenset()
        held = self.policy.rights_of(collection, self._granted(collection))
        if not allows(model, "write"):
            held = held.difference(WRITE_RIGHTS)
        return held

    @staticmethod
    def _no_model(collection: str) -> PolicyError:
        return PolicyError(
            f"the collection '{collection}' has no model",
            hint="A collection without a model is not shown: give its "
            "Document class with --models (make the models once with "
            "`beanie generate models` or `beanie generate app`).",
        )

    @staticmethod
    def _read_only_view(model: type[Document]) -> PolicyError:
        return PolicyError(
            f"{model.__name__} is a view, and a view is read only: a "
            "write is not allowed on it",
            hint="Write to the source collection of the view, and read "
            f"the view with {model.__name__}.find().",
        )

    def _require(self, collection: str, right: Right) -> None:
        # the policy speaks first, so a collection it closes is refused the
        # same way whether it has a model or not
        self.policy.require(collection, right, self._granted(collection))
        model = self.models.get(collection)
        if model is None:
            raise self._no_model(collection)
        if right in WRITE_RIGHTS and not allows(model, "write"):
            raise self._read_only_view(model)

    def require_right(self, collection: str, right: Right) -> None:
        """Require `right` on `collection` (shared by Admin and MCP)."""
        self._require(collection, right)

    @staticmethod
    def missing_tool(right: Right) -> PolicyError:
        """Refusal when a person does not hold a tool-level right."""
        return missing_tool_error(right)

    def require_read(self, collection: str) -> None:
        """Require View on `collection` (shared by MCP saved queries and Admin
        query pages so both enforce the exact same rule)."""
        self._require(collection, Right.READ)

    def require_query(
        self, collection: str, reads: Iterable[str] = ()
    ) -> None:
        """Require Query on `collection` and View on every collection the query
        reads (shared by Admin analysis/query save and MCP saved queries)."""
        self._require(collection, Right.QUERY)
        self._require(collection, Right.READ)
        for name in reads:
            self._require(name, Right.READ)

    async def audit_saved(
        self,
        action: str,
        collection: str,
        detail: Mapping[str, Any],
        write: Callable[[], Awaitable[None]],
    ) -> None:
        """Audit a saved-query mutation (create, overwrite, or delete) in the
        edit log, closing the entry as failed on query/store errors as well as
        access/DB."""
        await audited(
            self.journal,
            user=self.user,
            action=action,
            collection=collection,
            doc_ids=[],
            detail=detail,
            write=write,
            affected=lambda _: 1,
            catch=(
                AccessError,
                MalformedQueryError,
                QueryStoreUnavailableError,
                PyMongoError,
            ),
            via=self.actor.via,
            token=self.actor.token,
        )

    async def save_saved_query(
        self,
        store: QueryStore,
        *,
        name: str,
        query: Mapping[str, Any],
        collection: str,
        description: str | None,
        owner: Any,
        owner_name: str | None,
        on: Collection[str],
    ) -> None:
        """Save (create or overwrite) a saved query through the shared edit-log
        path (Rule 2b: used by Admin query/analysis pages and MCP)."""
        parse_query(query).require_read_only()
        validate_pipeline(query.get("pipeline", ()), self.policy)
        await store.refresh(0)
        overwriting = any(
            row["name"] == name
            for row in store.entries(user=owner, admin=False, on=on)
        )

        async def do_save() -> None:
            await store.asave(
                name,
                query,
                description,
                user=owner,
                owner_name=owner_name,
                on=on,
            )

        await self.audit_saved(
            "saved_save",
            collection,
            {
                "name": name,
                "collection": collection,
                "overwrite": overwriting,
            },
            do_save,
        )

    async def delete_saved_query(
        self,
        store: QueryStore,
        *,
        name: str,
        owner: Any,
        admin: bool,
        on: Collection[str],
    ) -> None:
        """Delete a saved query through the shared edit-log path (Rule 2b: used
        by Admin query pages and MCP)."""
        await store.refresh(0)
        target = store.describe(name, user=owner, admin=admin, on=on)

        async def do_delete() -> None:
            await store.adelete(name, user=owner, admin=admin, on=on)

        await self.audit_saved(
            "saved_delete",
            str(target["query"].get("collection", "")),
            {"name": target["name"], "owner": target["owner"]},
            do_delete,
        )

    def _known_fields(self, collection: str) -> list[str] | None:
        schema = self.schemas.get(collection)
        if schema is None:
            return None
        return [field.name for field in schema.root.fields]

    def _declared_schemas(self) -> dict[str, CollectionSchema]:
        """The schema each model declares, by collection name: the fields and
        id type the filters are read by, with the sensitivity hint carried
        down to the fields inside a sensitive one (a hint for the
        description, nothing is hidden). A root and the classes
        below it are one collection."""
        found: dict[str, CollectionSchema] = {}
        for name, model in self.models.items():
            members = self._family(model)
            schema = from_models(members).collections[0]
            root = mark_sensitive(schema.root, ())
            found[name] = replace(
                schema, root=mark_paths(root, hidden_paths(model))
            )
        return found

    def declared(self, collection: str) -> CollectionSchema:
        """The schema the model of a collection declares: no read of the
        database, so the indexes are not in it (`schema` reads them). A
        collection the service may not read, or that has no model, is
        refused."""
        self._require(collection, Right.READ)
        schema = self.schemas.get(collection)
        if schema is None:
            raise self._no_model(collection)
        return schema

    def id_type(self, collection: str) -> tuple[TypeRef, ...]:
        """The id type the model of a collection declares. A collection the
        service may not read, or that has no model, is refused."""
        return self.declared(collection).id_type

    async def schema(self, collection: str) -> CollectionSchema:
        """
        The schema of a collection: the fields and types its model declares,
        with the indexes the server has (the figures are read, not guessed).
        A collection the service may not read, or that has no model, is
        refused.
        """

        async def run() -> CollectionSchema:
            declared = self.declared(collection)
            if declared.kind == "view":
                return declared
            notes: list[str] = []
            handle = self.database[collection]
            return replace(
                declared,
                indexes=await _read_indexes(handle, notes),
                search_indexes=await _read_search_indexes(handle, notes),
                notes=(*declared.notes, *notes),
            )

        return await self._audited("schema", collection, {}, run)

    def _require_reads(
        self, collection: str, pipeline: Sequence[Mapping[str, Any]]
    ) -> None:
        """The right to read the collection a pipeline runs on and every
        collection it joins from: a query or a write needs the view of the
        collection too (a collection without a model is refused with a
        hint)."""
        self._require(collection, Right.READ)
        for name in pipeline_sources(pipeline):
            self._require(name, Right.READ)

    def _id_kind_of(self, collection: str) -> str:
        return _id_kind(self.schemas.get(collection))

    def _filter(
        self, collection: str, filter: Mapping[str, Any] | None
    ) -> tuple[dict[str, Any], tuple[str, ...]]:
        if filter is not None and not isinstance(filter, Mapping):
            raise PolicyError(
                f"a filter must be an object, got {type(filter).__name__}",
                hint='For example {"status": "paid"}.',
            )
        prepared = coerce_ids(
            from_ejson(dict(filter or {})),
            self._id_kind_of(collection),
        )
        warnings = validate_filter(
            prepared, self.policy, known_fields=self._known_fields(collection)
        )
        return prepared, warnings

    def _trail(self) -> Trail:
        """The trail of this call: built from the user, actor, journal and
        audit this copy of the service has now."""
        return Trail(
            journal=self.journal,
            audit=self.audit,
            user=self.user,
            actor=self.actor,
            max_time_ms=self.policy.max_time_ms,
        )

    async def _journaled(
        self,
        action: str,
        collection: str,
        ids: Sequence[Any],
        detail: Mapping[str, Any],
        write: Callable[[], Awaitable[_T]],
        counted: Callable[[_T], tuple[int, Sequence[Any] | None]],
        partial: Callable[[Exception], tuple[int, Sequence[Any]] | None]
        | None = None,
        many: bool = False,
    ) -> _T:
        """The entry first, the write, the entry closed (see `Trail`)."""
        return await self._trail().journaled(
            action,
            collection,
            ids,
            detail,
            write,
            counted,
            partial=partial,
            many=many,
        )

    async def _audited(
        self,
        operation: str,
        collection: str | None,
        detail: Mapping[str, Any],
        action: Callable[[], Awaitable[_T]],
        affected: Callable[[_T], int | None] = lambda _: None,
        extra: Callable[[_T], Mapping[str, Any]] | None = None,
    ) -> _T:
        return await self._trail().audited(
            operation, collection, detail, action, affected, extra
        )

    # -------------------------------------------------------------- shaping

    def _page(
        self,
        shaper: ResponseShaper,
        limit: int,
        more: bool,
        notes: list[str],
        warnings: tuple[str, ...],
    ) -> Page:
        return Page(
            documents=shaper.documents,
            limit=limit,
            truncated=more or shaper.cut,
            notes=(*notes, *shaper.notes),
            warnings=warnings,
        )

    async def _read_page(
        self,
        cursor: AsyncCursor[Any] | AsyncCommandCursor[Any],
        size: int,
        notes: list[str],
        warnings: tuple[str, ...],
        *,
        whole_strings: bool,
    ) -> Page:
        """The page a cursor gives: it is read only as far as the page goes,
        one document past `size` (more rows exist) or up to the document the
        response limit cuts."""
        shaper = ResponseShaper(self.policy, whole_strings=whole_strings)
        more = False
        try:
            async for document in cursor:
                if len(shaper.documents) == size:
                    more = True
                    break
                if not shaper.add(document):
                    break
        finally:
            await cursor.close()
        return self._page(shaper, size, more, notes, warnings)

    # ---------------------------------------------------------------- reads

    def _usable(self, name: str) -> CollectionInfo | None:
        """The collection as this service may use it, None when the policy
        hides it or it holds no right on it: the one rule for what is listed
        and what is said to exist."""
        if not self._modeled(name) or not self.policy.collection_allowed(name):
            return None
        rights = self.rights(name)
        return CollectionInfo(name, rights) if rights else None

    async def _existing(self) -> set[str]:
        return set(await self.handle.collections())

    async def collections(self) -> list[CollectionInfo]:
        """The collections this service may use: the ones in the database and
        the ones a model waits for, which has no document yet."""
        names = await self._existing() | set(self.models)
        found = (self._usable(name) for name in sorted(names))
        return [info for info in found if info is not None]

    async def collection_names(self) -> list[str]:
        """The names of the collections this person may open, in the order
        `collections` lists them: the one place that says which collections a
        page or a tool may name. A database that cannot be read raises
        `PyMongoError`."""
        return [info.name for info in await self.collections()]

    async def not_created(self, names: Iterable[str]) -> frozenset[str]:
        """Of `names`, the collections that do not exist in the database yet
        and that this service may use (a model of one is set up and waits
        for its first document)."""
        existing = await self._existing()
        return frozenset(
            name
            for name in names
            if name not in existing and self._usable(name) is not None
        )

    async def _count_within_limit(
        self, collection: str, with_deleted: bool
    ) -> int | None:
        """The rows of the collection a read shows, or None when counting
        takes longer than the time limit of the policy."""
        try:
            return await self._query(
                collection, {}, with_deleted=with_deleted
            ).count()
        except ExecutionTimeout:
            return None

    async def server_version(self) -> tuple[int, ...]:
        """The version of the server of this database, read once."""
        if self._version is None:
            info = await self.handle.server_info()
            self._version = tuple(
                int(part) for part in re.findall(r"\d+", info.version)[:3]
            )
        return self._version

    async def listed_count(self, collection: str) -> int | None:
        """The number shown beside a collection in a list: the estimated
        count, or None where it is not known (the person holds a right on the
        collection but not View, or counting takes too long). The one rule
        for every list of collections, in the panel and in `describe`."""
        if Right.READ not in self.rights(collection):
            return None
        return await self.estimated_count(collection)

    async def estimated_count(
        self, collection: str, *, with_deleted: bool = False
    ) -> int | None:
        """
        A document count, cheap when it can be: from collection metadata. The
        metadata count cannot leave out the rows a soft delete marked, so for
        a collection of a model with soft delete the rows are counted with
        the filter instead (and the number is None when that takes longer
        than the time limit of the policy).
        """

        async def run() -> int | None:
            self._require(collection, Right.READ)
            if collection in self.soft_delete and not with_deleted:
                return await self._count_within_limit(collection, False)
            try:
                with self.handle:
                    return await self.models[collection].estimated_count(
                        max_time_ms=self.policy.max_time_ms
                    )
            except ExecutionTimeout:
                return None  # too slow is "not known"; nothing else is

        return await self._audited(
            "estimated_count", collection, {"with_deleted": with_deleted}, run
        )

    async def find(
        self,
        collection: str,
        filter: Mapping[str, Any] | None = None,
        *,
        projection: Mapping[str, Any] | None = None,
        sort: Mapping[str, int] | Sequence[Any] | None = None,
        limit: int | None = None,
        skip: int = 0,
        with_deleted: bool = False,
        whole_strings: bool = False,
    ) -> Page:
        """
        The documents that match. Strings longer than `Policy.max_string_len`
        are shortened, unless `whole_strings` is True (a file that is written
        whole, such as an export).
        """
        detail = _read_detail(
            filter=filter,
            projection=projection if isinstance(projection, Mapping) else None,
            sort=sort if isinstance(sort, Mapping) else None,
            limit=limit,
            skip=skip,
            with_deleted=with_deleted,
        )

        async def run() -> Page:
            self._require(collection, Right.READ)
            check_skip(self.policy, skip)
            size, note = self.policy.clamp_limit(limit)
            prepared, warnings = self._filter(collection, filter)
            order = _sort_spec(sort)
            shape = None
            if projection:
                if not isinstance(projection, Mapping):
                    validate_projection(projection, self.policy)  # refuses
                shape = from_ejson(dict(projection))
                warnings = (
                    *warnings,
                    *validate_projection(
                        shape,
                        self.policy,
                        known_fields=self._known_fields(collection),
                    ),
                )
            query = self._query(
                collection,
                prepared,
                with_deleted=with_deleted,
                ignore_cache=True,
            )
            if order:
                query = query.sort(order)
            # the rows of a find always have a cursor (`get_cursor` is typed
            # for the queries that may have none)
            cursor = cast(
                "AsyncCursor[Any]",
                await query.skip(skip).limit(size + 1).raw(shape).get_cursor(),
            )
            return await self._read_page(
                cursor,
                size,
                [note] if note else [],
                warnings,
                whole_strings=whole_strings,
            )

        return await self._audited(
            "find", collection, detail, run, lambda page: len(page.documents)
        )

    async def count(
        self,
        collection: str,
        filter: Mapping[str, Any] | None = None,
        *,
        with_deleted: bool = False,
    ) -> int:
        async def run() -> int:
            self._require(collection, Right.READ)
            prepared, _ = self._filter(collection, filter)
            return await self._query(
                collection,
                prepared,
                with_deleted=with_deleted,
                ignore_cache=True,
            ).count()

        return await self._audited(
            "count",
            collection,
            _read_detail(filter=filter, with_deleted=with_deleted),
            run,
            lambda n: n,
        )

    async def distinct(
        self,
        collection: str,
        key: str,
        filter: Mapping[str, Any] | None = None,
        *,
        with_deleted: bool = False,
    ) -> Page:
        async def run() -> Page:
            self._require(collection, Right.READ)
            prepared, warnings = self._filter(collection, filter)
            values = await self._query(
                collection, prepared, with_deleted=with_deleted
            ).distinct(key)
            limit = self.policy.max_limit
            notes = []
            if len(values) > limit:
                notes.append(f"showing {limit} of {len(values)} values")
            shaper = ResponseShaper(self.policy, whole_strings=False)
            for value in values[:limit]:
                if not shaper.add(value):
                    break
            return self._page(
                shaper, limit, len(values) > limit, notes, warnings
            )

        return await self._audited(
            "distinct",
            collection,
            {
                "key": key,
                **_read_detail(filter=filter, with_deleted=with_deleted),
            },
            run,
            lambda page: len(page.documents),
        )

    async def aggregate(
        self,
        collection: str,
        pipeline: Sequence[Mapping[str, Any]],
        *,
        limit: int | None = None,
        with_deleted: bool = False,
    ) -> Page:
        detail: dict[str, Any] = {
            "pipeline": pipeline,
            "with_deleted": with_deleted,
        }

        async def run() -> Page:
            self._require(collection, Right.QUERY)
            stages = self._stages(collection, pipeline)
            detail["pipeline"] = stages
            self._require_reads(collection, stages)
            warnings = validate_pipeline(
                stages,
                self.policy,
                known_fields=self._known_fields(collection),
                known_for=self._known_fields,
                database=self.database.name,
            )
            size, note = self.policy.clamp_limit(limit)
            stages = self._scoped_joins(stages, with_deleted)
            query = self._query(collection, {}, with_deleted=with_deleted)
            cursor = await query.aggregate(stages).get_cursor()
            return await self._read_page(
                cursor,
                size,
                [note] if note else [],
                warnings,
                whole_strings=False,
            )

        return await self._audited(
            "aggregate",
            collection,
            detail,
            run,
            lambda page: len(page.documents),
        )

    async def index_usage(self, collection: str) -> dict[str, tuple[int, Any]]:
        """
        How often each index of a collection was used since the server
        started: its name, and (uses, since when). This is the one door to the
        server statistics of indexes, for the panel; a client pipeline may not
        use `$indexStats`.
        """

        async def run() -> dict[str, tuple[int, Any]]:
            self._require(collection, Right.QUERY)
            with self.handle:
                entries = await self.models[collection].index_usage(
                    max_time_ms=self.policy.max_time_ms
                )
            usage: dict[str, tuple[int, Any]] = {}
            for entry in entries:
                accesses = entry.get("accesses", {})
                usage[entry["name"]] = (
                    int(accesses.get("ops", 0)),
                    accesses.get("since"),
                )
            return usage

        return await self._audited("index_usage", collection, {}, run, len)

    async def explain(
        self,
        collection: str,
        pipeline: Sequence[Mapping[str, Any]],
        *,
        with_deleted: bool = False,
        verbosity: ExplainVerbosity = "queryPlanner",
    ) -> Explained:
        """
        Ask the server how it would run a pipeline, without running it. The
        estimate counts the rows the pipeline reads: the rows a soft delete
        marked only with `with_deleted`.
        """

        detail: dict[str, Any] = {
            "pipeline": pipeline,
            "with_deleted": with_deleted,
        }

        async def run() -> Explained:
            self._require(collection, Right.QUERY)
            stages = self._stages(collection, pipeline)
            detail["pipeline"] = stages
            self._require_reads(collection, stages)
            validate_pipeline(
                stages,
                self.policy,
                known_fields=self._known_fields(collection),
                known_for=self._known_fields,
                database=self.database.name,
            )
            # the plan of the pipeline that runs, not of the one that was
            # asked for
            stages = self._scoped_joins(stages, with_deleted)
            (
                plan,
                documents,
                indexes,
                collection_documents,
                collection_indexes,
                extra_plans,
            ) = await explain_pipeline(
                self.handle,
                self.policy,
                self.models,
                collection,
                stages,
                with_deleted=with_deleted,
                verbosity=verbosity,
            )
            counted = (
                await self._count_within_limit(collection, False)
                if collection in self.soft_delete and not with_deleted
                else None
            )
            if counted is not None:
                # a count that took too long leaves the count of the
                # metadata: an upper bound
                documents = counted
                collection_documents = {
                    **collection_documents,
                    collection: documents,
                }
            return Explained(
                plan,
                documents,
                indexes,
                collection_documents=collection_documents,
                collection_indexes=collection_indexes,
                extra_plans=extra_plans,
            )

        return await self._audited(
            "explain",
            collection,
            detail,
            run,
        )

    def _stages(
        self, collection: str, pipeline: Sequence[Mapping[str, Any]]
    ) -> list[Any]:
        """The stages of a client pipeline, as the server reads them."""
        return self._coerced_pipeline(
            [
                from_ejson(
                    dict(stage) if isinstance(stage, Mapping) else stage
                )
                for stage in pipeline
            ],
            collection,
        )

    def _coerced_stage(
        self, stage: dict[str, Any], collection: str, *, ids_of: bool
    ) -> dict[str, Any]:
        """The stage with the ids of its $match turned into the id type of
        the collection it reads (when `ids_of`: the documents still have the
        `_id` of the collection), at every depth: a $facet reads the same
        documents, a $lookup or $unionWith reads the collection it names."""
        kind = self._id_kind_of(collection)
        for name, spec in list(stage.items()):
            if name == "$match" and isinstance(spec, Mapping) and ids_of:
                stage[name] = coerce_ids(spec, kind)
            elif name == "$facet" and isinstance(spec, Mapping):
                stage[name] = {
                    key: self._coerced_pipeline(sub, collection, ids_of)
                    for key, sub in spec.items()
                }
            elif name in ("$lookup", "$unionWith") and isinstance(
                spec, Mapping
            ):
                source = source_of(name, spec)
                sub = spec.get("pipeline")
                if isinstance(sub, list) and source is not None:
                    stage[name] = {
                        **spec,
                        "pipeline": self._coerced_pipeline(sub, source),
                    }
        return stage

    def _coerced_pipeline(
        self, pipeline: Any, collection: str, ids_of: bool = True
    ) -> Any:
        """The pipeline with the ids coerced up to the first stage that can
        change `_id` (a $group, $project, $replaceRoot, $unwind, ...): after
        it `_id` is not the id of the collection any more."""
        if not isinstance(pipeline, list):
            return pipeline
        coerced = []
        for stage in pipeline:
            if not isinstance(stage, dict):
                coerced.append(stage)
                continue
            coerced.append(
                self._coerced_stage(stage, collection, ids_of=ids_of)
            )
            ids_of = ids_of and next(iter(stage), "") in _KEEPS_IDS
        return coerced

    # --------------------------------------------------------------- writes

    async def insert(
        self,
        collection: str,
        documents: Sequence[Mapping[str, Any]],
        *,
        dry_run: bool = False,
    ) -> WriteResult:
        return await Writes(self).insert(
            collection, documents, dry_run=dry_run
        )

    async def update(
        self,
        collection: str,
        filter: Mapping[str, Any],
        update: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        """
        Change documents. `journal_detail` is extra text for the journal entry
        of this change (the panel adds the old and the new value of each
        field); it is value-free like the rest of the entry.
        """
        return await Writes(self).update(
            collection,
            filter,
            update,
            many=many,
            expected_count=expected_count,
            dry_run=dry_run,
            journal_detail=journal_detail,
        )

    async def validated_update(
        self,
        collection: str,
        filter: Mapping[str, Any],
        update: Mapping[str, Any],
        *,
        many: bool = True,
        expected_count: int | None = None,
        dry_run: bool = False,
        sort: Mapping[str, Any] | Sequence[Any] | None = None,
        skip: int = 0,
        limit: int | None = None,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        """
        Update documents inside a MongoDB transaction and validate every
        modified document against the collection's Beanie Document model,
        rolling back the transaction if any document fails validation.
        """
        return await Writes(self).validated_update(
            collection,
            filter,
            update,
            many=many,
            expected_count=expected_count,
            dry_run=dry_run,
            sort=sort,
            skip=skip,
            limit=limit,
            journal_detail=journal_detail,
        )

    async def delete(
        self,
        collection: str,
        filter: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        hard: bool = False,
        way: Way = Way.QUERY,
    ) -> WriteResult:
        """
        Delete documents, by query or (`way`) by object. In a collection of a model with soft delete the rows
        are only marked (under the delete key of the class), unless `hard` asks for a real delete,
        which also reaches the rows that are marked already. The journal
        entry of a delete of one document keeps the names of its fields
        (`detail.document`), never a value.
        """
        return await Writes(self).delete(
            collection,
            filter,
            many=many,
            expected_count=expected_count,
            dry_run=dry_run,
            hard=hard,
            way=way,
        )

    async def restore(
        self,
        collection: str,
        filter: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        way: Way = Way.QUERY,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        """
        Bring back documents a soft delete marked (the `restore` of the query
        of the model, or of each object): the mark is emptied and the
        revision is renewed.
        """
        return await Writes(self).restore(
            collection,
            filter,
            many=many,
            expected_count=expected_count,
            dry_run=dry_run,
            way=way,
            journal_detail=journal_detail,
        )

    async def change(
        self,
        collection: str,
        filter: Mapping[str, Any],
        values: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        """
        Change fields of documents by object: each document is loaded, gets
        the values and is written by its model (hooks, validation as the
        model sets it, revision check). The hooks run only where `run_hooks` is on.
        """
        return await Writes(self).change(
            collection,
            filter,
            values,
            many=many,
            expected_count=expected_count,
            dry_run=dry_run,
            journal_detail=journal_detail,
        )

    @staticmethod
    def _family(model: type[Document]) -> list[type[Document]]:
        """The classes a write to the collection of `model` may reach: the
        model and the children of its class family."""
        return [model, *binding.family_of(model).children.values()]

    def _delete_marks(self, collection: str) -> frozenset[str]:
        """The stored names of the soft-delete keys a document of
        `collection` may have: of every class of the family with soft delete,
        whatever its root says."""
        model = self.models.get(collection)
        if model is None:
            return frozenset()
        return frozenset(
            deleted_key_of(member)
            for member in self._family(model)
            if binding.has_soft_delete(member)
        )

    def _touches_delete_mark(
        self, collection: str, changes: Mapping[str, Any]
    ) -> bool:
        """Whether an update writes to a soft-delete key of `collection`."""
        return any(
            _overlap(path, mark)
            for mark in self._delete_marks(collection)
            for path in _updated_paths(changes)
        )

    def _keep_delete_mark_to_delete(
        self, collection: str, changes: Mapping[str, Any]
    ) -> None:
        """Marking or restoring a document of a class with soft delete is a
        delete, so it needs the delete right."""
        if self._touches_delete_mark(collection, changes):
            self._require(collection, Right.DELETE)
