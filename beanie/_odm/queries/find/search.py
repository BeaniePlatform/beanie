"""The search duties of a find query: `vector_search`, `search`,
`rank_fusion`, the embedding of a query text and the pipeline stages they
add. `FindMany` inherits `SearchMixin`; the state stays the spec of the
query, the mixin keeps none of its own."""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Self, TypeAlias, cast

from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.fields.score_markers import (
    RANK_FUSION_DETAILS,
    RANK_FUSION_SCORE,
    SEARCH_SCORE,
    VECTOR_SEARCH_SCORE,
)
from beanie._odm.fields.search import SearchIndex
from beanie._odm.fields.vector import AutoEmbedIndex, VectorIndex
from beanie._odm.queries.find.base import (
    FindQuery,
    FindQueryResultType,
)
from beanie._odm.queries.source import (
    TextSearch,
    VectorSearch,
    refuse_second_source,
)
from beanie._odm.rank_fusion import RankFusion
from beanie._odm.utils.present import present
from beanie._odm.utils.typing import get_extra_field_info, get_model_fields
from beanie.exceptions import (
    EmbeddingDimensionError,
    QueryError,
    SearchIndexNotFoundError,
    VectorFilterNotAllowedError,
    VectorIndexNotFoundError,
)
from beanie.search import SearchOperator

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany

    pass

# A stage of an aggregation pipeline.
Stage: TypeAlias = dict[str, Any]


