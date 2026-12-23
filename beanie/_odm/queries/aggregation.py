from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from pydantic import BaseModel

from beanie._odm.queries.cache_gate import CacheGate, read_cache_key
from beanie._odm.queries.commands import (
    AggregateCommand,
    ExplainVerbosity,
    run_aggregate,
)
from beanie._odm.queries.cursor import BaseCursorQuery
from beanie._odm.queries.database import DatabaseQueryInterface
from beanie._odm.queries.options import ReadSpecFieldsInterface
from beanie._odm.queries.session import SessionQueryInterface
from beanie._odm.queries.sort_keys import SortKey, read_keys
from beanie._odm.queries.spec import QuerySpec
from beanie._odm.queries.stage_copy import copied
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.driver_options import (
    for_read_command,
    wrapping_unknown_options,
)
from beanie._odm.utils.projection import get_projection
from beanie._odm.utils.query_checks import (
    check_count,
    check_projection_model,
    refuse_agg_expr,
    refuse_query_bool,
)
from beanie._odm.utils.raw_decode import (
    RawDecoder,
    raw_collection,
    raw_decoder_for_read,
)
from beanie._pipeline import (
    DOCUMENT_SOURCE_STAGES,
    METADATA_SOURCE_STAGES,
    WRITE_STAGES,
    leading_stage_name,
)
from beanie.exceptions import QueryError

if TYPE_CHECKING:
    from pymongo.asynchronous.command_cursor import AsyncCommandCursor

    from beanie.documents import DocType

AggregationProjectionType = TypeVar("AggregationProjectionType")


