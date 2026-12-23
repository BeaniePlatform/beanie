from collections.abc import Callable, Mapping, Sequence
from typing import Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from beanie._odm.fields.marker import Marker
from beanie._odm.fields.score_markers import VECTOR_SEARCH_SCORE
from beanie.exceptions import SearchDefinitionError

VectorSimilarity = Literal["euclidean", "cosine", "dotProduct"]

# The options that `Vector` and `Embedded` hand to `VectorIndex` unchanged.
# A new option goes into this tuple and into the fields of the three
# classes; `build_index` of both then copies it, and a test fails if a
# field of `Vector` or `Embedded` reaches no index.
_TEXT_OPTIONS = ("on_overflow", "max_chars", "truncator")


def _copy_options(source: object, names: Sequence[str]) -> dict[str, Any]:
    return {name: getattr(source, name) for name in names}


class EmbeddingResultLike(Protocol):
    embeddings: Sequence[Sequence[float]]


@runtime_checkable
class EmbeddingProvider(Protocol):
    """
    What `VectorIndex.embedder` must provide. `pydantic_ai.Embedder`
    satisfies it as is (`Embedder("openai:text-embedding-3-small")`), and
    so does any object with these two async methods. Beanie core never
    imports a provider SDK.
    """

    async def embed_documents(
        self,
        documents: Sequence[str],
        *,
        settings: Any = None,
    ) -> EmbeddingResultLike: ...

    async def embed_query(
        self,
        query: str,
        *,
        settings: Any = None,
    ) -> EmbeddingResultLike: ...


def _refuse_empty(field_name: str, value: str) -> None:
    if value == "":
        raise SearchDefinitionError(
            f"vector index {field_name} is empty",
            hint=f"Give the vector index a non-empty {field_name}.",
        )


def _refuse_small(label: str, dimensions: int) -> None:
    if dimensions < 1:
        raise SearchDefinitionError(
            f"vector index {label} has dimensions={dimensions}",
            hint="Dimensions is the length of the vector and must be 1 or more.",
        )


