from abc import abstractmethod
from typing import Any, TypeVar, Unpack, cast, overload

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.expressions import AggExpr
from beanie._odm.fields import FieldRef
from beanie._odm.functions import refuse_dollar_field
from beanie._odm.queries.aggregation import AggregationQuery
from beanie._odm.queries.find_options import ScopedAggregateOptions
from beanie._odm.utils.query_checks import refuse_number
from beanie._odm.utils.typing import stored_path
from beanie.exceptions import QueryError

AggregateProjectionType = TypeVar("AggregateProjectionType", bound=BaseModel)


class AggregateQueryInterface:
    """
    Aggregate methods
    """

    document_model: type[BaseModel]

    @overload
    @abstractmethod
    def aggregate(
        self,
        aggregation_pipeline: list[Any],
        projection_model: None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> AggregationQuery[dict[str, Any]]: ...

    @overload
    @abstractmethod
    def aggregate(
        self,
        aggregation_pipeline: list[Any],
        projection_model: type[AggregateProjectionType],
        **options: Unpack[ScopedAggregateOptions],
    ) -> AggregationQuery[AggregateProjectionType]: ...

    @abstractmethod
    def aggregate(
        self,
        aggregation_pipeline: list[Any],
        projection_model: type[AggregateProjectionType] | None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> (
        AggregationQuery[dict[str, Any]]
        | AggregationQuery[AggregateProjectionType]
    ): ...

    async def _scalar_accumulate(
        self,
        operator: str,
        field: Any,
        session: AsyncClientSession | None,
        ignore_cache: bool | None,
        pymongo_kwargs: dict[str, Any],
    ) -> Any | None:
        """Shared implementation behind sum/avg/max/min below - runs a
        single-accumulator `$group`/`$project` pipeline over `field` and
        unwraps the one resulting scalar, or `None` if nothing matched.
        `operator` is one of "$sum", "$avg", "$max", "$min"."""
        refuse_number(operator.removeprefix("$"), field)
        result_key = "result"
        argument: Any
        if isinstance(field, AggExpr):
            argument = field.expr
        elif isinstance(field, FieldRef):
            argument = f"${field}"
        elif isinstance(field, str):
            # A plain name ("price", "id") is the Python name of a field;
            # the database knows it under its alias ("p", "_id").
            refuse_dollar_field(field)
            argument = f"${stored_path(self.document_model, field)}"
        else:
            raise QueryError(
                f"{operator.removeprefix('$')}() takes a field, a field "
                f"name or an expression, got {type(field).__name__}",
                hint="Pass a field or an expression, for example "
                "sum(Order.price) or sum(Order.price * Order.count).",
            )
        pipeline = [
            {"$group": {"_id": None, result_key: {operator: argument}}},
            {"$project": {"_id": 0, result_key: 1}},
        ]
        call_options: dict[str, Any] = {**pymongo_kwargs, "session": session}
        if ignore_cache is not None:
            call_options["ignore_cache"] = ignore_cache
        grouped = self.aggregate(
            aggregation_pipeline=pipeline,
            **call_options,
        )
        results = cast(list[dict[str, Any]], await grouped.to_list())
        if not results:
            return None
        return results[0][result_key]

    async def sum(
        self,
        field: FieldRef | str,
        *,
        session: AsyncClientSession | None = None,
        ignore_cache: bool | None = None,
        **pymongo_kwargs: Any,
    ) -> float | None:
        """
        Add up a field over the matching documents.

        Give the field as an expression or a field name. A number is refused
        (`QueryError`): to count rows use `count()`. The result is
        None when no document matched.

            class Reading(Document):
                temperature: float
                humidity: float

            total = await Reading.find(Reading.temperature > 20).sum(Reading.humidity)

        :param field: the field to add up
        :param session: the client session to run the aggregation in
        :param ignore_cache: read from the database even if a result is cached
        :param pymongo_kwargs: extra keyword arguments for the pymongo
            aggregate call
        :return: the sum, or None when there are no documents
        """
        return await self._scalar_accumulate(
            "$sum", field, session, ignore_cache, pymongo_kwargs
        )

    async def avg(
        self,
        field: FieldRef | str,
        *,
        session: AsyncClientSession | None = None,
        ignore_cache: bool | None = None,
        **pymongo_kwargs: Any,
    ) -> float | None:
        """
        Compute the average of a field over the matching documents.

        Give the field as an expression or a field name. A number is refused
        (`QueryError`): to count rows use `count()`. The result is
        None when no document matched.

            class Reading(Document):
                temperature: float
                humidity: float

            mean = await Reading.find(Reading.temperature > 20).avg(Reading.humidity)

        :param field: the field to average
        :param session: the client session to run the aggregation in
        :param ignore_cache: read from the database even if a result is cached
        :param pymongo_kwargs: extra keyword arguments for the pymongo
            aggregate call
        :return: the average, or None when there are no documents
        """
        return await self._scalar_accumulate(
            "$avg", field, session, ignore_cache, pymongo_kwargs
        )

    async def max(
        self,
        field: FieldRef | str,
        *,
        session: AsyncClientSession | None = None,
        ignore_cache: bool | None = None,
        **pymongo_kwargs: Any,
    ) -> Any | None:
        """
        Find the largest value of a field over the matching documents.

        Give the field as an expression or a field name. A number is refused
        (`QueryError`): to count rows use `count()`. The result is
        None when no document matched.

            class Reading(Document):
                temperature: float
                humidity: float

            top = await Reading.find(Reading.temperature > 20).max(Reading.humidity)

        :param field: the field to take the largest value of
        :param session: the client session to run the aggregation in
        :param ignore_cache: read from the database even if a result is cached
        :param pymongo_kwargs: extra keyword arguments for the pymongo
            aggregate call
        :return: the largest value, or None when there are no documents
        """
        return await self._scalar_accumulate(
            "$max", field, session, ignore_cache, pymongo_kwargs
        )

    async def min(
        self,
        field: FieldRef | str,
        *,
        session: AsyncClientSession | None = None,
        ignore_cache: bool | None = None,
        **pymongo_kwargs: Any,
    ) -> Any | None:
        """
        Find the smallest value of a field over the matching documents.

        Give the field as an expression or a field name. A number is refused
        (`QueryError`): to count rows use `count()`. The result is
        None when no document matched.

            class Reading(Document):
                temperature: float
                humidity: float

            low = await Reading.find(Reading.temperature > 20).min(Reading.humidity)

        :param field: the field to take the smallest value of
        :param session: the client session to run the aggregation in
        :param ignore_cache: read from the database even if a result is cached
        :param pymongo_kwargs: extra keyword arguments for the pymongo
            aggregate call
        :return: the smallest value, or None when there are no documents
        """
        return await self._scalar_accumulate(
            "$min", field, session, ignore_cache, pymongo_kwargs
        )
