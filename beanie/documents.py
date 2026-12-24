from collections.abc import Callable, Coroutine, Iterable, Mapping
from datetime import datetime
from typing import (
    Any,
    ClassVar,
    Self,
    TypeAlias,
    TypeVar,
    Unpack,
    cast,
)
from uuid import UUID

from bson import DBRef
from pydantic import (
    AliasChoices,
    AliasGenerator,
    BaseModel,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    model_validator,
)
from pydantic_core.core_schema import (
    CoreSchema,
    wrap_serializer_function_ser_schema,
)
from pymongo import InsertOne, ReplaceOne
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.results import DeleteResult
from typing_extensions import ParamSpec

from beanie._deprecation import warn_member
from beanie._moved import publish
from beanie._odm import binding
from beanie._odm.actions import (
    ActionDirections,
    AfterSink,
    AfterWrite,
    EventTypes,
    HookErrorHandler,
    SkipActionsOn,
    check_on_hook_error,
    check_skip_names,
    resolve_skip,
)
from beanie._odm.bulk import BulkWriter, WriterResult
from beanie._odm.cascade import (
    CascadeKind,
    StepAction,
    apply_groups,
    build_many_plan,
    build_plan,
    run_after,
    run_links,
)
from beanie._odm.companions import Companions, companions_of
from beanie._odm.database_context import (
    DatabaseRef,
    adopt,
    bound_to,
    database_to_remember,
    not_initialized,
    same_database,
)
from beanie._odm.embedding import (
    EMBED_ACTION,
    embed_document,
    embed_for_write,
)
from beanie._odm.embedding import (
    reembed as reembed_documents,
)
from beanie._odm.embedding import (
    reembed_stale as reembed_stale_documents,
)
from beanie._odm.enums import ViewChange
from beanie._odm.fields import (
    BackLink,
    BackLinkList,
    BeanieObjectId,
    DeleteRules,
    FieldRef,
    Link,
    LinkInfo,
    LinkList,
    LinkTypes,
    RestoreRules,
    WriteRules,
)
from beanie._odm.fields.link import (
    _on_the_path,
    check_link_rule,
)
from beanie._odm.fields.search import SearchIndex
from beanie._odm.fields.sensitive import wrapped_on_assignment
from beanie._odm.fields.stored_context import SELF_VALIDATION_CONTEXT
from beanie._odm.fields.stored_file import bind_files, file_fields
from beanie._odm.fields.vector import AutoEmbedIndex, VectorIndex
from beanie._odm.interfaces.aggregate import AggregateModelInterface
from beanie._odm.interfaces.bulk import BulkWriterModelInterface
from beanie._odm.interfaces.detector import DetectionModelInterface
from beanie._odm.interfaces.find import FindModelInterface
from beanie._odm.interfaces.getters import GettersModelInterface
from beanie._odm.interfaces.relations import RelationsModelInterface
from beanie._odm.interfaces.state import StateModelInterface
from beanie._odm.lifecycle import Lifecycle, Origin, settle
from beanie._odm.models import InspectionResult
from beanie._odm.namespaces import (
    DocumentModelGroup,
    FamilyGroup,
    LinksGroup,
    NameGroup,
    StateKeysGroup,
    ViewModelGroup,
)
from beanie._odm.operators.find.comparison import id_filter
from beanie._odm.operators.update.general import (
    CurrentDate,
    Inc,
)
from beanie._odm.operators.update.general import (
    Set as SetOperator,
)
from beanie._odm.persistence import (
    _ConditionNotMetError,
    assign_client_id,
    delete_row,
    explain_no_match,
    insert_before_update,
    insert_row,
    refuse_session_with_writer,
    replace_row,
    save_changes_row,
    save_row,
    update_row,
)
from beanie._odm.queries.delete import DeleteMany
from beanie._odm.queries.find_options import ReadOptions
from beanie._odm.queries.scope import (
    MARKED_ROW_RULE,
    deleted_key_of,
    refuse_restore_without_soft_delete,
    restore_update,
    soft_delete_mark,
)
from beanie._odm.queries.update import UpdateMany
from beanie._odm.refresh import (
    MergeStrategy,
    apply_local_changes,
    copy_keeping_links,
    merge_strategy_of,
    plan_local_changes,
)
from beanie._odm.revision import RevisionChange
from beanie._odm.row_gateway import RowGateway
from beanie._odm.settings.config import DocumentConfig, ViewConfig
from beanie._odm.state import (
    DocumentState,
    tracked_state,
)
from beanie._odm.stored_keys import DELETED_FIELD
from beanie._odm.utils.driver_errors import (
    DRIVER_CALL_ERRORS,
    reraise,
    wrap_driver_errors,
)
from beanie._odm.utils.driver_options import (
    for_command,
    refuse_unknown_arguments,
    wrapping_unknown_options,
)
from beanie._odm.utils.encoder import Encoder
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.field_shapes import read_keys_of_field, stored_key
from beanie._odm.utils.parsing import (
    graft_set_members,
    merge_models,
    set_member_paths,
)
from beanie._odm.utils.pre_init_links import refuse_before_init
from beanie._odm.utils.pristine import repair_inherited_defaults
from beanie._odm.utils.query_checks import (
    refuse_id_mutation,
    refuse_on_conflict,
    require_bool,
)
from beanie._odm.utils.typing import (
    extract_id_class,
)
from beanie._odm.utils.write_guards import refuse_unsaved
from beanie._odm.write_call import (
    NOT_WRITTEN,
    WriteCall,
    prepare_many,
    run_write,
    validate_many,
)
from beanie.exceptions import (
    DocumentNotFoundError,
    DocumentNotSavedError,
    ModelError,
    NotSupportedError,
    QueryError,
    ReplaceError,
    RevisionConflictError,
    UsageError,
)

SKIP_SYNC_REMOVED = (
    "skip_sync was removed in Beanie 3: the document is always synced by an "
    "atomic operation. Remove the skip_sync argument."
)

FindType = TypeVar("FindType", bound="Document | View")
DocType = TypeVar("DocType", bound="Document")
P = ParamSpec("P")
R = TypeVar("R")
AsyncDocMethod: TypeAlias = Callable[P, Coroutine[Any, Any, R]]
DocumentProjectionType = TypeVar("DocumentProjectionType", bound=BaseModel)


def _rows_not_written(error: Exception, count: int, ordered: bool) -> set[int]:
    """The positions of the rows an `insert_many` that failed did not write.

    The server names the refused rows in `writeErrors`. An ordered write
    stopped at the first refusal, so the rows before it were written and the
    rest were not; an unordered write sent every row, so only the refused ones
    were not written. Without that list (a network error, a write concern
    error) nothing is known and every row counts as not written.
    """
    details = getattr(error, "details", None)
    refusals = (
        details.get("writeErrors") if isinstance(details, dict) else None
    )
    indexes = {
        item["index"]
        for item in refusals or ()
        if isinstance(item, dict) and isinstance(item.get("index"), int)
    }
    if not indexes:
        return set(range(count))
    if ordered:
        return set(range(min(indexes), count))
    return indexes


def _is_written_by(cls: type["Document"], item: Any) -> bool:
    """Whether `cls.insert_one`, `insert_many` and `replace_many` take `item`:
    an instance of `cls` that is written into the collection of `cls`."""
    return isinstance(item, cls) and binding.shares_collection(cls, type(item))


def _class_mismatch_hint(
    cls: type["Document"], item: Any, call: str, where: str
) -> str:
    """The hint of the refusal of an element that `cls.<call>` does not take;
    `where` says where it stands."""
    if not isinstance(item, cls):
        if call == "insert_one":
            return (
                "Pass an instance of the class, for example "
                "Model.insert_one(Model(name='x'))."
            )
        return f"Put only {cls.__name__} instances in {where}."
    text = f"Put only {cls.__name__} instances in {where}."
    if call == "insert_one":
        text += " For example Model.insert_one(Model(name='x'))."
    found = type(item).__name__
    if binding.family_of(cls).class_id is not None and (
        binding.bound(type(item)) is None
    ):
        return (
            f"{text} {found} is a member of the class family of "
            f"{cls.__name__} but init_beanie did not set it up: put it in "
            f"document_models of init_beanie."
        )
    return (
        f"{text} {found} has a collection of its own: call "
        f"{found}.{call}(...) on it, or set is_root = True in the Settings "
        f"of {cls.__name__} to write the subclasses into its collection."
    )


def json_schema_extra(schema: dict[str, Any], model: type["Document"]) -> None:
    excluded = {
        info.alias or name
        for name, info in model.model_fields.items()
        if info.exclude
    }
    if not excluded:
        return
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for key in excluded:
            properties.pop(key, None)
    required = schema.get("required")
    if isinstance(required, list):
        remaining = [key for key in required if key not in excluded]
        if remaining:
            schema["required"] = remaining
        else:
            schema.pop("required", None)


def _stored_alias(s: str) -> str:
    if s == "id":
        return "_id"
    return s


def _validation_alias(s: str) -> str | AliasChoices:
    """`id` is read from `id` and from the stored `_id`; `id` comes first, so
    a missing required `id` is a Pydantic error at `id`, the name the user
    wrote."""
    if s == "id":
        return AliasChoices("id", "_id")
    return s