class AggregationQuery(
    Generic[AggregationProjectionType],
    BaseCursorQuery[AggregationProjectionType],
    SessionQueryInterface,
    DatabaseQueryInterface,
    ReadSpecFieldsInterface,
):
    """
    A lazy query that runs an aggregation pipeline.

    It is built with `aggregate`. Iterate over it with `async for`, or read
    the results with `to_list()`.
    """

    def __bool__(self) -> bool:
        raise refuse_query_bool(self)

    def __init__(
        self,
        document_model: type["DocType"],
        aggregation_pipeline: list[dict[str, Any]],
        find_query: Mapping[str, Any],
        projection_model: type[BaseModel] | None = None,
        *,
        ignore_cache: bool = False,
        **pymongo_kwargs: Any,
    ):
        check_projection_model("projection_model=", projection_model)
        refuse_agg_expr(aggregation_pipeline)
        self.document_model = document_model
        self.aggregation_pipeline = copied(aggregation_pipeline)
        self.find_query = find_query
        self.spec = QuerySpec(
            projection_model=projection_model,
            ignore_cache=ignore_cache,
            pymongo_kwargs=pymongo_kwargs,
        )
        self._remember_database()

    def sort(
        self, *keys: SortKey, merge: bool = False
    ) -> "AggregationQuery[AggregationProjectionType]":
        """
        Sort the result of the stages. The keys, `merge` and the rule for a
        repeated field are those of `FindMany.sort`. The keys are not checked
        against the model: they name fields of the result of the stages.

        :raises QueryError: a key is not a field name, a model field or a pair, or the field is already in the
            sort and `merge` is False
        """
        read = read_keys(keys)
        from beanie._encryption._rows import refuse_queryable_sort

        refuse_queryable_sort(self.document_model, read)
        return self._with_spec(self.spec.sorted_by(read, merge))

    def clear_sort(self) -> "AggregationQuery[AggregationProjectionType]":
        """Remove all sort keys. Skip, limit and the stages stay."""
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_sort(()))
        )

    def skip(
        self, n: int | None
    ) -> "AggregationQuery[AggregationProjectionType]":
        """Skip the first `n` rows of the result (0 or None clears it).

        :raises QueryError: `n` is negative or not a whole number
        """
        check_count("skip", n)
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_skip(n or 0))
        )

    def limit(
        self, n: int | None
    ) -> "AggregationQuery[AggregationProjectionType]":
        """Keep the first `n` rows of the result (0 or None clears it).

        :raises QueryError: `n` is negative or not a whole number
        """
        check_count("limit", n)
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_limit(n or 0))
        )

    def clear_skip(self) -> "AggregationQuery[AggregationProjectionType]":
        """Remove the skip. The limit, the sort and the stages stay."""
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_skip(0))
        )

    def clear_limit(self) -> "AggregationQuery[AggregationProjectionType]":
        """Remove the limit. The skip, the sort and the stages stay."""
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_limit(0))
        )

    def _cut(self) -> list[dict[str, Any]]:
        return self.spec.cut.stages()

    @property
    def _cache_key(self) -> str:
        return read_cache_key(
            "Aggregation",
            self.spec,
            filter_query=self.find_query,
            projection_model=self.projection_model,
            pipeline=self.aggregation_pipeline,
        )

    @property
    def _cache_gate(self) -> CacheGate:
        return CacheGate(
            self.document_model,
            self._database,
            lambda: self._cache_key,
            ignore_cache=self.ignore_cache,
            session=self.session,
        )

    def get_aggregation_pipeline(
        self,
    ) -> list[dict[str, Any]]:
        leading_name = leading_stage_name(self.aggregation_pipeline)
        match_pipeline: list[dict[str, Any]] = (
            [{"$match": self.find_query}]
            if self.find_query and leading_name not in METADATA_SOURCE_STAGES
            else []
        )
        projection_pipeline: list[dict[str, Any]] = []
        if self.projection_model:
            projection = get_projection(self.projection_model)
            if projection is not None:
                projection_pipeline = [{"$project": projection}]
        after = self._cut() + projection_pipeline
        if after:
            self._refuse_stages_after_a_write()
        if match_pipeline and leading_name in DOCUMENT_SOURCE_STAGES:
            return [
                self.aggregation_pipeline[0],
                *match_pipeline,
                *self.aggregation_pipeline[1:],
                *after,
            ]
        return match_pipeline + self.aggregation_pipeline + after

    def _refuse_stages_after_a_write(self) -> None:
        """`$out` and `$merge` have to be the last stage of a pipeline. A
        projection model, a sort, a skip or a limit of the query would add a
        stage after them, and the server would refuse the run.

        :raises QueryError: the pipeline has a stage that writes and the query
            adds stages after it
        """
        for stage in self.aggregation_pipeline:
            for name in WRITE_STAGES:
                if name in stage:
                    raise QueryError(
                        f"{name} has to be the final stage of the pipeline, "
                        "but the query adds stages after it (a projection "
                        "model, sort, skip or limit)",
                        hint="Run the pipeline without projection_model, "
                        "sort(), skip() and limit(), or put those stages "
                        f"before {name} in the pipeline itself.",
                    )

    def _raw_decoder(self) -> RawDecoder | None:
        return raw_decoder_for_read(
            self.projection_model,
            self._collection(),
            self._cache_gate.usable,
        )

    async def get_cursor(self) -> "AsyncCommandCursor[dict[str, Any]]":
        aggregation_pipeline = self.get_aggregation_pipeline()
        collection = self._collection()
        if self._raw_decoder() is not None:
            collection = raw_collection(collection)
        command = AggregateCommand(
            stages=aggregation_pipeline,
            options=for_read_command(self.pymongo_kwargs, aggregate=True),
        )
        return await run_aggregate(command, collection, self.session)

    @wrap_driver_errors
    async def explain(
        self, verbosity: ExplainVerbosity = "queryPlanner"
    ) -> dict[str, Any]:
        """
        What the server says about running this aggregation pipeline: which
        index it takes and, with `verbosity="executionStats"`, how many
        documents it read (the pipeline runs then). The driver options and
        session of the query are used, as in the real read.

        :param verbosity: `queryPlanner`, `executionStats` or
            `allPlansExecution`
        :return: the dict that the server gives
        :raises QueryError: `verbosity` is not one of the three
        """
        from beanie._odm.queries.find.plan import (
            check_verbosity,
            explain_document,
        )

        check_verbosity(verbosity)
        collection = self._collection()
        command = AggregateCommand(
            stages=self.get_aggregation_pipeline(),
            options=for_read_command(self.pymongo_kwargs, aggregate=True),
        )
        with wrapping_unknown_options("explain()", self.spec.pymongo_kwargs):
            answer: dict[str, Any] = await collection.database.command(
                explain_document(command, collection.name, verbosity),
                session=self.session,
            )
        return answer

    def get_projection_model(self) -> type[BaseModel] | None:
        return self.projection_model