class VectorIndex(BaseModel):
    """
    Atlas Search vector index definition, assigned to a Document's
    ``Settings.search_indexes``.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    index_type: ClassVar[str] = "vectorSearch"

    name: str
    path: str
    dimensions: int
    similarity: VectorSimilarity
    filters: list[str] = Field(default_factory=list)
    # Optional client-side embedding: `source` is the text field to embed
    # into `path` when a document is written, using `embedder`. Not part of
    # the Atlas index definition. `on_overflow` says what to do with text
    # longer than the model accepts: "truncate" it or raise ("error").
    source: str | None = None
    embedder: EmbeddingProvider | None = None
    # How to handle a text longer than the model accepts. An index
    # with an embedder must choose, there is no silent default:
    # `max_chars` cuts the text by characters before it is sent (0
    # means never cut), `truncator` is a function str -> str that
    # cuts it your way (e.g. by tokens; runs before `max_chars`),
    # `on_overflow` is passed to the provider as its `truncate`
    # setting ("truncate", or "error" to let it refuse). Only some
    # providers honor `truncate` (OpenAI does not), so set
    # `max_chars` or a `truncator` when the text can be long.
    on_overflow: Literal["truncate", "error"] | None = None
    max_chars: int | None = Field(default=None, ge=0)
    truncator: Callable[[str], str] | None = None
    # Optional: path of a `str` field of the model where Beanie stores a hash
    # of the text the vector was made from. On write, the vector is made
    # again when the hash of the current text differs from the stored one.
    # Works without state management. Needs `source`.
    fingerprint: str | None = None

    @model_validator(mode="after")
    def _source_and_embedder_go_together(self) -> "VectorIndex":
        # a validator: pydantic wraps these errors in its ValidationError
        # (message kept); `Vector(...)` refuses the same mistakes with the
        # Beanie error itself
        _refuse_empty("name", self.name)
        _refuse_empty("path", self.path)
        _refuse_small(f"'{self.name}'", self.dimensions)
        if (self.source is None) != (self.embedder is None):
            raise SearchDefinitionError(
                "VectorIndex needs both source and embedder, or neither",
                hint="Give both source and embedder, or neither.",
            )
        if self.fingerprint is not None and self.source is None:
            raise SearchDefinitionError(
                "VectorIndex fingerprint needs a source",
                hint="Give a source for the fingerprint, or remove the fingerprint.",
            )
        if (
            self.embedder is not None
            and self.on_overflow is None
            and self.max_chars is None
            and self.truncator is None
        ):
            raise SearchDefinitionError(
                f"VectorIndex '{self.name}' has an embedder, so it "
                "must say what happens to a text longer than the "
                "model accepts: set on_overflow ('truncate' or "
                "'error'), max_chars (a limit in characters, 0 for "
                "no limit) or truncator (a function str -> str)",
                hint="Set on_overflow='truncate' or on_overflow='error', or max_chars, or truncator.",
            )
        return self

    def prepare_text(self, text: str) -> str:
        """The text as it is sent to the embedder: through
        `truncator`, then cut to `max_chars` (0 or unset: not
        cut)."""
        if self.truncator is not None:
            text = self.truncator(text)
        if self.max_chars:
            text = text[: self.max_chars]
        return text

    def provider_settings(self) -> dict[str, bool] | None:
        """The `settings` for the embedder call, `None` if
        `on_overflow` was not set."""
        if self.on_overflow is None:
            return None
        return {"truncate": self.on_overflow == "truncate"}

    def matches(self, server_definition: Mapping[str, Any]) -> bool:
        """
        Whether an index's `latestDefinition` as reported by Atlas is the
        definition declared here (a vector definition comes back verbatim).
        """
        return self.build_definition() == dict(server_definition)

    def build_definition(self) -> dict[str, Any]:
        fields: list[dict[str, Any]] = [
            {
                "type": "vector",
                "path": self.path,
                "numDimensions": self.dimensions,
                "similarity": self.similarity,
            }
        ]
        fields.extend(
            {"type": "filter", "path": filter_path}
            for filter_path in self.filters
        )
        return {"fields": fields}


class Vector(Marker):
    """
    `Annotated` metadata that declares a vector index on a `list[float]`
    field, instead of listing a `VectorIndex` in `Settings.search_indexes`:

    ```python
    class Product(Document):
        category: Annotated[str, VectorFilter()]
        embedding: Annotated[
            list[float], Vector(dimensions=1536, similarity="cosine")
        ]
    ```

    Takes the options of `VectorIndex` (`source`, `embedder`, `fingerprint`,
    `on_overflow`, `filters`). The index is named `<field>_vector` unless
    `name` says otherwise, and is merged with `Settings.search_indexes`: the
    same name with the same definition is one index, a different definition
    is an error at init.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    dimensions: int = Field(ge=1)
    similarity: VectorSimilarity
    name: str | None = Field(default=None, min_length=1)
    filters: tuple[str, ...] = ()
    source: str | None = None
    embedder: EmbeddingProvider | None = None
    on_overflow: Literal["truncate", "error"] | None = None
    max_chars: int | None = Field(default=None, ge=0)
    truncator: Callable[[str], str] | None = None
    fingerprint: str | None = None

    def build_index(self, field: str) -> "VectorIndex":
        return VectorIndex(
            name=self.name or f"{field}_vector",
            path=field,
            dimensions=self.dimensions,
            similarity=self.similarity,
            filters=list(self.filters),
            **_copy_options(
                self, ("source", "embedder", "fingerprint", *_TEXT_OPTIONS)
            ),
        )