document_alias_generator = AliasGenerator(
    alias=_stored_alias, validation_alias=_validation_alias
)


def _keep_the_id_keys_apart(cls: type["Document"]) -> None:
    """The one place that decides which key is the id of the document and
    which is a field of the model. The id is stored as `_id` and is read
    from `_id` and from the input key `id`.

    A field other than `id` that is stored under or read from `_id` is
    refused. When another field of the class is read from the key `id`
    (`Field(alias="id")`), that key belongs to the field and the document id
    is read from `_id` only, in a stored row and in the input alike. The
    class then reads no field by its name alone: each field that is read
    from other keys gets its name as one more choice."""
    fields = cls.model_fields
    for name, other in fields.items():
        keys = [
            stored_key(name, other.alias),
            *read_keys_of_field(name, other),
        ]
        if name != "id" and "_id" in keys:
            raise ModelError(
                f"{cls.__name__}: the field '{name}' uses the key '_id', "
                "which is the id of the document",
                hint='Declare the id as `id: int = Field(alias="_id")`, '
                "or give the field another name.",
            )
    claimants = [
        name
        for name, other in fields.items()
        if name != "id" and "id" in read_keys_of_field(name, other)
    ]
    if not claimants:
        return
    claimant = claimants[0]
    info = fields["id"]
    reads = info.validation_alias
    if isinstance(reads, AliasChoices) and reads.choices == ["id", "_id"]:
        info.validation_alias = info.alias
    config = cls.model_config
    if config.get("validate_by_alias") is False:
        raise ModelError(
            f"{cls.__name__}: the field '{claimant}' is read from the key "
            "'id', and the class reads no field by its alias "
            "(validate_by_alias=False)",
            hint="Remove validate_by_alias=False, or give the field another "
            "alias than 'id'.",
        )
    # the name `id` must not read the document id as well: no field is read
    # by its name alone, each field that has other keys gets its name as the
    # last choice (an explicit validate_by_name wins over populate_by_name)
    config["populate_by_name"] = False
    config["validate_by_name"] = False
    for name, other in fields.items():
        if name != "id":
            other.validation_alias = _with_its_name(name, other)
    cls.model_rebuild(force=True)


def _with_its_name(name: str, info: Any) -> Any:
    """The validation alias of a field that is also read by its name: its own
    alias objects (a text, an `AliasPath`, every choice) first, the name last."""
    own = info.validation_alias
    if own is None:
        own = info.alias or name
    choices = own.choices if isinstance(own, AliasChoices) else [own]
    if name in choices:
        return own
    return AliasChoices(*choices, name)


def _write_on_the_path(document: Any, handler: Any, info: Any) -> Any:
    """Write `document` with itself on the path of the dump, also a document
    that has no id (it is told apart by the object itself, see
    `document_identity`). A document that is on the path already (a linked
    one, written by the serializer of the links) is written as it is."""
    with _on_the_path(document):
        return handler(document)


def _unset_back_link(info: LinkInfo, from_json: bool) -> Any:
    """The value of a back link field that nobody gave. A single optional
    back link is None. A required single one is an empty `BackLink` (a
    required field has no other valid value), and a list, optional or not,
    holds that one empty `BackLink` until it is loaded. A JSON input says an
    empty back link as the object that names its collection."""
    if info.link_type is LinkTypes.OPTIONAL_BACK_DIRECT:
        return None
    target = cast("type[Document]", info.document_class)
    placeholder: Any = (
        {"collection": target.beanie_model.collection_name}
        if from_json
        else BackLink(target)
    )
    if info.link_type is LinkTypes.BACK_DIRECT:
        return placeholder
    return [placeholder]


