from collections.abc import Generator, Mapping
from typing import TYPE_CHECKING, Any, Generic, Literal, Self, TypeVar, cast

from pydantic import BaseModel

from beanie._odm import binding
from beanie._odm.fields.reference import handle_of
from beanie._odm.queries.aggregation import AggregationQuery
from beanie._odm.queries.commands import AggregateCommand, check_pivots
from beanie._odm.queries.database import DatabaseQueryInterface
from beanie._odm.queries.export import library, table_rows
from beanie._odm.queries.find.plan import (
    ExplainVerbosity,
    check_verbosity,
    explained_options,
)
from beanie._odm.queries.links import LinkPlan, links_of
from beanie._odm.queries.options import ReadSpecFieldsInterface
from beanie._odm.queries.pipeline import (
    FrameBucketBy,
    FrameGroupBy,
    PipelineBuilder,
    SortArg,
    _Names,
)
from beanie._odm.queries.scope import frame_scope, member_scope, scope_filter
from beanie._odm.queries.session import SessionQueryInterface
from beanie._odm.queries.spec import QuerySpec
from beanie._odm.stored_keys import REVISION_FIELD
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.driver_options import for_command
from beanie._odm.utils.encoder import Encoder
from beanie._odm.utils.field_shapes import class_key
from beanie._odm.utils.query_checks import check_projection_model
from beanie._odm.utils.typing import value_kind
from beanie.exceptions import QueryError, UsageError

if TYPE_CHECKING:
    from beanie.documents import DocType

FrameResultType = TypeVar("FrameResultType", bound=BaseModel)

__all__ = ["Frame", "FrameBucketBy", "FrameGroupBy", "SortArg"]


