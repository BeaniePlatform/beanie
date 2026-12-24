from abc import abstractmethod
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypeVar, Unpack, overload

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.fields import AutoEmbedIndex, FieldRef, VectorIndex
from beanie._odm.queries.aggregation import AggregationQuery
from beanie._odm.queries.find import FindMany
from beanie._odm.queries.find.search import check_vector_limits
from beanie._odm.queries.find_options import (
    ScopedAggregateOptions,
    ScopedDistinctOptions,
    ScopeOptions,
    split_scope,
)
from beanie._odm.utils.typing import get_path
from beanie.exceptions import QueryError, VectorIndexNotFoundError

if TYPE_CHECKING:
    from beanie.search import SearchOperator

DocType = TypeVar("DocType", bound="AggregateModelInterface")
DocumentProjectionType = TypeVar("DocumentProjectionType", bound=BaseModel)


class AggregateModelInterface:
    @classmethod
    @abstractmethod
    def find_all(
        cls, *, with_children: bool = False, with_deleted: bool = False
    ) -> FindMany:
        pass

    @classmethod
    async def distinct(
        cls,
        key: str,
        filter: Mapping[str, Any] | None = None,
        **options: Unpack[ScopedDistinctOptions],
    ) -> list:
        """
        Return the distinct values of `key` across matching documents.
        """
        if filter is not None and not isinstance(filter, Mapping):
            raise QueryError(
                "distinct filter must be a mapping or a Beanie expression, "
                f"got {type(filter).__name__}",
                hint="Pass a filter dict or Beanie expression, for example Model.distinct('tag', {'active': True}).",
                code="distinct_filter_type",
            )
        scope, rest = split_scope(options)
        query = cls.find_all(**scope)
        if filter is not None and len(filter):
            query = query.find_many(filter)
        return await query.distinct(key, **rest)

    @overload
    @classmethod
    def aggregate(
        cls: type[DocType],
        aggregation_pipeline: list,
        projection_model: None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> AggregationQuery[dict[str, Any]]: ...

    @overload
    @classmethod
    def aggregate(
        cls: type[DocType],
        aggregation_pipeline: list,
        projection_model: type[DocumentProjectionType],
        **options: Unpack[ScopedAggregateOptions],
    ) -> AggregationQuery[DocumentProjectionType]: ...

    @classmethod
    def aggregate(
        cls: type[DocType],
        aggregation_pipeline: list,
        projection_model: type[DocumentProjectionType] | None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> (
        AggregationQuery[dict[str, Any]]
        | AggregationQuery[DocumentProjectionType]
    ):
        """
        Run an aggregation pipeline over all in-scope documents of this model.
        """
        scope, rest = split_scope(options)
        return cls.find_all(**scope).aggregate(
            aggregation_pipeline=aggregation_pipeline,
            projection_model=projection_model,
            **rest,
        )

    @classmethod
    def vector_search(
        cls: type[DocType],
        query_vector: Sequence[float] | str,
        *,
        path: str | Any,
        limit: int,
        num_candidates: int | None = None,
        **options: Unpack[ScopeOptions],
    ) -> FindMany:
        """
        Search `path` - one of this Document's declared
        `Settings.search_indexes` - for the nearest neighbors of
        `query_vector`, with no pre-filter. Delegates to
        `find_all().vector_search(...)`, same as `aggregate()` above -
        use `.find(...).vector_search(...)` directly for a pre-filtered
        search.

        ```python
        results = await Product.vector_search(
            query_vector, path=Product.embedding, limit=10
        ).to_list()
        ```

        :param query_vector: the embedding to search for.
        :param path: the vector field to search.
        :param limit: the number of nearest neighbors to return.
        :param num_candidates: how many candidates Atlas considers
            before ranking down to `limit` - approximate (ANN) search.
            Omitted entirely, Atlas instead runs an exact (ENN) search.
        :param options: `ScopeOptions`: `session`, `with_children` (the class
            id must be one of the `filters` of the index, as for any filter)
            and `with_deleted` (also search the rows flagged as deleted)
        :return: a lazy FindMany query: iterate over it, call `to_list()` on
        it, or chain more calls
        """
        scope, rest = split_scope(options)
        return cls.find_all(**scope).vector_search(
            query_vector,
            path=path,
            limit=limit,
            num_candidates=num_candidates,
            **rest,
        )

    def find_similar(
        self,
        *,
        path: str | Any | None = None,
        limit: int,
        num_candidates: int | None = None,
        **options: Unpack[ScopeOptions],
    ) -> AggregationQuery[Any]:
        """
        The documents nearest to this one, this document itself excluded.
        No embedding provider is involved: for a `VectorIndex` path the
        document's own stored vector is used; for an `AutoEmbedIndex`
        path its text is, and Atlas embeds it.

        ```python
        similar = await product.find_similar(limit=5).to_list()
        similar = await product.find_similar(
            path=Product.title_embedding, limit=5
        ).to_list()
        ```

        :param path: the vector field to search. May be omitted only when
            the Document declares exactly one `VectorIndex` or
            `AutoEmbedIndex`.
        :param limit: the number of neighbors to return.
        :param num_candidates: see `vector_search()`.
        :param options: `ScopeOptions`: `session`, `with_children` (for a class
            of a family, search the child classes too; the class id must be
            one of the `filters` of the index, as for any filter) and
            `with_deleted`
        :raises QueryError: `limit` is not a whole number of at least 1, or
            the document has no vector at `path`
        :return: [AggregationQuery](query.md#aggregationquery) yielding
            instances of this Document's class
        """
        document_class = type(self)
        check_vector_limits(limit, num_candidates)
        scope, rest = split_scope(options)
        query = document_class.find_all(**scope)
        vector_indexes = [
            index
            for index in query.document_model.beanie_model.settings.search_indexes
            if isinstance(index, (VectorIndex, AutoEmbedIndex))
        ]
        if path is None:
            if len(vector_indexes) != 1:
                raise QueryError(
                    f"{document_class.__name__} declares "
                    f"{len(vector_indexes)} vector indexes, so find_similar() "
                    "needs an explicit path=.",
                    hint="Pass path=, for example find_similar(path='embedding', limit=5).",
                )
            path = vector_indexes[0].path
        path = str(path)
        if path not in {index.path for index in vector_indexes}:
            raise VectorIndexNotFoundError(
                f"{document_class.__name__} declares no Settings."
                f"search_indexes VectorIndex with path='{path}'.",
                hint="Use the path of a VectorIndex declared in Settings.search_indexes.",
            )

        vector = get_path(self, path)
        if vector is None:
            raise QueryError(
                f"{document_class.__name__} instance has no stored vector "
                f"at '{path}' to search with.",
                hint="Fill the vector field of the document before you call find_similar().",
            )

        search = query.vector_search(
            vector,
            path=path,
            limit=limit + 1,
            num_candidates=(
                None
                if num_candidates is None
                else max(num_candidates, limit + 1)
            ),
            **rest,
        )

        stages: list[dict[str, Any]] = []
        own_id = getattr(self, "id", None)
        if own_id is not None:
            stages.append({"$match": {"_id": {"$ne": own_id}}})
        stages.append({"$limit": limit})
        return search.aggregate(stages, projection_model=document_class)

    @classmethod
    def rank_fusion(
        cls: type[DocType],
        *,
        limit: int,
        weights: Mapping[str, float] | None = None,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
        **searches: FindMany,
    ) -> FindMany:
        """
        Hybrid search: run several `vector_search()` / `search()`
        queries and merge their rankings into one list with
        `$rankFusion` (MongoDB 8.1+, reciprocal rank fusion). A
        document that ranks high in several searches rises to the
        top. Each search keeps its own filter and limit; the
        keyword names are the names used in `weights` and in the
        score details.

        ```python
        results = await Product.rank_fusion(
            semantic=Product.find(Product.category == "shoes")
            .vector_search(
                "running footwear", path="embedding", limit=20
            ),
            keyword=Product.search(
                search.SearchText("running", path=Product.title)
            ),
            weights={"semantic": 2, "keyword": 1},
            limit=10,
        ).to_list()
        ```

        Add `RankFusionScore()` / `RankFusionDetails()` fields to
        a projection model to read the fused score and how each
        search contributed.

        :param limit: the size of the fused result, a whole number of at
            least 1 (0 and a negative number are refused at the call).
        :param weights: optional weight per search name; the
            others count 1.
        :param session: Optional[AsyncClientSession] - pymongo
            session (a named argument here, and not an option list, because
            the other keyword names are the names of the searches)
        :param with_deleted: also search the rows flagged as deleted: the
            option is given to every search, which would leave them out
            otherwise
        :param searches: two or more named `vector_search()` /
            `search()` queries. They cannot sort, skip, limit or
            fetch links.
        :return: a lazy FindMany query: iterate over it, call `to_list()` on
        it, or chain more calls
        """
        return cls.find_all(with_deleted=with_deleted).rank_fusion(
            searches, limit=limit, weights=weights, session=session
        )

    @classmethod
    def search(
        cls: type[DocType],
        operator: "SearchOperator | Mapping[str, Any]",
        *,
        index: str | None = None,
        **options: Unpack[ScopeOptions],
    ) -> FindMany:
        """
        Atlas Search full-text query over this Document. Delegates to
        `find_all().search(...)`, same as `vector_search()` above - use
        `.find(...).search(...)` directly to also filter.

        ```python
        results = await Article.search(
            search.SearchText("cat", path=Article.title)
        ).to_list()
        ```

        :param operator: a `beanie.search` operator or raw `$search`
            operator dict.
        :param index: name of the Atlas Search index (see
            `FindMany.search`).
        :param options: `ScopeOptions`: `session`, `with_children` and
            `with_deleted` (also search the rows flagged as deleted)
        :return: a lazy FindMany query: iterate over it, call `to_list()` on
        it, or chain more calls
        """
        scope, rest = split_scope(options)
        return cls.find_all(**scope).search(operator, index=index, **rest)

    @classmethod
    async def sum(
        cls, field: FieldRef | str, **options: Unpack[ScopedAggregateOptions]
    ) -> float | None:
        """
        Sum values of `field` across all in-scope documents, or None if none match.

        :param field: the field to sum
        :param options: `ScopedAggregateOptions`
        :return: sum of values, or None if no documents match
        """
        scope, rest = split_scope(options)
        return await cls.find_all(**scope).sum(field=field, **rest)

    @classmethod
    async def avg(
        cls, field: FieldRef | str, **options: Unpack[ScopedAggregateOptions]
    ) -> float | None:
        """
        Average values of `field` across all in-scope documents, or None if none match.

        :param field: the field to average
        :param options: `ScopedAggregateOptions`
        :return: mean of values, or None if no documents match
        """
        scope, rest = split_scope(options)
        return await cls.find_all(**scope).avg(field=field, **rest)

    @classmethod
    async def max(
        cls, field: FieldRef | str, **options: Unpack[ScopedAggregateOptions]
    ) -> Any | None:
        """
        Maximum value of `field` across all in-scope documents, or None if none match.

        :param field: the field to find the maximum of
        :param options: `ScopedAggregateOptions`
        :return: maximum value, or None if no documents match
        """
        scope, rest = split_scope(options)
        return await cls.find_all(**scope).max(field=field, **rest)

    @classmethod
    async def min(
        cls, field: FieldRef | str, **options: Unpack[ScopedAggregateOptions]
    ) -> Any | None:
        """
        Minimum value of `field` across all in-scope documents, or None if none match.

        :param field: the field to find the minimum of
        :param options: `ScopedAggregateOptions`
        :return: minimum value, or None if no documents match
        """
        scope, rest = split_scope(options)
        return await cls.find_all(**scope).min(field=field, **rest)