class Document(
    DetectionModelInterface,
    FindModelInterface,
    AggregateModelInterface,
    RelationsModelInterface,
    GettersModelInterface,
    StateModelInterface,
    BulkWriterModelInterface,
):
    """
    Document Mapping class.

    Fields:

    - `id` - MongoDB document ObjectID "_id" field.
    Mapped to the BeanieObjectId class
    """

    model_config = ConfigDict(
        ignored_types=(NameGroup,),
        json_schema_extra=json_schema_extra,
        populate_by_name=True,
        alias_generator=document_alias_generator,
    )

    beanie_config: ClassVar[DocumentConfig | None] = None

    id: BeanieObjectId | None = Field(
        default=None, description="MongoDB document ObjectID"
    )

    @classmethod
    def search_indexes(
        cls,
    ) -> list[SearchIndex | VectorIndex | AutoEmbedIndex]:
        """
        The search indexes of the model as `init_beanie` builds them, in
        declaration order, as copies: the ones in `Settings.search_indexes`,
        the ones of `Vector` annotations, and for a soft delete model the
        stored deleted key (`_deleted_at`, `deleted_at` under
        `v2_compatibility`, or `Settings.deleted_key`) already in the
        `filters` of every vector index. A filter written by hand stays as
        written; a model without soft delete gets no mark.
        """
        return [
            index.model_copy(deep=True)
            for index in cls.beanie_model.settings.search_indexes
        ]

    @classmethod
    @wrap_driver_errors
    async def index_names(
        cls,
        *,
        session: AsyncClientSession | None = None,
        **pymongo_kwargs: Any,
    ) -> list[str]:
        """List the names of all indexes on this model's collection.

        Follows the active `Database` context block when one is open, else the
        model's default database.

        :param session: optional MongoDB client session
        :param pymongo_kwargs: extra PyMongo `list_indexes` options
        :return: list of index names in the order returned by the server
        """
        collection = cls.beanie_model.pymongo_collection()
        options = for_command(pymongo_kwargs)
        with wrapping_unknown_options("index_names()", options):
            cursor = await collection.list_indexes(session=session, **options)
            return [index["name"] async for index in cursor]

    @classmethod
    @wrap_driver_errors
    async def index_usage(
        cls,
        *,
        session: AsyncClientSession | None = None,
        max_time_ms: int | None = None,
        **pymongo_kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Read `$indexStats` entries for this model's collection without
        prepending a scope `$match` stage.

        Follows the active `Database` context block when one is open, else the
        model's default database.

        :param session: optional MongoDB client session
        :param max_time_ms: optional server time limit in milliseconds
        :param pymongo_kwargs: extra PyMongo `aggregate` options
        :return: list of `$indexStats` documents returned by the server
        """
        collection = cls.beanie_model.pymongo_collection()
        options = for_command(pymongo_kwargs)
        if max_time_ms is not None:
            options["maxTimeMS"] = max_time_ms
        with wrapping_unknown_options("index_usage()", options):
            cursor = await collection.aggregate(
                [{"$indexStats": {}}],
                session=session,
                **options,
            )
            return [entry async for entry in cursor]

    @classmethod
    async def custom_init(cls) -> None:
        """A hook that `init_beanie` awaits once for this class, after the
        class is set up. Override it as an async classmethod; the default
        does nothing. Anything else named `custom_init` is refused at init."""

    # The name groups: one descriptor each, read the registry
    beanie_model: ClassVar[NameGroup[DocumentModelGroup]] = NameGroup(
        DocumentModelGroup
    )
    beanie_links: ClassVar[NameGroup[LinksGroup]] = NameGroup(LinksGroup)
    beanie_family: ClassVar[NameGroup[FamilyGroup]] = NameGroup(FamilyGroup)
    # On the class the references to the stored keys, on an instance the
    # state that tracks the changes and the values of the keys
    beanie_state: ClassVar[NameGroup[DocumentState, StateKeysGroup]] = (
        NameGroup(
            lambda _cls, document: tracked_state(document), StateKeysGroup
        )
    )

    # State
    # not public: the name of the revision in a model is free for the user;
    # read it through `beanie_state.revision_id`
    beanie_revision_id: UUID | None = Field(
        default=None, exclude=True, repr=False
    )
    # The companions of the document in one object: its state
    # (the baseline), the lifecycle marks and the database it was loaded from
    # or inserted into (None in a process that uses a single database).
    _beanie: Companions | None = PrivateAttr(default=None)

    def __copy__(self) -> Self:
        copied = super().__copy__()
        mine = self._beanie
        if mine is not None:
            # the copy owns its companions from the start: a later change of
            # this document must not reach the copy, nor the other way round
            copied._beanie = mine.made_for(copied)
        return copied

    @property
    def _loaded_from(self) -> DatabaseRef | None:
        found = self._beanie
        return None if found is None else found.loaded_from

    @_loaded_from.setter
    def _loaded_from(self, ref: DatabaseRef | None) -> None:
        companions_of(self).loaded_from = ref

    def model_post_init(self, context: Any, /) -> None:
        # the file fields of the document learn whose they are
        if file_fields(type(self)):
            bind_files(self)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        """The schema of the document, with a JSON serializer that puts the
        document on the path of the dump while it is written, so a link that
        leads back to it is written as a reference. It is part of the schema,
        not a model serializer of the class, so the class stays usable for
        GraphQL types and other tools that refuse model serializers."""
        schema = handler(source_type)
        if source_type is cls:
            target = cast("dict[str, Any]", handler.resolve_ref_schema(schema))
            if "serialization" not in target:
                target["serialization"] = wrap_serializer_function_ser_schema(
                    _write_on_the_path, info_arg=True, when_used="always"
                )
        return schema

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        # a class made after init_beanie() of a parent or a sibling
        repair_inherited_defaults(cls)
        _keep_the_id_keys_apart(cls)

    @classmethod
    def _set_collection(cls, collection: AsyncCollection) -> None:
        """
        Collection setter
        """
        cls.beanie_model.settings.bind_collection(collection)

    def is_same_database(self, other: Any) -> bool:
        """
        Whether `other` (a document or a query) uses the same database as
        this document: the same client and the same database name. `==`
        compares the data of two documents only.

        :raises UsageError: `other` is not a document or a query
        """
        return same_database(self, other)

    def remembered_database(self) -> AsyncDatabase | None:
        """The database this document was loaded from or inserted into."""
        ref = self._loaded_from
        return None if ref is None else ref.database

    def database_model(self) -> type["Document"]:
        """The class whose default database is the fallback."""
        return type(self)

    def _own_database(self) -> AsyncDatabase | None:
        return self.remembered_database()

    def _links_read_where_i_do(self) -> None:
        ref = self._loaded_from
        if ref is None:
            return
        for name in self.beanie_links.fields or ():
            value = getattr(self, name, None)
            for item in value if isinstance(value, list) else (value,):
                if isinstance(item, Link) and item._database_ref is None:
                    item._remember_database(ref)

    def remember_loaded_from(self, ref: DatabaseRef) -> None:
        """Mark this document as loaded from the database of `ref`. The links
        of the document read that database too."""
        self._loaded_from = ref
        if file_fields(type(self)):
            bind_files(self)
        for name in self.beanie_links.fields or ():
            value = getattr(self, name, None)
            for item in value if isinstance(value, list) else (value,):
                if isinstance(item, Link):
                    # a link shared with a document of another database keeps
                    # the database it was given first
                    if item._database_ref is None:
                        item._remember_database(ref)
                elif (
                    isinstance(item, Document)
                    and item.remembered_database() is None
                ):
                    # a target that came with the read is of this database
                    item.remember_loaded_from(ref)

    @classmethod
    def _set_database(cls, database: AsyncDatabase) -> None:
        """
        Database setter
        """
        cls.beanie_model.settings.bind_database(database)

    @classmethod
    def _set_collection_name(cls, name: str) -> None:
        """
        Collection name setter
        """
        cls.beanie_model.settings.name = name

    @classmethod
    def _add_child(cls, name: str, clas: type["Document"]) -> None:
        _ = cls.beanie_model.settings  # refuses a class that is not set up
        binding.add_child(cls, name, clas)
        parent = binding.family_of(cls).parent
        if parent is not None:
            parent._add_child(name, clas)

    @classmethod
    def _fill_back_refs(cls, values: Any, from_json: bool = False) -> Any:
        """Give every back link field that the input leaves out the value of
        an unset field of its shape (see `_unset_back_link`). A field that has
        a default of its own keeps it. The mapping of the caller is never
        changed: the fill works on a copy, made only when something is put in.
        Input that is not a mapping goes to pydantic untouched. Before
        `init_beanie` the class knows no link fields and nothing happens."""
        link_fields = binding.link_fields_of(cls)
        if not link_fields or not isinstance(values, Mapping):
            return values
        fields = cls.model_fields
        filled: dict[Any, Any] | None = None
        for name, info in link_fields.items():
            if not info.link_type.is_back:
                continue
            field = fields.get(name)
            if field is None or not field.is_required():
                continue
            if name in values or (field.alias and field.alias in values):
                continue
            if filled is None:
                filled = dict(values)
            filled[name] = _unset_back_link(info, from_json)
        return values if filled is None else filled

    @model_validator(mode="before")
    @classmethod
    def _fill_back_refs_validator(
        cls, values: Any, info: ValidationInfo
    ) -> Any:
        if binding.bound(cls) is None:
            refuse_before_init(cls)
        return cls._fill_back_refs(values, info.mode == "json")

    @model_validator(mode="after")
    def _put_links_in_link_lists(self) -> "Document":
        """The value of every field that holds a list of links is a
        `LinkList`, whatever way the document came. Before
        `init_beanie` the class knows no link fields and nothing happens."""
        for name, info in (binding.link_fields_of(type(self)) or {}).items():
            if info.link_type.is_list:
                value = self.__dict__.get(name)
                wanted = BackLinkList if info.link_type.is_back else LinkList
                if isinstance(value, list) and type(value) is not wanted:
                    # a back link list that nobody gave and nobody fetched
                    # is not loaded; a list that is empty on the other side
                    # of a fetch is
                    # the values of a pydantic model live in `__dict__`; this
                    # is not an assignment by the caller (`__setattr__` would
                    # validate again and mark the field as set)
                    if info.link_type.is_back:
                        vars(self)[name] = BackLinkList(
                            value, loaded=name in self.model_fields_set
                        )
                    else:
                        vars(self)[name] = LinkList(value)
        return self

    def __setattr__(self, name: str, value: Any) -> None:
        """A list given to a field that holds a list of links becomes a
        `LinkList`. A plain value given to a `Sensitive[T]`
        field of the document is wrapped as at creation."""
        value = wrapped_on_assignment(type(self), name, value)
        if isinstance(value, list):
            info = (binding.link_fields_of(type(self)) or {}).get(name)
            if info is not None and info.link_type.is_list:
                # a value of the wanted class stays as it is, with its
                # loaded flag (an unfetched back list given back stays so)
                wanted = BackLinkList if info.link_type.is_back else LinkList
                if type(value) is not wanted:
                    value = wanted(value)
        super().__setattr__(name, value)

    @classmethod
    async def get(
        cls: type["DocType"],
        document_id: Any,
        **options: Unpack[ReadOptions],
    ) -> "DocType | None":
        if document_id is None:
            raise QueryError(
                f"{cls.__name__}.get() needs an id, got None",
                hint="Pass a valid document id to get(), not None.",
            )
        id_annotation = cls.model_fields["id"].annotation
        id_class = extract_id_class(id_annotation)
        if not isinstance(document_id, id_class):
            target_type: Any = (
                id_annotation if id_annotation is not None else id_class
            )
            try:
                document_id = TypeAdapter(target_type).validate_python(
                    document_id
                )
            except ValidationError as error:
                raise QueryError(
                    f"{cls.__name__}.get() got an id that does not fit the "
                    f"id of {cls.__name__} (got {type(document_id).__name__})",
                    hint=f"Pass a valid {id_class.__name__} value to {cls.__name__}.get().",
                ) from error
        return await cls.find_one(
            id_filter(f"{cls.__name__}.get()", document_id), **options
        )

    async def refresh(
        self,
        *,
        merge_strategy: MergeStrategy = MergeStrategy.REMOTE,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
    ) -> None:
        """
        Bring this document up to the state of the database.

        Reads the row of this document from its collection (the query cache
        is not used, linked documents are not fetched) and merges it in. No
        hook runs, nothing is validated or written. After the merge the saved
        state is the stored one, so `beanie_state.is_changed` and
        `beanie_state.changes()` list only the changes that exist in this
        document and not in the database.

        - `MergeStrategy.REMOTE` (default): every stored value is copied in,
          unsaved local changes are lost, frozen fields are written too.
        - `MergeStrategy.LOCAL`: the unsaved local changes stay on top of the
          stored values (where both sides changed the same value, the local
          one wins). Needs state management. If a local change cannot be
          applied to the stored document, `ApplyChangesError` is raised and
          the document is left as it was. A change inside a list, and the
          removal of a key of a dict, is a change of the whole list or
          dict: the local list or dict replaces the stored one, so an
          element that someone else pushed in the meantime is lost.

        Link fields take the stored link; a link that is fetched here stays
        fetched when the stored one points to the same document.

        ```python
        await product.refresh()
        await product.refresh(merge_strategy=MergeStrategy.LOCAL)
        ```

        :param merge_strategy: `MergeStrategy.REMOTE` or `MergeStrategy.LOCAL`;
            a string is refused.
        :param session: Optional[AsyncClientSession] - pymongo session; the
            row is read inside it, so a transaction sees its own writes.
        :param with_deleted: bool - the stored row may be marked as deleted
            (soft delete); without it a marked row is not found.
        :raises UpdateError: wrong strategy.
        :raises StateManagementOffError: `local` without state management.
        :raises DocumentNotSavedError: the document has no id.
        :raises StateNotSavedError: `local` and there is no saved state.
        :raises DocumentNotFoundError: there is no stored row.
        """
        with bound_to(self) as database:
            strategy = merge_strategy_of(merge_strategy)
            keep_local = strategy is MergeStrategy.LOCAL
            if keep_local:
                self.beanie_state._ensure_enabled()
            if self.id is None:
                raise with_place(
                    DocumentNotSavedError(
                        "a document without an id cannot refresh",
                        hint="Insert the document first, then call refresh().",
                    ),
                    model=type(self),
                    document_id=self.id,
                )
            plan = (
                plan_local_changes(
                    self,
                    self.beanie_state.changes(),
                    self.beanie_state.saved_state,
                )
                if keep_local
                else []
            )
            stored = (
                await type(self)
                .find_one(
                    id_filter(f"{type(self).__name__}.refresh()", self.id),
                    ignore_cache=True,
                    session=session,
                    with_deleted=with_deleted,
                )
                ._in_database(database)
            )
            if stored is None:
                await explain_no_match(
                    self,
                    expected_revision=None,
                    checking_revision=False,
                    with_deleted=with_deleted,
                    session=session,
                    database=database,
                )
            if keep_local:
                # all or nothing: the local changes go on the stored copy first,
                # this document is not touched if they cannot be applied
                apply_local_changes(stored, plan)
            copy_keeping_links(
                self,
                stored,
                lambda: merge_models(self, stored, allow_frozen=True),
            )
            if self.beanie_model.use_state_management:
                self.beanie_state._adopt(stored.beanie_state)
            settle(self)

    async def sync(
        self,
        merge_strategy: MergeStrategy = MergeStrategy.REMOTE,
        *,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
    ) -> None:
        """
        The Beanie 2 name of `refresh()`: it warns and does what `refresh()`
        does, with the same arguments.
        """
        warn_member("Document.sync()")
        await self.refresh(
            merge_strategy=merge_strategy,
            session=session,
            with_deleted=with_deleted,
        )

    async def insert(
        self: Self,
        *,
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> Self:
        check_link_rule(link_rule, WriteRules)
        if bulk_writer is not None:
            check_on_hook_error(on_hook_error)
            resolve_skip(skip_actions, skip_actions_on)
            check_skip_names(type(self), skip_actions)
            refuse_session_with_writer(session, bulk_writer)
            return await self._queue_insert(
                bulk_writer=bulk_writer,
                link_rule=link_rule,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                on_hook_error=on_hook_error,
            )
        return await self._insert_run(
            link_rule=link_rule,
            session=session,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            on_hook_error=on_hook_error,
        )

    async def _insert_run(
        self: Self,
        *,
        link_rule: WriteRules,
        session: AsyncClientSession | None,
        skip_actions: list[ActionDirections | str] | None,
        skip_actions_on: SkipActionsOn | None,
        before_done: bool = False,
        after_sink: AfterSink | None = None,
        database: AsyncDatabase | None = None,
        if_absent: bool = False,
        on_hook_error: HookErrorHandler | None = None,
    ) -> Self:
        """The write of `insert`. The cascade calls it for a linked
        document with `before_done=True`: the plan ran its before hooks;
        `if_absent` is for one that has an id."""
        with bound_to(self, database) as bound:
            call = WriteCall.of(
                self,
                EventTypes.INSERT,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                session=session,
                gives_id=True,
                validates=True,
                takes_baseline=True,
                before_done=before_done,
                after_sink=after_sink,
                on_hook_error=on_hook_error,
            )

            async def write(call: WriteCall) -> object:
                written = await insert_row(
                    self,
                    link_rule=link_rule,
                    session=session,
                    skip_links=call.skip_links,
                    database=bound,
                    if_absent=if_absent,
                    on_hook_error=call.on_hook_error,
                )
                return None if written else NOT_WRITTEN

            await run_write(self, call, write)
            return self

    async def create(
        self: Self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> Self:
        return await self.insert(
            session=session,
            bulk_writer=bulk_writer,
            link_rule=link_rule,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            on_hook_error=on_hook_error,
        )

    @classmethod
    async def insert_one(
        cls: type[DocType],
        document: DocType,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> DocType:
        check_link_rule(link_rule, WriteRules)
        if not _is_written_by(cls, document):
            raise QueryError(
                f"{cls.__name__}.insert_one takes an instance of "
                f"{cls.__name__}, got {type(document).__name__}",
                hint=_class_mismatch_hint(
                    cls, document, "insert_one", "this call"
                ),
            )
        return await document.insert(
            link_rule=link_rule,
            session=session,
            bulk_writer=bulk_writer,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            on_hook_error=on_hook_error,
        )

    async def _queue_insert(
        self: Self,
        bulk_writer: "BulkWriter",
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        validated: bool = False,
        before_done: bool = False,
        database: AsyncDatabase | None = None,
        if_absent: bool = False,
        on_hook_error: HookErrorHandler | None = None,
    ) -> Self:
        """Put the insert on the writer. The id is made here, on the
        client, so the object has it before the write and the after-insert
        hooks see it. A wrong `skip_actions_on` is refused when the call is
        built, before anything is queued. With `link_rule=WRITE` the whole
        plan of the cascade goes on the writer: the linked documents, this
        document, then the back linked documents."""
        with bound_to(self, database, adopt_new=False) as bound:
            call = WriteCall.of(
                self,
                EventTypes.INSERT,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                writer=bulk_writer,
                gives_id=True,
                validates=not validated,
                takes_baseline=True,
                before_done=before_done,
                on_hook_error=on_hook_error,
            )

            async def write(call: WriteCall) -> None:
                settings = self.beanie_model.settings
                change = RevisionChange.of([self])
                await embed_for_write([self], call.skipped, clear_empty=False)
                plan = None
                if link_rule is WriteRules.WRITE:
                    plan = await build_plan(
                        self,
                        CascadeKind.INSERT,
                        call.skip_links,
                        session=bulk_writer.session,
                        database=bulk_writer._database
                        if bound is None
                        else bound,
                        on_hook_error=call.on_hook_error,
                    )
                    await apply_groups(
                        plan.before_groups,
                        skip_links=call.skip_links,
                        bulk_writer=bulk_writer,
                        database=bound,
                        on_hook_error=call.on_hook_error,
                    )
                assign_client_id(self)
                # the row carries the new revision id; the document gets it when the
                # database has applied the write
                change.apply()
                try:
                    row = Encoder.dump(self, keep_nulls=settings.keep_nulls)
                finally:
                    change.restore()
                call.after.revision = change.revision
                ref = self._loaded_from
                bulk_writer._add_operation(
                    type(self),
                    RowGateway.insert_if_absent_operation(type(self), row)
                    if if_absent
                    else InsertOne(row),
                    database=None if ref is None else ref.database,
                    after=call.after,
                )
                # a new document takes the database of the writer
                if ref is None and bulk_writer._database is not None:
                    self.remember_loaded_from(
                        DatabaseRef(bulk_writer._database)
                    )
                if plan is not None:
                    await apply_groups(
                        plan.after_groups,
                        skip_links=call.skip_links,
                        bulk_writer=bulk_writer,
                        database=bound,
                        on_hook_error=call.on_hook_error,
                    )

            await run_write(self, call, write)
            return self

    async def embed(self) -> None:
        """
        Embed this document's text into its vector field(s) now, whether or
        not the vector is missing or stale: for each `VectorIndex` with a
        `source` and an `embedder`, the source text is sent to the embedder
        and the result is set on the document. It does not save; follow it
        with `save()` or `save_changes()`.

        Use it after the text was changed in a way Beanie cannot see, such
        as a query-level `update()` or a write from another program. Works
        whatever `auto_embed` says.

        :raises SearchDefinitionError: if no `VectorIndex` has a source and
            an embedder (also a `ValueError`).
        """
        await embed_document(self)

    @classmethod
    async def reembed(
        cls: type[DocType],
        *conditions: Mapping[Any, Any] | bool,
        batch_size: int = 100,
        session: AsyncClientSession | None = None,
    ) -> int:
        """
        Re-embed the documents matching `conditions` (all of them if there
        are none): their text is embedded again, in batches of
        `batch_size` per provider call, and only the vector fields are
        written back, so concurrent changes to other fields survive.

        Use it to bring vectors up to date after changes Beanie cannot
        see, such as query-level updates or writes from another program.
        Works whatever `auto_embed` says.

        ```python
        await Product.reembed(Product.category == "shoes")
        ```

        :param conditions: the same filters `find()` takes.
        :param batch_size: documents embedded per provider call.
        :param session: pymongo session.
        :return: the number of documents whose vector was written;
            documents without text are skipped.
        :raises SearchDefinitionError: if no `VectorIndex` has a source and
            an embedder (also a `ValueError`).
        """
        return await reembed_documents(cls, conditions, batch_size, session)

    @classmethod
    async def reembed_stale(
        cls: type[DocType],
        *conditions: Mapping[Any, Any] | bool,
        batch_size: int = 100,
        session: AsyncClientSession | None = None,
    ) -> int:
        """
        Like `reembed()`, but only for the documents whose stored
        fingerprint differs from the hash of their current text (a
        document with no stored hash keeps its vector and just gets the
        hash). Needs a `VectorIndex` with `fingerprint=...`.

        :param conditions: the same filters `find()` takes.
        :param batch_size: documents embedded per provider call.
        :param session: pymongo session.
        :return: the number of documents whose vector or hash was written.
        :raises SearchDefinitionError: if no `VectorIndex` has a fingerprint
            (also a `ValueError`).
        """
        return await reembed_stale_documents(
            cls, conditions, batch_size, session
        )

    @classmethod
    async def insert_many(
        cls: type[DocType],
        documents: Iterable[DocType],
        *,
        session: AsyncClientSession | None = None,
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        bulk_writer: BulkWriter | None = None,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> WriterResult | None:
        check_link_rule(link_rule, WriteRules)
        docs = list(documents)
        if not docs:
            raise QueryError(
                "insert_many needs at least one document",
                hint="Pass a list with at least one document, or skip the call when the list is empty.",
            )
        for position, item in enumerate(docs):
            if not _is_written_by(cls, item):
                raise QueryError(
                    f"element {position} of the documents is "
                    f"{type(item).__name__}, expected {cls.__name__}",
                    hint=_class_mismatch_hint(
                        cls,
                        item,
                        "insert_many",
                        f"the list; the element at position {position} is the first that is not",
                    ),
                )
        check_on_hook_error(on_hook_error)
        owner_skipped, skip_links = resolve_skip(skip_actions, skip_actions_on)
        for item in docs:
            check_skip_names(type(item), skip_actions)

        if bulk_writer is not None:
            refuse_session_with_writer(session, bulk_writer)
            if pymongo_kwargs:
                raise NotSupportedError(
                    "pymongo_kwargs cannot be passed to insert_many() with bulk_writer",
                    hint="Pass bulk write options such as ordered or "
                    "bypass_document_validation to BulkWriter(...) instead.",
                )
            await prepare_many(
                docs,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                on_hook_error=on_hook_error,
            )
            for item in docs:
                await item._queue_insert(
                    bulk_writer=bulk_writer,
                    link_rule=link_rule,
                    skip_actions=skip_actions,
                    skip_actions_on=skip_actions_on,
                    validated=True,
                    on_hook_error=on_hook_error,
                )
            return None

        await prepare_many(
            docs,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            on_hook_error=on_hook_error,
        )
        database = database_to_remember(cls)
        change = RevisionChange.of(docs)
        change.apply()
        not_written: set[int] = set(range(len(docs)))
        try:
            owner_exclude: list[ActionDirections | str] = [
                *owner_skipped,
                EMBED_ACTION,
            ]
            plan = await build_many_plan(
                docs,
                cascade=link_rule is WriteRules.WRITE,
                owner_exclude=owner_exclude,
                skip_links=skip_links,
                session=session,
                database=database,
                on_hook_error=on_hook_error,
            )
            await embed_for_write(docs, owner_skipped, clear_empty=False)
            if plan.before_groups:
                await apply_groups(
                    plan.before_groups,
                    session,
                    skip_links=skip_links,
                    database=database,
                    on_hook_error=on_hook_error,
                )
            keep_nulls = cls.beanie_model.settings.keep_nulls
            rows = [Encoder.dump(doc, keep_nulls=keep_nulls) for doc in docs]
            try:
                raw_result = await RowGateway(cls, database).insert_many(
                    rows, session=session, options=pymongo_kwargs
                )
                not_written = set()
            except DRIVER_CALL_ERRORS as error:
                ordered = bool(pymongo_kwargs.get("ordered", True))
                not_written = _rows_not_written(error, len(docs), ordered)
                written_docs = [
                    doc
                    for index, doc in enumerate(docs)
                    if index not in not_written
                ]
                if written_docs:
                    adopt(written_docs, database)
                    for doc in written_docs:
                        doc.beanie_state._record()
                        settle(doc)
                reraise(error)
        finally:
            if not_written:
                change.restore(not_written)

        adopt(docs, database)
        for doc in docs:
            doc.beanie_state._record()
            settle(doc)
        if plan.after_groups:
            await apply_groups(
                plan.after_groups,
                session,
                skip_links=skip_links,
                database=database,
                on_hook_error=on_hook_error,
            )
        for doc in docs:
            await run_after(
                doc,
                StepAction.INSERT,
                owner_skipped,
                on_hook_error=on_hook_error,
            )
        return WriterResult.from_insert_many(raw_result)

    async def replace(
        self: Self,
        *,
        ignore_revision: bool = False,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        with_deleted: bool = False,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> Self:
        require_bool("ignore_revision", ignore_revision)
        refuse_on_conflict(pymongo_kwargs, "replace()")
        refuse_unknown_arguments(
            ReplaceOne.__init__
            if bulk_writer is not None
            else AsyncCollection.replace_one,
            pymongo_kwargs,
            where=(
                "replace() with a bulk_writer"
                if bulk_writer is not None
                else "replace()"
            ),
            own=("filter", "replacement", "upsert", "session", "namespace"),
        )
        check_link_rule(link_rule, WriteRules)
        return await self._replace_run(
            ignore_revision=ignore_revision,
            session=session,
            bulk_writer=bulk_writer,
            link_rule=link_rule,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            with_deleted=with_deleted,
            pymongo_kwargs=pymongo_kwargs,
            on_hook_error=on_hook_error,
        )

    async def _replace_run(
        self: Self,
        *,
        ignore_revision: bool,
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        link_rule: WriteRules,
        skip_actions: list[ActionDirections | str] | None,
        skip_actions_on: SkipActionsOn | None,
        with_deleted: bool,
        pymongo_kwargs: dict[str, Any],
        before_done: bool = False,
        after_sink: AfterSink | None = None,
        database: AsyncDatabase | None = None,
        validated: bool = False,
        on_hook_error: HookErrorHandler | None = None,
    ) -> Self:
        """The write of `replace`; see `_insert_run` for `before_done`."""
        with bound_to(self, database) as bound:
            call = WriteCall.of(
                self,
                EventTypes.REPLACE,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                session=session,
                writer=bulk_writer,
                validates=not validated,
                takes_baseline=True,
                before_done=before_done,
                after_sink=after_sink,
                on_hook_error=on_hook_error,
            )

            async def write(call: WriteCall) -> None:
                await replace_row(
                    self,
                    ignore_revision=ignore_revision,
                    session=session,
                    bulk_writer=bulk_writer,
                    link_rule=link_rule,
                    skip_links=call.skip_links,
                    with_deleted=with_deleted,
                    after=call.after,
                    database=bound,
                    on_hook_error=call.on_hook_error,
                    **pymongo_kwargs,
                )

            await run_write(self, call, write)
            return self

    async def save(
        self: Self,
        *,
        session: AsyncClientSession | None = None,
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        ignore_revision: bool = False,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        bulk_writer: BulkWriter | None = None,
        with_deleted: bool = False,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> Self:
        """Replace the whole document in the database, inserting it if absent.

        Runs only the Save hooks on this document (never the Update hooks,
        and no Insert hooks on the document itself). When `link_rule` is
        `WriteRules.WRITE`, cascading writes run Insert hooks for new linked
        documents and Save hooks for existing ones. Because the entire document
        is replaced (`replace_one(..., upsert=True)`), keys not declared on the
        model are dropped; use `save_changes()` or `update()` for partial
        updates.
        """
        require_bool("ignore_revision", ignore_revision)
        refuse_on_conflict(pymongo_kwargs, "save()")
        refuse_unknown_arguments(
            ReplaceOne.__init__
            if bulk_writer is not None
            else AsyncCollection.replace_one,
            pymongo_kwargs,
            where=(
                "save() with a bulk_writer"
                if bulk_writer is not None
                else "save()"
            ),
            own=("filter", "replacement", "upsert", "session", "namespace"),
        )
        check_link_rule(link_rule, WriteRules)
        return await self._save_run(
            session=session,
            link_rule=link_rule,
            ignore_revision=ignore_revision,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            bulk_writer=bulk_writer,
            with_deleted=with_deleted,
            pymongo_kwargs=pymongo_kwargs,
            on_hook_error=on_hook_error,
        )

    async def _save_run(
        self: Self,
        *,
        session: AsyncClientSession | None,
        link_rule: WriteRules,
        ignore_revision: bool,
        skip_actions: list[ActionDirections | str] | None,
        skip_actions_on: SkipActionsOn | None,
        bulk_writer: BulkWriter | None,
        with_deleted: bool,
        pymongo_kwargs: dict[str, Any],
        before_done: bool = False,
        after_sink: AfterSink | None = None,
        database: AsyncDatabase | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> Self:
        """The write of `save`; see `_insert_run` for `before_done`."""
        settings = binding.settings_of(type(self))
        if settings is not None and settings.timeseries is not None:
            raise NotSupportedError(
                f"save() is not supported on time-series document "
                f"{type(self).__name__}",
                hint="Use insert().",
            )
        with bound_to(self, database) as bound:
            call = WriteCall.of(
                self,
                EventTypes.SAVE,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                session=session,
                writer=bulk_writer,
                validates=True,
                takes_baseline=True,
                before_done=before_done,
                after_sink=after_sink,
                on_hook_error=on_hook_error,
            )

            async def write(call: WriteCall) -> None:
                await save_row(
                    self,
                    session=session,
                    bulk_writer=bulk_writer,
                    link_rule=link_rule,
                    ignore_revision=ignore_revision,
                    skip_links=call.skip_links,
                    with_deleted=with_deleted,
                    after=call.after,
                    database=bound,
                    on_hook_error=call.on_hook_error,
                    **pymongo_kwargs,
                )

            await run_write(self, call, write)
            return self

    async def save_changes(
        self: Self,
        *,
        ignore_revision: bool = False,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        with_deleted: bool = False,
        on_hook_error: HookErrorHandler | None = None,
    ) -> Self | None:
        require_bool("ignore_revision", ignore_revision)
        if self._loaded_from is None:
            self.beanie_state._ensure_saved()
        with bound_to(self) as bound:
            self.beanie_state._ensure_saved()
            if not self.beanie_state.is_changed:
                check_on_hook_error(on_hook_error)
                resolve_skip(skip_actions, skip_actions_on)
                check_skip_names(type(self), skip_actions)
                return None
            call = WriteCall.of(
                self,
                EventTypes.SAVE_CHANGES,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                session=session,
                writer=bulk_writer,
                validates=True,
                on_hook_error=on_hook_error,
            )

            async def write(call: WriteCall) -> Any:
                return await save_changes_row(
                    self,
                    ignore_revision=ignore_revision,
                    session=session,
                    bulk_writer=bulk_writer,
                    with_deleted=with_deleted,
                    after=call.after,
                    database=bound,
                )

            written = await run_write(self, call, write)
            return self if written is not None else None

    @classmethod
    async def replace_many(
        cls: type[DocType],
        documents: Iterable[DocType],
        *,
        session: AsyncClientSession | None = None,
        link_rule: WriteRules = WriteRules.DO_NOTHING,
        ignore_revision: bool = False,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        bulk_writer: BulkWriter | None = None,
        with_deleted: bool = False,
        on_hook_error: HookErrorHandler | None = None,
    ) -> None:
        """
        Replace the stored rows of many documents, all or none: every
        document is checked before anything is written. It takes the
        parameters `save` takes, and like `insert_many` it needs at least
        one document.

        :param documents: instances of this class (any iterable), with ids
            of stored rows, each once.
        :param session: pymongo session.
        :param link_rule: `WriteRules.DO_NOTHING` (default) or `WRITE`.
        :param ignore_revision: do not check the revision.
        :param skip_actions: hooks of the owners to skip.
        :param skip_actions_on: `OWNER` or `OWNER_AND_LINKS` (not together
            with `skip_actions`).
        :param bulk_writer: queue the replaces on this writer, the caller
            commits it; without one a writer is made and committed here.
        :param with_deleted: bool - the rows may be marked as deleted (soft
            delete). Without it a marked row is not found and raises
            `ReplaceError` like a row that is not there.
        :param on_hook_error: Optional[Callable[[Exception], BaseException]] -
            callback invoked when a user-registered hook raises an `Exception`.
        :raises QueryError: no documents, an element of another class, or a
            wrong skip choice.
        """
        require_bool("ignore_revision", ignore_revision)
        check_link_rule(link_rule, WriteRules)
        documents = list(documents)
        if not documents:
            raise QueryError(
                "replace_many needs at least one document",
                hint="Pass a list with at least one document, or skip the call when the list is empty.",
            )
        check_on_hook_error(on_hook_error)
        owner_skipped, _ = resolve_skip(skip_actions, skip_actions_on)
        for item in documents:
            check_skip_names(type(item), skip_actions)
        refuse_session_with_writer(session, bulk_writer)
        for position, item in enumerate(documents):
            if not _is_written_by(cls, item):
                raise QueryError(
                    f"{cls.__name__}.replace_many: the element at position "
                    f"{position} is {type(item).__name__}, an instance of "
                    f"{cls.__name__} was expected",
                    hint=_class_mismatch_hint(
                        cls,
                        item,
                        "replace_many",
                        f"the list; the element at position {position} is the first that is not",
                    ),
                )
        listed: set[Any] = set()
        for item in documents:
            if item.id is None:
                raise ReplaceError(
                    f"A {cls.__name__} without an id cannot be replaced",
                    hint="Insert the document first, or load it from the database, so that it has an id.",
                )
            if item.id in listed:
                raise with_place(
                    ReplaceError(
                        f"The {cls.__name__} {item.id} is in the list twice",
                        hint="Put each document in the list once.",
                    ),
                    document_id=item.id,  # a check of the list: no model
                )
            listed.add(item.id)

        stored = {
            row.id: row
            for row in await cls.find(
                {"_id": {"$in": list(listed)}},
                with_children=True,
                with_deleted=with_deleted,
                session=session,
            ).to_list()
        }
        use_revision = cls.beanie_model.settings.use_revision
        for item in documents:
            row = stored.get(item.id)
            if row is None:
                deleted_note = (
                    f" ({MARKED_ROW_RULE})"
                    if binding.has_soft_delete(cls) and not with_deleted
                    else ""
                )
                raise with_place(
                    ReplaceError(
                        f"The {cls.__name__} {item.id} is not in the database"
                        + deleted_note,
                        hint="Check that the id is stored in this collection (pass with_deleted=True for a soft-deleted row), or use insert_many for new documents.",
                    ),
                    model=cls,
                    document_id=item.id,
                )
            if (
                use_revision
                and not ignore_revision
                and row.beanie_revision_id != item.beanie_revision_id
            ):
                raise with_place(
                    RevisionConflictError(
                        f"the {cls.__name__} {item.id} was changed by someone "
                        "else: its revision_id in the database is not the one of "
                        "this copy",
                        hint="Load the document again (get()), apply your "
                        "change to the fresh copy and save it, or pass "
                        "ignore_revision=True to write over the other change.",
                    ),
                    model=cls,
                    document_id=item.id,
                )

        await validate_many(
            documents,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            on_hook_error=on_hook_error,
        )
        await embed_for_write(documents, owner_skipped)

        async def queue(writer: BulkWriter) -> None:
            for item in documents:
                await item._replace_run(
                    ignore_revision=ignore_revision,
                    session=None,
                    bulk_writer=writer,
                    link_rule=link_rule,
                    skip_actions=skip_actions,
                    skip_actions_on=skip_actions_on,
                    with_deleted=with_deleted,
                    pymongo_kwargs={},
                    validated=True,
                    on_hook_error=on_hook_error,
                )

        if bulk_writer is not None:
            await queue(bulk_writer)
            return
        async with BulkWriter(session=session) as writer:
            await queue(writer)

    def _refuse_unsaved_changes(self) -> None:
        """`update()` refreshes the object from the row, and a queued update
        takes the saved state from the object when the writer applies it:
        either way an edit that was not saved would be lost without a word."""
        if not self.beanie_model.use_state_management:
            return
        state = self.beanie_state
        if state.saved_state is not None and state.has_pending_write:
            raise UsageError(
                "the document has unsaved changes, update() would lose them",
                hint="Call save_changes() first, then update().",
            )

    async def update(
        self: Self,
        *args: dict[Any, Any] | Mapping[Any, Any],
        ignore_revision: bool = False,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        with_deleted: bool = False,
        upsert: bool = False,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> Self:
        require_bool("ignore_revision", ignore_revision)
        stored_names = {
            info.alias or name
            for name, info in type(self).model_fields.items()
        }
        refuse_id_mutation(args, stored_names=stored_names)
        refuse_on_conflict(pymongo_kwargs, "update(), set() or inc()")
        with bound_to(self) as bound:
            check_on_hook_error(on_hook_error)
            skipped, _ = resolve_skip(skip_actions, skip_actions_on)
            check_skip_names(type(self), skip_actions)
            if "skip_sync" in pymongo_kwargs:
                raise UsageError(
                    SKIP_SYNC_REMOVED,
                    hint="Remove the skip_sync argument from update().",
                )
            self._refuse_unsaved_changes()
            if upsert:
                await insert_before_update(
                    self,
                    session=session,
                    bulk_writer=bulk_writer,
                    skip_actions=skipped,
                    database=bound,
                    on_hook_error=on_hook_error,
                )
            await update_row(
                self,
                *args,
                ignore_revision=ignore_revision,
                session=session,
                bulk_writer=bulk_writer,
                update_hooks=skipped,
                with_deleted=with_deleted,
                database=bound,
                on_hook_error=on_hook_error,
                **pymongo_kwargs,
            )
            return self

    def _acknowledged(self, database: AsyncDatabase | None = None) -> bool:
        """Whether the collection of this document answers a write (a write
        concern other than w=0): only then a missed write can be told from a
        hit."""
        return self.get_pymongo_collection(database).write_concern.acknowledged

    def _refuse_unacknowledged(self) -> None:
        """Refuse a conditional write on a collection with w=0 (the server
        says nothing, so a True or False would be a guess). A flow that
        hashes or reads first calls it first, so nothing is spent before the
        refusal.

        :raises UsageError: the collection has an unacknowledged write concern
        """
        with bound_to(self) as bound:
            if not self._acknowledged(bound):
                raise UsageError(
                    "a conditional write needs an acknowledged write concern",
                    hint="Use a write concern of w=1 or higher for the "
                    "collection of this document.",
                )

    async def _update_if(
        self: Self,
        only_if: Mapping[str, Any],
        *args: dict[Any, Any] | Mapping[Any, Any],
    ) -> bool:
        """
        Private: `update()` with one more condition in
        the filter of the write, for a flow that must write only if the row
        still looks as it was read (a link or token that may be used once).

        The condition is the only guard: the revision of the row is not
        checked (a write to another field of the row does not stop this
        one), but a new revision is written.

        True: the row matched, was written and this object was refreshed,
        with the same steps as `update()` (Update actions, new revision,
        saved state). False: the row is there but the condition no longer
        holds; nothing was written and this object and its saved state are as
        they were. The Before actions of Update have run in both cases (they
        run before the write), the After actions only for True. A missing or
        soft deleted row raises the errors of `update()`. A collection with
        an unacknowledged write concern (w=0) raises `UsageError`.
        """
        with bound_to(self) as bound:
            self._refuse_unacknowledged()
            try:
                await update_row(
                    self,
                    *args,
                    ignore_revision=True,
                    update_hooks=[],
                    database=bound,
                    only_if=only_if,
                )
            except _ConditionNotMetError:
                return False
            return True

    @classmethod
    def update_all(
        cls,
        *args: dict | Mapping,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        with_children: bool = False,
        with_deleted: bool = False,
        **pymongo_kwargs: Any,
    ) -> UpdateMany:
        return cls.find_all(
            with_children=with_children, with_deleted=with_deleted
        ).update_many(
            *args,
            session=session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )

    async def set(
        self: Self,
        expression: dict[FieldRef | str | Any, Any],
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        with_deleted: bool = False,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> Self:
        return await self.update(
            SetOperator(expression),
            session=session,
            bulk_writer=bulk_writer,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            with_deleted=with_deleted,
            on_hook_error=on_hook_error,
            **pymongo_kwargs,
        )

    async def current_date(
        self: Self,
        expression: dict[datetime | FieldRef | str, Any],
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        with_deleted: bool = False,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> Self:
        return await self.update(
            CurrentDate(expression),
            session=session,
            bulk_writer=bulk_writer,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            with_deleted=with_deleted,
            on_hook_error=on_hook_error,
            **pymongo_kwargs,
        )

    async def inc(
        self: Self,
        expression: dict[FieldRef | float | int | str, Any],
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        with_deleted: bool = False,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> Self:
        return await self.update(
            Inc(expression),
            session=session,
            bulk_writer=bulk_writer,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            with_deleted=with_deleted,
            on_hook_error=on_hook_error,
            **pymongo_kwargs,
        )

    @refuse_unsaved
    async def delete(
        self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        link_rule: DeleteRules = DeleteRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        hard: bool = False,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> WriterResult | None:
        require_bool(
            "hard",
            hard,
            hint="Pass hard=True to remove rows permanently, or hard=False to soft-delete.",
        )
        check_link_rule(link_rule, DeleteRules)
        return await self._delete_run(
            session=session,
            bulk_writer=bulk_writer,
            link_rule=link_rule,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            hard=hard,
            before_done=False,
            pymongo_kwargs=pymongo_kwargs,
            on_hook_error=on_hook_error,
        )

    async def _delete_run(
        self,
        *,
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        link_rule: DeleteRules,
        skip_actions: list[ActionDirections | str] | None,
        skip_actions_on: SkipActionsOn | None,
        hard: bool,
        before_done: bool,
        after_sink: AfterSink | None = None,
        pymongo_kwargs: dict[str, Any],
        database: AsyncDatabase | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> WriterResult | None:
        """The body of `delete()`, also called by the cascade of another
        document for a linked one: `before_done` says
        that the plan ran the before hooks already."""
        with bound_to(self, database) as bound:
            if binding.has_soft_delete(type(self)) and not hard:
                return await self._soft_delete(
                    session=session,
                    bulk_writer=bulk_writer,
                    link_rule=link_rule,
                    skip_actions=skip_actions,
                    skip_actions_on=skip_actions_on,
                    before_done=before_done,
                    after_sink=after_sink,
                    database=bound,
                    on_hook_error=on_hook_error,
                    **pymongo_kwargs,
                )
            return await self._remove(
                session=session,
                bulk_writer=bulk_writer,
                link_rule=link_rule,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                hard=hard,
                before_done=before_done,
                after_sink=after_sink,
                database=bound,
                on_hook_error=on_hook_error,
                **pymongo_kwargs,
            )

    async def _remove(
        self,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        link_rule: DeleteRules = DeleteRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        hard: bool = False,
        before_done: bool = False,
        after_sink: AfterSink | None = None,
        database: AsyncDatabase | None = None,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> WriterResult | None:
        """The real removal of the row, with the delete hooks."""
        call = WriteCall.of(
            self,
            EventTypes.DELETE,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            session=session,
            writer=bulk_writer,
            before_done=before_done,
            after_sink=after_sink,
            on_hook_error=on_hook_error,
        )

        async def write(call: WriteCall) -> WriterResult | None:
            return await delete_row(
                self,
                session=session,
                bulk_writer=bulk_writer,
                link_rule=link_rule,
                skip_links=call.skip_links,
                hard=hard,
                after=call.after,
                database=database,
                on_hook_error=call.on_hook_error,
                **pymongo_kwargs,
            )

        return await run_write(self, call, write)

    async def _soft_delete(
        self,
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        link_rule: DeleteRules,
        skip_actions: list[ActionDirections | str] | None,
        skip_actions_on: SkipActionsOn | None,
        before_done: bool = False,
        after_sink: AfterSink | None = None,
        database: AsyncDatabase | None = None,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> WriterResult | None:
        """The delete of a class with soft delete: the row stays, the linked
        documents are handled by the plan of the cascade. The result counts
        the rows marked (`deleted_count`, 0 when the row was marked already);
        a queued write gives `None`."""
        call = WriteCall.of(
            self,
            EventTypes.DELETE,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            session=session,
            writer=bulk_writer,
            keeps_files=True,
            before_done=before_done,
            after_sink=after_sink,
            on_hook_error=on_hook_error,
        )
        refuse_session_with_writer(session, bulk_writer)
        cascade = link_rule == DeleteRules.DELETE_LINKS
        if self.is_deleted():
            # a marked owner runs no hook of its own; its links are still
            # handled (the ones added after the mark)
            if cascade:
                await run_links(
                    self,
                    CascadeKind.DELETE,
                    session,
                    bulk_writer,
                    call.skip_links,
                    database,
                    on_hook_error=call.on_hook_error,
                )
            return WriterResult.from_delete(
                DeleteResult({"n": 0, "ok": 1.0}, acknowledged=True)
            )
        return await self._mark_deleted(
            call,
            session=session,
            bulk_writer=bulk_writer,
            cascade=cascade,
            database=database,
            **pymongo_kwargs,
        )

    async def _mark_deleted(
        self,
        call: WriteCall,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        cascade: bool = False,
        database: AsyncDatabase | None = None,
        **pymongo_kwargs: Any,
    ) -> WriterResult | None:
        expression = soft_delete_mark(deleted_key_of(type(self)))

        async def write(call: WriteCall) -> WriterResult | None:
            # the owner wraps its links: the owner's before hooks ran, the
            # links run their own method with their own hooks, then the mark
            if cascade:
                await run_links(
                    self,
                    CascadeKind.DELETE,
                    session,
                    bulk_writer,
                    call.skip_links,
                    database,
                    on_hook_error=call.on_hook_error,
                )
            if bulk_writer is not None:
                await self._write_mark(
                    expression,
                    with_deleted=False,
                    session=session,
                    bulk_writer=bulk_writer,
                    after=call.after,
                    database=database,
                    **pymongo_kwargs,
                )
                return None
            acknowledged = self._acknowledged(database)
            try:
                await self._write_mark(
                    expression,
                    with_deleted=False,
                    session=session,
                    bulk_writer=bulk_writer,
                    after=call.after,
                    database=database,
                    **pymongo_kwargs,
                )
            except DocumentNotFoundError:
                return WriterResult.from_delete(
                    DeleteResult({"n": 0, "ok": 1.0}, acknowledged=True)
                )
            if not acknowledged:
                # no row came back to set the mark on this object
                self._set_deleted_at(
                    expression["$set"][deleted_key_of(type(self))]
                )
            # the mark updates one row, found by its id
            return WriterResult.from_delete(
                DeleteResult(
                    {"n": 1, "ok": 1.0} if acknowledged else {"ok": 1.0},
                    acknowledged=acknowledged,
                )
            )

        return await run_write(self, call, write)

    async def _write_mark(
        self,
        expression: dict[str, Any],
        *,
        with_deleted: bool,
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        after: AfterWrite,
        database: AsyncDatabase | None = None,
        **pymongo_kwargs: Any,
    ) -> None:
        """Write the mark (or its removal) and nothing else of the document.
        The mark on the object follows the write: the row
        refreshes the object, a queued write sets it when the database has
        applied it."""
        after.mark = (expression["$set"][deleted_key_of(type(self))],)
        await update_row(
            self,
            expression,
            ignore_revision=True,
            session=session,
            bulk_writer=bulk_writer,
            with_deleted=with_deleted,
            after=after,
            database=database,
            **pymongo_kwargs,
        )

    def _set_deleted_at(self, value: datetime | None) -> None:
        """The hidden field `beanie_deleted_at` is added when the class is
        initialized (a class with soft delete)."""
        self.beanie_deleted_at = value

    def is_deleted(self) -> bool:
        """`True` once this document has been soft-deleted (the deleted mark
        is set), `False` for a live document and for a class without soft
        delete."""
        return (
            binding.has_soft_delete(type(self))
            and getattr(self, DELETED_FIELD, None) is not None
        )

    @refuse_unsaved
    async def restore(
        self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        link_rule: RestoreRules = RestoreRules.DO_NOTHING,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        on_hook_error: HookErrorHandler | None = None,
        **pymongo_kwargs: Any,
    ) -> None:
        """
        Brings a soft-deleted document back: clears the deleted mark and saves,
        so the find methods see it again. It runs the `Restore` hooks (before,
        the write, after) and no other: no Save, SaveChanges or Update, as the
        soft `delete()` runs only `Delete`. A document that is not deleted
        stays as it is and runs no hook. The class needs `Settings.use_soft_delete = True`, otherwise
        `SoftDeleteNotEnabledError` is raised.

        With `link_rule=RestoreRules.RESTORE_LINKS` the linked documents that
        are loaded (`fetch_links=True`, and `with_deleted=True` to load the
        marked ones) are brought back too: a document of a class with soft
        delete that is marked is restored, anything else is left as it is.
        Links that are not loaded are not touched. With a bulk writer the
        whole cascade is queued in the order of the plan and applied at
        `commit()`.

        :param session: pymongo session, forwarded to the underlying save.
        :param bulk_writer: forwarded to the underlying save.
        :param link_rule: `RestoreRules.DO_NOTHING` (default) or
            `RESTORE_LINKS`.
        :param skip_actions: hooks of this document to skip, by direction or
            by hook function name.
        :param skip_actions_on: `OWNER` skips all hooks of this document,
            `OWNER_AND_LINKS` those of the linked documents too (not together
            with `skip_actions`).
        :param on_hook_error: Optional[Callable[[Exception], BaseException]] -
            callback invoked when a user-registered hook raises an `Exception`.
        :param pymongo_kwargs: forwarded to the underlying save.
        """
        check_link_rule(link_rule, RestoreRules)
        refuse_restore_without_soft_delete(type(self))
        await self._restore_run(
            session=session,
            bulk_writer=bulk_writer,
            link_rule=link_rule,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            before_done=False,
            pymongo_kwargs=pymongo_kwargs,
            on_hook_error=on_hook_error,
        )

    async def _restore_run(
        self,
        *,
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        link_rule: RestoreRules,
        skip_actions: list[ActionDirections | str] | None,
        skip_actions_on: SkipActionsOn | None,
        before_done: bool,
        after_sink: AfterSink | None = None,
        pymongo_kwargs: dict[str, Any],
        database: AsyncDatabase | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> None:
        """The body of `restore()`, also called by the cascade of another
        document for a linked one."""
        with bound_to(self, database) as bound:
            call = WriteCall.of(
                self,
                EventTypes.RESTORE,
                skip_actions=skip_actions,
                skip_actions_on=skip_actions_on,
                session=session,
                writer=bulk_writer,
                keeps_files=True,
                before_done=before_done,
                after_sink=after_sink,
                on_hook_error=on_hook_error,
            )
            refuse_session_with_writer(session, bulk_writer)
            cascade = link_rule is RestoreRules.RESTORE_LINKS
            if not self.is_deleted():
                # an owner that is not marked runs no hook of its own; its
                # links are still handled
                if cascade:
                    await run_links(
                        self,
                        CascadeKind.RESTORE,
                        session,
                        bulk_writer,
                        call.skip_links,
                        bound,
                        on_hook_error=call.on_hook_error,
                    )
                return
            await self._mark_restored(
                call,
                session=session,
                bulk_writer=bulk_writer,
                cascade=cascade,
                database=bound,
                **pymongo_kwargs,
            )

    async def _mark_restored(
        self,
        call: WriteCall,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        cascade: bool = False,
        database: AsyncDatabase | None = None,
        **pymongo_kwargs: Any,
    ) -> None:
        async def write(call: WriteCall) -> None:
            if cascade:
                await run_links(
                    self,
                    CascadeKind.RESTORE,
                    session,
                    bulk_writer,
                    call.skip_links,
                    database,
                    on_hook_error=call.on_hook_error,
                )
            await self._write_mark(
                restore_update(deleted_key_of(type(self))),
                with_deleted=True,
                session=session,
                bulk_writer=bulk_writer,
                after=call.after,
                database=database,
                **pymongo_kwargs,
            )

        await run_write(self, call, write)

    @classmethod
    def delete_all(
        cls,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        with_children: bool = False,
        with_deleted: bool = False,
        hard: bool = False,
        **pymongo_kwargs: Any,
    ) -> DeleteMany:
        return cast(
            DeleteMany,
            cls.find_all(
                with_children=with_children, with_deleted=with_deleted
            ).delete(
                session=session,
                bulk_writer=bulk_writer,
                hard=hard,
                **pymongo_kwargs,
            ),
        )

    # Other

    @classmethod
    def inspect_collection(
        cls,
        *,
        session: AsyncClientSession | None = None,
        limit: int | None = None,
    ) -> Coroutine[Any, Any, InspectionResult]:
        """
        Deprecated: use `beanie_model.inspect_collection()`. Check, if
        documents, stored in the MongoDB collection are compatible with the
        Document schema

        :param session: Optional[AsyncClientSession] - pymongo session
            The session instance used for transactional operations. Defaults to None.
        :param limit: Optional[int] - check only this many documents (the
            first ones the collection gives); `None` or 0 checks all.
        :return: InspectionResult
        :raises QueryError: for a negative limit.
        """
        warn_member("Model.inspect_collection()")
        return cls.beanie_model.inspect_collection(
            session=session, limit=limit
        )

    async def validate_self(
        self,
        *,
        skip_actions: list[ActionDirections | str] | None = None,
        skip_actions_on: SkipActionsOn | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> None:
        # TODO: it can be sync, but needs some actions controller improvements
        call = WriteCall.of(
            self,
            EventTypes.VALIDATE_ON_SAVE,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            binds_files=False,
            on_hook_error=on_hook_error,
        )

        def validate(_: WriteCall) -> None:
            if self.beanie_model.settings.validate_on_save:
                # The dump leaves out what a field or the state excludes (the
                # revision, a `Field(exclude=True)`); those come from the
                # object. So do the sets of models, wherever they sit:
                # pydantic cannot put the dumps, dicts, in a set. The members
                # of a set are therefore not validated (a set of plain
                # values is); every other value is dumped and validated.
                # The dump turns nested model instances into dicts, so pydantic
                # validates them again (`revalidate_instances` is 'never' for
                # an instance). `warnings=False`: the dump only feeds the
                # validator below, which names a bad value with pydantic's own
                # error.
                paths = {
                    name: found
                    for name in self.__class__.model_fields
                    if name in self.__dict__
                    and (found := set_member_paths(self.__dict__[name]))
                }
                fields = self.model_dump(
                    warnings=False, exclude=paths, by_alias=True
                )
                for name, info in self.__class__.model_fields.items():
                    if name not in self.__dict__:
                        continue
                    dump_key = info.serialization_alias or info.alias or name
                    if dump_key not in fields:
                        fields[name] = getattr(self, name)
                    elif name in paths:
                        fields[dump_key] = graft_set_members(
                            fields[dump_key], getattr(self, name), paths[name]
                        )
                new_model = self.__class__.model_validate(
                    fields, context=SELF_VALIDATION_CONTEXT
                )
                merge_models(
                    self,
                    new_model,
                    allow_frozen=True,
                    keep_excluded=True,
                    keep_hidden=True,
                )

        await run_write(self, call, validate)

    def to_ref(self) -> DBRef:
        """The `DBRef` of the document: its collection and its id.

        :return: DBRef
        :raises DocumentNotSavedError: the document has no id yet
        """
        if self.id is None:
            raise with_place(
                DocumentNotSavedError(
                    f"Can not create the reference of a {type(self).__name__} "
                    "without id: it is not saved yet.",
                    hint="Insert the document first, or load it from the database, so that it has an id.",
                ),
                model=type(self),
                document_id=self.id,
            )
        return DBRef(self.get_pymongo_collection().name, self.id)

    @classmethod
    def link_from_id(cls, id: Any) -> Link[Self]:
        collection_name = cls.beanie_model.collection_name
        if collection_name is None:
            raise not_initialized(cls)
        ref = DBRef(id=id, collection=collection_name)
        return Link(ref, document_class=cls)


class View(
    DetectionModelInterface,
    FindModelInterface,
    AggregateModelInterface,
    RelationsModelInterface,
    GettersModelInterface,
):
    """A read only model over a MongoDB view.

    The view is described in the inner class `Settings` (a source collection
    or document class and a pipeline) and is created by `init_beanie`. A
    `View` can be found, aggregated and read like a document, and has no write
    methods.
    """

    model_config = ConfigDict(ignored_types=(NameGroup,))

    beanie_config: ClassVar[ViewConfig | None] = None

    @classmethod
    async def custom_init(cls) -> None:
        """A hook that `init_beanie` awaits once for this class, after the
        class is set up. Override it as an async classmethod; the default
        does nothing. Anything else named `custom_init` is refused at init."""

    beanie_model: ClassVar[NameGroup[ViewModelGroup]] = NameGroup(
        ViewModelGroup
    )
    beanie_links: ClassVar[NameGroup[LinksGroup]] = NameGroup(LinksGroup)


ViewConfig.model_rebuild(_types_namespace={"Document": Document, "View": View})

__all__ = [
    "Document",
    "DocumentConfig",
    "DocumentState",
    "Lifecycle",
    "MergeStrategy",
    "Origin",
    "View",
    "ViewChange",
    "ViewConfig",
]


# the code is in the private home of this module; the names say they live here
publish(__name__, __all__)