class SearchMixin(FindQuery[FindQueryResultType]):
    """Search methods of `FindMany`."""

    @property
    def _text_waits_for_its_vector(self) -> bool:
        """Whether this is a vector search by text that is not embedded yet
        (see `resolve_query_text()`): its stage has no `queryVector`."""
        source = self.spec.source
        return isinstance(source, VectorSearch) and source.waits_for_its_vector

    @property
    def _has_search_stage(self) -> bool:
        return self.spec.source is not None

    def vector_search(
        self,
        query_vector: Sequence[float] | str,
        *,
        path: str | Any,
        limit: int,
        num_candidates: int | None = None,
        session: AsyncClientSession | None = None,
    ) -> Self:
        """
        Search `path` - one of this Document's declared
        `Settings.search_indexes` - for the nearest neighbors of
        `query_vector`, via Atlas Search's `$vectorSearch` aggregation
        stage.

        A `VectorIndex` path takes an embedding (a sequence of floats); an
        `AutoEmbedIndex` path takes plain text, which Atlas embeds itself
        with the index's model. Passing the wrong kind raises
        `QueryError`; a vector that is not a sequence of finite numbers, or
        has another size than the index, is refused at the call (`QueryError`,
        `EmbeddingDimensionError`). A numpy array is taken.

        Any filter already applied via `.find(...)` is folded into
        `$vectorSearch.filter` rather than a separate `$match` stage -
        every field referenced there must be declared in the matching
        `VectorIndex.filters`, checked here before the query is sent.

        :param query_vector: the embedding to search for, or the text to
            search for on an `AutoEmbedIndex` path.
        :param path: the vector field to search - the path of one of
            this Document's declared `Settings.search_indexes`.
        :param limit: the number of nearest neighbors to return.
        :param num_candidates: how many candidates Atlas considers
            before ranking down to `limit` - approximate (ANN) search.
            Omitted entirely, Atlas instead runs an exact (ENN) search.
        :param session: Optional[AsyncClientSession] - pymongo session
        :return: a new query; this one stays as it is
        """
        check_vector_limits(limit, num_candidates)
        refuse_second_source(self.spec.source, VectorSearch.call)
        source = self._keep_session(session=session)
        path_str = str(path)
        vector_index = source._resolve_vector_index(path_str)

        filter_query = source.get_filter_query()
        if filter_query:
            source._validate_vector_search_filter(filter_query, vector_index)
        # The filter and the scope are folded into $vectorSearch.filter above -
        # clear them so build_aggregation_pipeline() doesn't also emit them
        # as a $match.
        spec = source.spec.replace(
            filter=(), scope=replace(source.spec.scope, in_stage=True)
        )

        text_query = None
        stage: dict[str, Any] = {
            "index": vector_index.name,
            "path": path_str,
        }
        if isinstance(vector_index, AutoEmbedIndex):
            if not isinstance(query_vector, str):
                raise QueryError(
                    f"'{path_str}' is an AutoEmbedIndex path: search it with "
                    "a text query, not a vector.",
                    hint="Pass the text as the query: vector_search('red shoes', path='description', limit=10).",
                )
            stage["query"] = query_vector
        elif isinstance(query_vector, str):
            if vector_index.embedder is None:
                raise QueryError(
                    f"'{path_str}' is a vector index path: search it with a "
                    "vector, not text. (Text queries need an embedder on the "
                    "VectorIndex, or an AutoEmbedIndex on a text field.)",
                    hint="Pass a list of numbers as the vector, or give the VectorIndex an embedder so that text can be used.",
                )
            # Embedded when the query runs: building a query does no I/O.
            text_query = (query_vector, vector_index)
        else:
            stage["queryVector"] = _query_vector(query_vector, vector_index)
        if num_candidates is not None:
            stage["numCandidates"] = num_candidates
        else:
            stage["exact"] = True
        stage["limit"] = limit
        if filter_query:
            stage["filter"] = filter_query

        return source._with_spec(
            spec.replace(
                source=VectorSearch(
                    {"$vectorSearch": stage},
                    text_query,
                    criteria=source.spec.filter,
                )
            )
        )

    def search(
        self,
        operator: "SearchOperator | Mapping[str, Any]",
        *,
        index: str | None = None,
        session: AsyncClientSession | None = None,
    ) -> Self:
        """
        Full-text search through Atlas Search's `$search` aggregation
        stage, which must run on a deployment with Atlas Search (MongoDB
        Atlas, or mongodb-atlas-local for development).

        Any filter already applied via `.find(...)` runs as a `$match`
        after the search. Results come back ordered by relevance; add
        `SearchScore()` to a projection model to read each score.

        :param operator: a `beanie.search` operator (`SearchText`, `Phrase`,
            `Compound`, ...) or a raw `$search` operator dict such as
            `{"text": {"query": "cat", "path": "title"}}`.
        :param index: name of the Atlas Search index to use. Defaults to
            the Document's only declared `SearchIndex` in
            `Settings.search_indexes`, or the one named `default`; with
            none declared it uses `default`, assuming the index is managed
            outside Beanie.
        :param session: Optional[AsyncClientSession] - pymongo session
        :return: a new query; this one stays as it is
        """
        refuse_second_source(self.spec.source, TextSearch.call)
        source = self._keep_session(session=session)
        compiled = (
            operator.compile()
            if isinstance(operator, SearchOperator)
            else dict(operator)
        )
        return source._with_spec(
            source.spec.replace(
                source=TextSearch(
                    {
                        "$search": {
                            "index": source._resolve_search_index(index),
                            **compiled,
                        }
                    }
                )
            )
        )

    def rank_fusion(
        self,
        searches: Mapping[str, "FindMany[Any]"],
        *,
        limit: int,
        weights: Mapping[str, float] | None = None,
        session: AsyncClientSession | None = None,
    ) -> "FindMany[FindQueryResultType]":
        """
        Combine multiple `vector_search()` / `search()` queries using `$rankFusion`.
        """
        check_vector_limits(limit, None)
        refuse_second_source(self.spec.source, RankFusion.call)
        source = self._keep_session(session=session)
        fusion = RankFusion(searches, weights)
        if source.spec.scope.shows_deleted:
            fusion = fusion.showing_deleted()
        fused = cast(
            "FindMany[FindQueryResultType]",
            source._with_spec(source.spec.replace(source=fusion)),
        )
        return fused.limit(limit)

    def _showing_deleted(self) -> Self:
        """This search with the rows marked as deleted in its results (one
        search of `rank_fusion(with_deleted=True)`). A search that shows them
        already, or shows only them, stays as it is."""
        if self.spec.scope.deleted != "hidden":
            return self
        scope = replace(self.spec.scope, deleted="all")
        source = self.spec.source
        if not isinstance(source, VectorSearch):
            return self._with_spec(self.spec.replace(scope=scope))
        # the scope is inside the stage: build its filter again from the
        # criteria of the user and the new scope
        body = {
            name: value
            for name, value in source.stage["$vectorSearch"].items()
            if name != "filter"
        }
        again = self._with_spec(
            self.spec.replace(
                filter=source.criteria, scope=replace(scope, in_stage=False)
            )
        ).get_filter_query()
        if again:
            body["filter"] = again
        return self._with_spec(
            self.spec.replace(
                scope=scope,
                source=replace(source, stage={"$vectorSearch": body}),
            )
        )

    def _resolve_search_index(self, name: str | None) -> str:
        declared = [
            index
            for index in self.document_model.beanie_model.settings.search_indexes
            if isinstance(index, SearchIndex)
        ]
        if name is not None:
            if declared and name not in {i.name for i in declared}:
                raise SearchIndexNotFoundError(
                    f"{self.document_model.__name__} declares no Settings."
                    f"search_indexes entry named '{name}'.",
                    hint=f"Use the name of an index declared in Settings.search_indexes of {self.document_model.__name__}, or declare one with this name.",
                )
            return name
        if len(declared) == 1:
            return declared[0].name
        if declared and "default" not in {i.name for i in declared}:
            raise SearchIndexNotFoundError(
                f"{self.document_model.__name__} declares several "
                "search_indexes and none is named 'default' - pass index=.",
                hint="Pass index='name' with the name of one of the declared indexes, or name one of them 'default'.",
            )
        return "default"

    async def resolve_query_text(self) -> Self:
        """
        A query whose text is embedded: the text passed to `vector_search()`
        for a `VectorIndex` path that has an embedder is turned into a vector
        with that embedder (the same for every leg of `rank_fusion()`). It
        runs by itself when the query is executed (`to_list()`, iteration,
        ...), and every such run makes one call of the embedding model. This
        query stays as it is (it never changes), so a second call embeds
        again: keep the query it returns and run that one, then the runs
        make no call. A vector query, and a query that is embedded already,
        give themselves back.

            ready = await query.resolve_query_text()   # one model call
            await ready.to_list()                       # no model call
            await ready.to_list()                       # no model call
        """
        current = self.spec.source
        if isinstance(current, RankFusion):
            fusion = await current.resolved()
            if fusion is current:
                return self
            return self._with_spec(self.spec.replace(source=fusion))
        if not isinstance(current, VectorSearch) or not (
            current.waits_for_its_vector
        ):
            return self
        text, index = present(current.text, "the text query")
        embedder = present(index.embedder, "the embedder of the index")
        stage = current.stage
        result = await embedder.embed_query(
            index.prepare_text(text), settings=index.provider_settings()
        )
        vectors = list(result.embeddings)
        if len(vectors) != 1:
            raise EmbeddingDimensionError(
                f"the embedder returned a query vector that does not match "
                f"VectorIndex '{index.name}' ({index.dimensions} dimensions)",
                hint="Check that the embedder and the dimensions of the VectorIndex belong together, or change the embedder or dimensions.",
            )
        # the size and the numbers of the vector are checked like the vector
        # of a caller (a size that does not match raises the same error)
        query_vector = _query_vector(vectors[0], index)
        return self._with_spec(
            self.spec.replace(
                source=replace(
                    current,
                    stage={
                        "$vectorSearch": {
                            **stage["$vectorSearch"],
                            "queryVector": query_vector,
                        }
                    },
                )
            )
        )

    def _resolve_vector_index(self, path: str) -> VectorIndex | AutoEmbedIndex:
        for index in self.document_model.beanie_model.settings.search_indexes:
            if (
                isinstance(index, (VectorIndex, AutoEmbedIndex))
                and index.path == path
            ):
                return index
        raise VectorIndexNotFoundError(
            f"{self.document_model.__name__} declares no Settings."
            f"search_indexes entry with path='{path}'.",
            hint=f"Declare a VectorIndex or AutoEmbedIndex with path='{path}' in Settings.search_indexes of {self.document_model.__name__}.",
        )

    @staticmethod
    def _referenced_fields(query: dict[str, Any]) -> set[str]:
        """
        Every field name referenced in `query`, recursing into `$and`/
        `$or`/`$nor` branches - used to validate a `.vector_search()`
        pre-filter against the vector index's declared `filters=[...]`.
        """
        fields: set[str] = set()
        for key, value in query.items():
            if key in ("$and", "$or", "$nor"):
                for clause in value:
                    fields |= SearchMixin._referenced_fields(clause)
            elif not key.startswith("$"):
                fields.add(key)
        return fields

    def _validate_vector_search_filter(
        self,
        filter_query: dict[str, Any],
        vector_index: VectorIndex | AutoEmbedIndex,
    ) -> None:
        allowed = set(vector_index.filters)
        disallowed = self._referenced_fields(filter_query) - allowed
        if disallowed:
            raise VectorFilterNotAllowedError(
                f"Filter field(s) {sorted(disallowed)} are not declared in "
                f"vector index '{vector_index.name}'s filters="
                f"{sorted(allowed)} - add them there to use as a "
                "vector_search() pre-filter.",
                hint=f"Add {sorted(disallowed)} to the filters= of the vector index, or leave them out of the filter.",
            )

    def _score_stage(self) -> Stage | None:
        """One `$addFields` stage that fills the score fields of the
        projection model, or None when it has none for this kind of
        search."""
        if isinstance(self.spec.source, RankFusion):
            wanted = {
                RANK_FUSION_SCORE: "score",
                RANK_FUSION_DETAILS: "scoreDetails",
            }
        elif isinstance(self.spec.source, VectorSearch):
            wanted = {VECTOR_SEARCH_SCORE: "vectorSearchScore"}
        else:
            wanted = {SEARCH_SCORE: "searchScore"}
        added: dict[str, Any] = {}
        for name, info in get_model_fields(self.projection_model).items():
            for marker, meta in wanted.items():
                if get_extra_field_info(info, marker):
                    added[info.alias or name] = {"$meta": meta}
        return {"$addFields": added} if added else None

    def _wants_score_details(self) -> bool:
        return any(
            get_extra_field_info(info, RANK_FUSION_DETAILS)
            for info in get_model_fields(self.projection_model).values()
        )

    def _search_stages(self) -> list[Stage]:
        source = self.spec.source
        if isinstance(source, RankFusion):
            first = source.stage(self._wants_score_details())
        elif isinstance(source, VectorSearch):
            if self._text_waits_for_its_vector:
                raise QueryError(
                    "the text of this vector search is not embedded yet "
                    "(turned into a vector): await the query, "
                    "call resolve_query_text(), or give a vector",
                    hint="Await the query, or call resolve_query_text() first, or pass the vector itself.",
                )
            first = source.first_stage()
        elif isinstance(source, TextSearch):
            first = source.first_stage()
        else:
            return []
        score = self._score_stage()
        return [first] if score is None else [first, score]