class Embedded(Marker):
    """
    `Annotated` metadata on a `str` field: the text is embedded when the
    document is written, and its vector and a fingerprint of the text are
    kept in two sibling fields that Beanie adds to the model, so the stored
    document stays flat:

    ```python
    class Product(Document):
        description: Annotated[
            str,
            Embedded(
                embedder=embedder,
                dimensions=1536,
                similarity="cosine",
                max_chars=8000,
            ),
        ]

    # stored: {description: "...", description_embedding: [...],
    #          description_embedding_hash: "ab12..."}
    ```

    It is the explicit form (a `VectorIndex` with `source`, `embedder` and
    `fingerprint`, plus the two fields) in one line, and works the same way
    with embedding on write, `reembed()` and the embedding worker. Queries
    by the text field are unchanged; search the vector with
    `path="description_embedding"`. The generated fields are not known to
    type checkers; declare them yourself (the explicit form) when you want
    typed access.

    The names default to `<field>_embedding` and `<field>_embedding_hash`
    and the index to `<field>_embedded`; `vector_field`, `hash_field` and
    `name` change them. A model that already declares a field with a
    generated name is an error at init.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    embedder: EmbeddingProvider
    dimensions: int = Field(ge=1)
    similarity: VectorSimilarity
    name: str | None = Field(default=None, min_length=1)
    vector_field: str | None = Field(default=None, min_length=1)
    hash_field: str | None = Field(default=None, min_length=1)
    filters: tuple[str, ...] = ()
    on_overflow: Literal["truncate", "error"] | None = None
    max_chars: int | None = Field(default=None, ge=0)
    truncator: Callable[[str], str] | None = None

    def vector_name(self, field: str) -> str:
        return self.vector_field or f"{field}_embedding"

    def hash_name(self, field: str) -> str:
        return self.hash_field or f"{field}_embedding_hash"

    def build_index(self, field: str) -> "VectorIndex":
        return VectorIndex(
            name=self.name or f"{field}_embedded",
            path=self.vector_name(field),
            dimensions=self.dimensions,
            similarity=self.similarity,
            filters=list(self.filters),
            source=field,
            embedder=self.embedder,
            fingerprint=self.hash_name(field),
            **_copy_options(self, _TEXT_OPTIONS),
        )


class VectorFilter(Marker):
    """
    `Annotated` metadata that makes a field a filter of the vector index
    (`$vectorSearch.filter`), so it does not have to be repeated in
    `VectorIndex(filters=[...])`. Without `index` it joins every vector
    index of the model, with `index="name"` only that one.
    """

    index: str | None = None


class AutoEmbedIndex(BaseModel):
    """
    Atlas automated-embedding index, assigned to a Document's
    ``Settings.search_indexes``: Atlas itself generates and stores the
    embeddings of the text field at `path`, and keeps them in sync whenever
    that field changes, whichever client wrote the change. No embedding
    field is stored on the document and no embedding provider is needed;
    search it with a text query:

    ```python
    class Product(Document):
        description: str

        class Settings:
            search_indexes = [
                AutoEmbedIndex(
                    name="auto", path="description", model="voyage-4"
                )
            ]

    await Product.vector_search(
        "running footwear", path=Product.description, limit=5
    ).to_list()
    ```

    Needs Atlas or a self-managed Community 8.2+ deployment; not available
    on mongodb-atlas-local. `model` is one of the Voyage AI models Atlas
    offers (`voyage-4`, `voyage-4-lite`, `voyage-4-large`, ...).
    """

    index_type: ClassVar[str] = "vectorSearch"

    name: str
    path: str
    model: str
    filters: list[str] = Field(default_factory=list)

    def matches(self, server_definition: Mapping[str, Any]) -> bool:
        """
        Whether an index's `latestDefinition` as reported by Atlas is the
        definition declared here (it comes back verbatim).
        """
        return self.build_definition() == dict(server_definition)

    def build_definition(self) -> dict[str, Any]:
        fields: list[dict[str, Any]] = [
            {
                "type": "autoEmbed",
                "modality": "text",
                "path": self.path,
                "model": self.model,
            }
        ]
        fields.extend(
            {"type": "filter", "path": filter_path}
            for filter_path in self.filters
        )
        return {"fields": fields}


def VectorSearchScore(default: float = 0.0) -> Any:
    """
    Sentinel default for a projection-model field that should be
    populated with Atlas's ``{"$meta": "vectorSearchScore"}`` value
    after a `.vector_search()` call, e.g.:

    ```python
    class ProductResult(Product):
        score: float = VectorSearchScore()
    ```

    Detected via `json_schema_extra`
    (`beanie._odm.utils.typing.get_extra_field_info`).
    """
    return Field(
        default=default, json_schema_extra={VECTOR_SEARCH_SCORE: True}
    )
