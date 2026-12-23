"""Update and delete in two steps: with a criterion on a field of a linked
document, and with sort, skip or limit.

The filter of a write cannot join another collection, so a criterion such as
`Order.customer.city == "Oslo"` could not be sent to MongoDB as it is. And an
update or a delete of the driver has no sort, skip or limit. In both cases the
write first reads the ids of the documents that the query selects (the same
read as `find(...)` with the same options), then runs the update or the delete
by those ids. A selection without links also keeps the filter of the user in
the write, so a document that stopped matching between the steps is not
changed. Between the two steps the data can change: a document can be added,
changed, removed or unlinked. The two steps are not atomic; see
docs/odm/atomicity.md.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.queries.commands import (
    AggregateCommand,
    FindCommand,
    run_aggregate,
    run_find,
)
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.driver_options import (
    for_read_command,
)
from beanie.exceptions import QueryError

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany


# The walk goes into the operators whose value is a filter again and into
# nothing else. The operand of a comparison (`$eq`, `$in`, a plain
# value) is data: a dict there can hold any key, also a dotted one.


def filter_children(key: Any, value: Any) -> list[Any]:
    """The parts of the value of `key` that are filters themselves: the
    clauses of a logical operator, the filter inside `$not` or
    `$elemMatch` of a field. The one walk of the resolver and of the
    questions below."""
    if not isinstance(key, str):
        return []
    if key in ("$and", "$or", "$nor"):
        return list(value) if isinstance(value, list | tuple) else []
    if key in ("$not", "$elemMatch"):
        return [value]
    if key.startswith("$") or not isinstance(value, Mapping):
        return []
    # a field: its value holds operators such as `$not` and `$elemMatch`,
    # or it is data (an equality with a document)
    return [
        inner
        for name, inner in value.items()
        if name in ("$not", "$elemMatch")
    ]


def any_key(node: Any, wanted: Callable[[str], bool]) -> bool:
    """True when `wanted` holds for a key of the filter: its own keys and
    those of the filters inside its logical operators."""
    if isinstance(node, Mapping):
        return any(
            (isinstance(key, str) and wanted(key))
            or any(
                any_key(child, wanted) for child in filter_children(key, value)
            )
            for key, value in node.items()
        )
    if isinstance(node, list | tuple):
        # the list of the conditions of a query, or the clauses of an operator
        return any(any_key(item, wanted) for item in node)
    return False


def too_many_ids(count: int, limit: int) -> QueryError:
    """The error of a write that selects more documents than the setting
    `max_linked_ids` allows."""
    return QueryError(
        f"too many documents ({count}) are selected for the write: more "
        f"than max_linked_ids ({limit}) documents do not fit one write. "
        "Narrow the criterion, or raise max_linked_ids, or read the ids "
        "yourself and write them in batches by _id.",
        hint="Narrow the criterion, raise max_linked_ids, or write in "
        "batches by _id.",
    )


@dataclass(frozen=True)
class Selection:
    """The first step of a write in two steps: the query that selects the
    documents (with its filter, sort, skip and limit), and whether its filter
    reaches linked documents (then the write cannot repeat the filter)."""

    source: "FindMany[Any]"
    through_links: bool

    @wrap_driver_errors
    async def ids(
        self,
        session: AsyncClientSession | None = None,
        first_only: bool = False,
    ) -> dict[str, Any]:
        """The filter `_id in [...]` of the selected documents. The read is the
        one of the query, with its sort, skip and limit, in the same session.
        With links it is the read of `find(..., fetch_links=True)`; without
        them only `_id` is read. With `first_only` (a find_one write) only the
        id of the first selected document is kept."""
        spec = self.source.spec
        # The ids go to MongoDB in one command, which may hold 16 MB: the
        # setting `max_linked_ids` of the class keeps the command small.
        limit = self.source.document_model.beanie_model.settings.max_linked_ids
        if self.through_links:
            made = spec.replace(fetch_links=True)
            if first_only and not spec.cut.limit:
                made = made.replace(cut=made.cut.with_limit(1))
            query = await self.source._with_spec(made).resolve_query_text()
            if session is not None:
                query = query.set_session(session)

            # Raw rows with only the id, cut on the server: no document is
            # parsed and no query cache is read.
            async def read(*tail: dict[str, Any]) -> list[dict[str, Any]]:
                command = AggregateCommand(
                    stages=query.build_aggregation_pipeline(*tail),
                    options=for_read_command(
                        query.pymongo_kwargs, aggregate=True
                    ),
                )
                cursor = await run_aggregate(
                    command, self.source._collection(), query.session
                )
                return [row async for row in cursor]

            found = [
                row["_id"]
                for row in await read(
                    {"$project": {"_id": 1}}, {"$limit": limit + 1}
                )
            ]
            if len(found) > limit:
                # only the error path pays for the real number
                counted = await read({"$count": "total"})
                raise too_many_ids(
                    counted[0]["total"] if counted else len(found), limit
                )
        else:
            find = FindCommand(
                filter=self.source.get_filter_query(for_write=True),
                sort=list(spec.cut.sort),
                projection={"_id": 1},
                skip=spec.cut.skip,
                limit=spec.cut.limit or (1 if first_only else 0),
                options=dict(spec.pymongo_kwargs),
            )
            rows = await run_find(
                find, self.source._collection(), session
            ).to_list(length=None)
            found = [row["_id"] for row in rows]
        if len(found) > limit:
            raise too_many_ids(len(found), limit)
        if first_only:
            found = found[:1]
        return {"_id": {"$in": found}}

    def write_kwargs(self) -> dict[str, Any]:
        """The driver arguments of the query that the write must repeat
        because it repeats the filter: the collation decides which documents
        the filter matches. The other options of the read are for the first
        step only; the options of the write come from the write call."""
        if self.through_links:
            return {}
        collation = self.source.spec.pymongo_kwargs.get("collation")
        return {} if collation is None else {"collation": collation}

    def write_filter(
        self,
        find_query: Mapping[str, Any],
        ids: dict[str, Any],
        keep_filters: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        """The filter of the second step. Through links it is the ids (the
        criterion on a linked field cannot be repeated), with the filters that
        the ids must still pass. Without links it is the filter of the user
        and the ids, so a document that stopped matching is left as it is."""
        if self.through_links:
            return {"$and": [ids, *keep_filters]} if keep_filters else ids
        return {"$and": [find_query, ids]} if find_query else ids


NO_BULK_WRITER = (
    "an update or delete with a criterion on a linked document's field, or "
    "with sort, skip or limit, runs in two steps (read the ids, then write "
    "them). A bulk_writer queues the write without the read, so it cannot do "
    "that. Run it without the bulk_writer, or read the ids yourself and queue "
    "a write by _id."
)


def refuse_bulk_writer(bulk_writer: Any) -> None:
    if bulk_writer is not None:
        raise QueryError(
            NO_BULK_WRITER, hint="Run the write without the bulk_writer."
        )