def check_vector_limits(limit: object, num_candidates: object) -> None:
    """`limit` is a whole number of at least 1, and `num_candidates`, when
    given, a whole number that is not below `limit`: Atlas refuses anything
    else, and only when the query runs (a bool is not a number here)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise QueryError(
            f"limit must be a whole number of at least 1, got {limit!r}",
            hint="Pass the number of rows you want, for example `limit=10`.",
        )
    if num_candidates is not None and (
        isinstance(num_candidates, bool)
        or not isinstance(num_candidates, int)
        or num_candidates < limit
    ):
        raise QueryError(
            "num_candidates must be a whole number that is not below the "
            f"limit ({limit}), got {num_candidates!r}",
            hint="Use num_candidates=limit * 10 or more for a better recall, "
            "or leave it out for an exact search.",
        )


def _query_vector(value: object, index: VectorIndex) -> list[float]:
    """The vector of a vector search as a list of floats, checked against the
    index (the server would take a wrong one and fail, or, for a numpy array,
    the driver could not encode it).

    :param value: a sequence of finite numbers (a list, a tuple, a numpy array)
    :param index: the vector index that is searched
    :raises QueryError: not a sequence, or an element that is not a finite
        number (a bool and a text do not count)
    :raises EmbeddingDimensionError: the length is not `index.dimensions`
    """
    hint = (
        "Pass the embedding as a list of numbers, for example "
        "vector_search([0.1, 0.2, 0.3], path='embedding', limit=10)."
    )
    if not isinstance(value, Iterable) or isinstance(
        value, (str, bytes, bytearray, Mapping)
    ):
        raise QueryError(
            "query_vector takes a sequence of numbers, got "
            f"{type(value).__name__}",
            hint=hint,
        )
    try:
        items = list(value)
    except TypeError:  # a numpy array of no dimension
        raise QueryError(
            "query_vector takes a sequence of numbers, got "
            f"{type(value).__name__} of no dimension",
            hint=hint,
        ) from None
    numbers: list[float] = []
    for position, item in enumerate(items):
        if isinstance(item, (bool, str, bytes)) or item is None:
            raise QueryError(
                f"query_vector takes numbers, the element {position} is "
                f"{type(item).__name__}",
                hint=hint,
            )
        try:
            number = float(item)
        except (TypeError, ValueError):
            raise QueryError(
                f"query_vector takes numbers, the element {position} is "
                f"{type(item).__name__}",
                hint=hint,
            ) from None
        if not math.isfinite(number):
            raise QueryError(
                f"query_vector takes finite numbers, the element {position} "
                f"is {number}",
                hint=hint,
            )
        numbers.append(number)
    if len(numbers) != index.dimensions:
        raise EmbeddingDimensionError(
            f"the vector has {len(numbers)} numbers, but VectorIndex "
            f"'{index.name}' has {index.dimensions} dimensions",
            hint=f"Give a vector of {index.dimensions} numbers, made by the "
            "same model as the stored embeddings.",
        )
    return numbers