class Frame(
    Generic[FrameResultType],
    PipelineBuilder,
    SessionQueryInterface,
    DatabaseQueryInterface,
    ReadSpecFieldsInterface,
):
    """
    Chainable, Polars-style aggregation pipeline builder. See docs/frame/index.md.

    Compiles down to the same aggregation pipeline `AggregationQuery` runs -
    `Frame` is a builder for that pipeline, not a separate execution model.
    The steps themselves live in `PipelineBuilder`; a `Frame` adds the model
    they run on.
    """

    def __await__(self) -> Generator[Any, None, Any]:
        """A Frame is a builder, not a query to wait for: awaiting it is a
        mistake with a hint instead of Python's bare TypeError."""
        raise UsageError(
            f"a Frame of {self.document_model.__name__} is not awaitable: "
            "run it with await frame.to_list() or await frame.value() "
            "(count() adds a counting stage and returns a Frame; use "
            "await Model.find().count() for a number)",
            hint="Run the Frame with await frame.to_list() or "
            "await frame.value().",
        )

    def __init__(
        self,
        document_model: type["DocType"],
        projection_model: type[BaseModel] | None = None,
        *,
        ignore_cache: bool = False,
        links: bool = True,
        **pymongo_kwargs: Any,
    ) -> None:
        check_projection_model("projection_model=", projection_model)
        super().__init__()
        self.document_model = document_model
        self.links = links
        self._opened = set()
        self._models = (document_model,)
        self.spec = QuerySpec(
            projection_model=projection_model,
            ignore_cache=ignore_cache,
            pymongo_kwargs=pymongo_kwargs,
            scope=frame_scope(document_model),
        )
        self._remember_database()
        self._columns, self._spare = self._model_columns()
        self._open = bool(binding.family_of(document_model).children)
        # the rules of the model (its class and its children, the rows that
        # soft delete hides) are the first stage; `find().frame()` carries
        # them in its own filter
        self._prepend_scope = True

    def _link_plans(self) -> Mapping[str, LinkPlan]:
        """The links of the model by the name they are stored under."""
        return links_of(self.document_model).plans

    def _open_link(self, plan: LinkPlan) -> list[dict[str, Any]]:
        """The stages that put the linked documents in place of the links."""
        self._opened.add(plan.stored_key)
        return plan.stages([], 1, self._links_deleted())

    def _stored_key(self, key: str) -> str:
        """The `_id` right after a link that this Frame did not open is the id
        of the stored reference (`lock.$id`), following the same rule as
        `find()` without `fetch_links`."""
        root, _, rest = key.partition(".")
        handle = handle_of(self.document_model)
        if (
            handle is None
            or root in self._opened
            or root in self._made
            or root not in self._link_plans()
            or "_id" not in rest.split(".")
        ):
            return key
        return handle.plan.resolve_key(
            class_key(self.document_model), key, False
        )

    def _reads(self, name: str) -> None:
        """
        A step goes inside a link (`"customer.name"`): the link is opened
        here, before the step, so the step reads the linked document.
        """
        root, _, rest = name.partition(".")
        plan = self._link_plans().get(root)
        if (
            not self.links
            or not rest
            or plan is None
            or root in self._opened
            or root in self._made
        ):
            return
        self._flush_filters()
        self._stages.extend(self._open_link(plan))

    def get_aggregation_pipeline(self) -> list[dict[str, Any]]:
        """
        The stages. A link that is still in the rows at the end and was not
        opened by a step is opened last, after the sort and the limit, so only
        the rows that are returned are looked up.
        """
        pipeline = super().get_aggregation_pipeline()
        if self._prepend_scope:
            pipeline = [*self._implicit_match(), *pipeline]
        if not self.links or self._columns is None:
            return pipeline
        columns = self._columns
        work = self._evolve()
        for root, plan in work._link_plans().items():
            if root in columns and root not in work._made | work._opened:
                pipeline.extend(work._open_link(plan))
        return pipeline

    def _implicit_match(self) -> list[dict[str, Any]]:
        """
        The first stage: what `find()` of the model adds to every query (a
        model with soft delete leaves the deleted rows out), none for a model
        without such a filter.
        """
        filters = scope_filter(self.document_model, self.spec.scope)
        if not filters:
            return []
        query = filters[0] if len(filters) == 1 else {"$and": list(filters)}
        return [{"$match": self._encode(query)}]

    def _links_deleted(self) -> bool:
        """A link target that is marked deleted is left out of the join,
        unless the query that opened this Frame asked for the marked
        documents."""
        return self.spec.scope.shows_deleted

    def _encode(self, query: Mapping[str, Any]) -> dict[str, Any]:
        encoder = Encoder(
            custom_encoders=self.document_model.beanie_model.bson_encoders
        )
        return encoder.encode(query)

    def _collection_of(self, other: Any) -> str:
        return str(other.beanie_model.collection_name)

    def _label_of(self, other: Any) -> str:
        return str(other.__name__.lower())

    def _hide_deleted_of(
        self, other: Any, with_deleted: bool
    ) -> list[dict[str, Any]]:
        if with_deleted and not binding.has_soft_delete(other):
            raise QueryError(
                f"{getattr(other, '__name__', other)} has no soft "
                "delete, so with_deleted has no meaning for it",
                hint="Remove with_deleted=True, or pass a model that uses soft delete.",
            )
        filters = scope_filter(other, member_scope(other, with_deleted))
        if not filters:
            return []
        query = filters[0] if len(filters) == 1 else {"$and": list(filters)}
        return [{"$match": self._encode(query)}]

    def _model_columns(self) -> tuple[_Names | None, set[str]]:
        """
        The names of the model and the ones a result does not have; not
        known if the model takes any extra field. A field is stored under its
        alias, which is `_id` for `id`.
        """
        if self.document_model.model_config.get("extra") == "allow":
            return None, set()
        stored = _Names()
        spare: set[str] = set()
        revision = self.document_model.beanie_model.settings.use_revision
        for name, info in self.document_model.model_fields.items():
            # every field of a Document has an alias (its own name when no
            # other is given)
            alias = cast(str, info.alias)
            if name == REVISION_FIELD and not revision:
                spare.add(name)
                spare.add(alias)
            else:
                stored.add(alias)
                spare.add(name)
        settings = self.document_model.beanie_model.settings
        if binding.family_of(self.document_model).inited:
            # stored next to the fields, and the filter of `find()` reads it
            stored.add(settings.class_key)
        # a row of a child model has the fields of the child as well
        for child in binding.family_of(self.document_model).children.values():
            for info in child.model_fields.values():
                stored.add(cast(str, info.alias))
        names = _Names(stored)
        for name in spare:
            names.add(name)
        return names, spare - set(stored)

    def _stored_as(self, name: str) -> str | None:
        info = self.document_model.model_fields.get(name)
        alias = info.alias if info is not None else None
        return alias if alias != name else None

    def _field_kind(self, name: str) -> Literal["date", "number"] | None:
        """The kind of a model field the steps did not touch: its annotation
        says date or number. A column a step made, a path, a model that takes
        extra fields or has child models: not known."""
        if self._columns is None or self._open or name in self._made:
            return None
        for info in self.document_model.model_fields.values():
            if info.alias == name:
                return value_kind(info.annotation)
        return None

    def _own_collection(self) -> str:
        return str(self.document_model.beanie_model.collection_name)

    def _branch(self) -> Self:
        # a branch of a facet is this Frame with no steps yet, so every
        # setting travels by itself (`links`, the links already opened or
        # made, and the scope of the spec); it reads rows that are already
        # filtered, so the scope is not put in front again. facet() flushes
        # the pending filters before it makes a branch, and a sort run is
        # open only while its stage is the last one, so with no stages the
        # rest cannot matter
        return self._evolve(_stages=[], _prepend_scope=False)

    def to_aggregation_query(
        self,
    ) -> AggregationQuery[Any]:
        query: AggregationQuery[Any] = AggregationQuery(
            self.document_model,
            self.get_aggregation_pipeline(),
            find_query={},
            projection_model=self.projection_model,
            ignore_cache=self.ignore_cache,
            **self.pymongo_kwargs,
        ).set_session(session=self.session)
        return self._hand_database_to(query)

    async def to_list(
        self, length: int | None = None
    ) -> list[FrameResultType]:
        return await self.to_aggregation_query().to_list(length)

    async def value(self) -> Any:
        """
        The one value of a result that is one row with one column, such as
        `await frame.count().value()`. The `_id` of the row is left out when
        there is another column. Anything else raises `QueryError` and says
        what came.
        """
        rows = await self.to_list(2)
        if len(rows) != 1:
            got = "none" if not rows else "more than one"
            raise QueryError(
                f"value() needs one row, got {got}",
                hint="Narrow the filter if there are several rows, check it if there are none.",
            )
        first: Any = rows[0]
        row: dict[str, Any] = (
            first.model_dump() if isinstance(first, BaseModel) else first
        )
        columns = [name for name in row if name != "_id"] or list(row)
        if len(columns) != 1:
            raise QueryError(
                f"value() needs one column, got {', '.join(sorted(columns))}",
                hint="Select one column before value(), for example select('total').value().",
            )
        return row[columns[0]]

    @wrap_driver_errors
    async def explain(
        self, verbosity: ExplainVerbosity = "queryPlanner"
    ) -> dict[str, Any]:
        """
        What MongoDB says about running the pipeline: which index it takes,
        and with `verbosity="executionStats"` how many documents it read
        (the pipeline runs then). `verbosity` is `queryPlanner`,
        `executionStats` or `allPlansExecution`.
        """
        check_verbosity(verbosity)
        collection = self._collection()
        pipeline = self.to_aggregation_query().get_aggregation_pipeline()
        if verbosity != "queryPlanner":
            # the pipeline runs, so a pivot whose columns clash is refused
            # as it is when the rows are read
            await check_pivots(
                AggregateCommand(
                    stages=pipeline,
                    options=for_command(self.pymongo_kwargs),
                ),
                collection,
                self.session,
            )
        plan: dict[str, Any] = await collection.database.command(
            {
                "explain": {
                    "aggregate": collection.name,
                    "pipeline": pipeline,
                    "cursor": {},
                    **explained_options(self.pymongo_kwargs),
                },
                "verbosity": verbosity,
            },
            session=self.session,
        )
        return plan

    async def to_pandas(self) -> Any:
        """
        The rows as a `pandas.DataFrame` (`pip install 'beanie[pandas]'`).
        An ObjectId is text, a field that a row lacks is null, nested
        objects stay as dictionaries.
        """
        pandas = library("pandas", "pandas")
        return pandas.DataFrame(table_rows(await self.to_list()))

    async def to_polars(self) -> Any:
        """
        The rows as a `polars.DataFrame` (`pip install 'beanie[polars]'`),
        with the same rules as `to_pandas()`. Nested objects become structs.
        """
        polars = library("polars", "polars")
        return polars.DataFrame(
            table_rows(await self.to_list()),
            infer_schema_length=None,
            strict=False,
        )

    async def to_arrow(self) -> Any:
        """
        The rows as a `pyarrow.Table` (`pip install 'beanie[arrow]'`), with
        the same rules as `to_pandas()`.
        """
        pyarrow = library("pyarrow", "arrow")
        return pyarrow.Table.from_pylist(table_rows(await self.to_list()))
