import inspect
import logging
from collections.abc import Awaitable, Callable
from copy import deepcopy
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

from pydantic import AliasChoices, AliasPath, BaseModel
from pydantic.fields import FieldInfo

from beanie._deprecation import deprecation_text, warn_deprecated
from beanie._odm import binding
from beanie._odm.actions import After, Before, Replace, run_hooks
from beanie._odm.fields.stored_context import STORED_CONTEXT
from beanie._odm.revision import new_revision
from beanie._odm.row_gateway import RowGateway
from beanie._odm.stored_keys import DELETED_FIELD
from beanie._odm.utils.encoder import Encoder
from beanie._odm.write_call import prepare_many
from beanie.documents import Document
from beanie.exceptions import MigrationDefinitionError
from beanie.exceptions._migrations import MigrationAnnotationError
from beanie.migrations._controllers._base import (
    BaseMigrationController,
    function_name,
    validated_document_models,
)

MigrationFunction = Callable[..., Awaitable[Any]]

logger = logging.getLogger("beanie.migrations")


class DummyOutput:
    """What a migration function fills in. A name that is assigned keeps the
    value. A name that is only read gives back an empty nested object, so
    `output.address.city = "x"` needs no earlier assignment of `address`.
    That nested write is deprecated: each use gives a DeprecationWarning and
    a WARNING record in the log with the written path and the explicit form
    `output.address = Address(...)`."""

    __slots__ = ("_assigned", "_nested", "_path")

    def __init__(self, path: str = "") -> None:
        object.__setattr__(self, "_assigned", {})
        object.__setattr__(self, "_nested", {})
        object.__setattr__(self, "_path", path)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name in DummyOutput.__slots__:
            raise AttributeError(name)
        if name in self._assigned:
            return self._assigned[name]
        return self._nested.setdefault(
            name, DummyOutput(f"{self._path}{name}.")
        )

    def __setattr__(self, name: str, value: Any) -> None:
        if self._path:
            self._warn_nested_write(name)
        self._nested.pop(name, None)
        self._assigned[name] = value

    def _warn_nested_write(self, name: str) -> None:
        written = f"output_document.{self._path}{name}"
        top = self._path.split(".")[0]
        old = f"writing into the nested name {written}"
        new = (
            f"assigning the whole value, output_document.{top} = "
            "<the new nested value> (for example a model of the field)"
        )
        logger.warning(deprecation_text(old, new))
        # stacklevel 3: the line of the migration function that wrote
        warn_deprecated(old, new, stacklevel=3)

    def __deepcopy__(self, memo: dict[int, Any]) -> "DummyOutput":
        clone = DummyOutput(self._path)
        object.__getattribute__(clone, "_assigned").update(
            deepcopy(self._assigned, memo)
        )
        object.__getattribute__(clone, "_nested").update(
            deepcopy(self._nested, memo)
        )
        return clone

    def _has_assignments(self) -> bool:
        return bool(self._assigned) or any(
            child._has_assignments() for child in self._nested.values()
        )


def _lay_over(base: dict[str, Any], output: DummyOutput) -> dict[str, Any]:
    """`base` with what `output` holds written over it, nested names merged
    key by key. `base` itself is left alone."""
    result = dict(base)
    result.update(output._assigned)
    for name, child in output._nested.items():
        if not child._has_assignments():
            continue
        current = result.get(name)
        result[name] = _lay_over(
            current if isinstance(current, dict) else {}, child
        )
    return result


def _names_of(field: FieldInfo) -> set[str]:
    """Every name under which validation takes a value for `field`."""
    alias = field.validation_alias or field.alias
    items = alias.choices if isinstance(alias, AliasChoices) else [alias]
    names = {item for item in items if isinstance(item, str)}
    names |= {
        item.path[0]
        for item in items
        if isinstance(item, AliasPath)
        and item.path
        and isinstance(item.path[0], str)
    }
    if isinstance(field.alias, str):
        names.add(field.alias)
    return names


def _model_of(annotation: Any) -> type[BaseModel] | None:
    """The one model a field holds, also as `Model | None`. A container
    (`dict[str, Model]`, `list[Model]`) or a union of several models has no
    single model: its names are not checked, because a name under it is a
    key or an index."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    if get_origin(annotation) not in (Union, UnionType):
        return None
    options = [item for item in get_args(annotation) if item is not type(None)]
    if len(options) == 1:
        return _model_of(options[0])
    return None


def _unknown_names(
    output: DummyOutput, model: type[BaseModel], prefix: str
) -> list[str]:
    """The names assigned on `output` that `model` has no field for, with
    the path from the top (`address.cty`)."""
    if model.model_config.get("extra") == "allow":
        return []
    fields: dict[str, FieldInfo] = {}
    for name, field in model.model_fields.items():
        fields[name] = field
        fields.update(dict.fromkeys(_names_of(field), field))
    assigned = set(output._assigned) | {
        name
        for name, child in output._nested.items()
        if child._has_assignments()
    }
    unknown: list[str] = []
    for name in sorted(assigned):
        known = fields.get(name)
        if known is None:
            unknown.append(prefix + name)
            continue
        child = output._nested.get(name)
        inner = _model_of(known.annotation)
        if child is not None and child._has_assignments() and inner:
            unknown += _unknown_names(child, inner, f"{prefix}{name}.")
    return unknown


def _document_class(function: MigrationFunction, name: str) -> type[Document]:
    """The class that parameter `name` of `function` is annotated with."""
    label = function_name(function)
    if name not in inspect.signature(function).parameters:
        raise MigrationDefinitionError(
            f"the migration function {label} needs a parameter {name}",
            hint="Add the parameter to the function, for example input_document: OldModel.",
        )
    try:
        annotated = get_type_hints(function).get(name)
    except (NameError, AttributeError, TypeError) as error:
        raise MigrationAnnotationError(
            f"the annotations of the migration function {label} cannot be "
            f"resolved: {error}",
            hint="Import the classes of the annotations at module level, not inside a function or under TYPE_CHECKING.",
        ) from error
    if not (isinstance(annotated, type) and issubclass(annotated, Document)):
        raise MigrationAnnotationError(
            f"the parameter {name} of the migration function {label} must be "
            "annotated with a Document class",
            hint="Annotate it with a Document class, for example input_document: OldModel.",
        )
    return annotated


class IterativeMigration(BaseMigrationController):
    def __init__(
        self,
        function: MigrationFunction,
        extra_models: list[type[Document]],
        batch_size: int,
        *,
        run_actions: bool = True,
    ) -> None:
        super().__init__(function)
        self.input_model = _document_class(function, "input_document")
        self.output_model = _document_class(function, "output_document")
        self.batch_size = batch_size
        self.run_actions = run_actions
        self._models = [*extra_models, self.input_model, self.output_model]
        self._takes_self = "self" in inspect.signature(function).parameters

    def __call__(self, *args: Any, **kwargs: Any) -> None:
        return None

    @property
    def models(self) -> list[type[Document]]:
        return self._models

    async def run(self, session: Any) -> None:
        batch: list[Document] = []
        # read now, not when the migration file was imported: the model is
        # not initialized then, and its soft delete flag still has the default
        has_soft_delete = binding.has_soft_delete(self.input_model)
        async for stored in self.input_model.find_all(
            session=session, with_deleted=has_soft_delete
        ):
            batch.append(await self._convert(stored))
            if len(batch) == self.batch_size:
                await self._write(batch, session)
                batch = []
        if batch:
            await self._write(batch, session)

    async def _convert(self, stored: Document) -> Document:
        output = DummyOutput()
        arguments: dict[str, Any] = {
            "input_document": stored,
            "output_document": output,
        }
        if self._takes_self:
            arguments["self"] = None
        result = await self.function(**arguments)
        if result is not None:
            raise MigrationDefinitionError(
                f"the migration function {function_name(self.function)} "
                f"returned {type(result).__name__} instead of None",
                hint="Assign fields on output_document and return nothing "
                "(None) from an @iterative_migration function.",
            )
        self._refuse_unknown_names(output)
        converted = self.output_model.model_validate(
            _lay_over(stored.model_dump(), output), context=STORED_CONTEXT
        )
        if binding.has_soft_delete(self.output_model):
            # the hidden field is not in a plain dump: carry the mark over
            converted.beanie_deleted_at = getattr(stored, DELETED_FIELD, None)
        if converted.beanie_model.settings.use_revision:
            converted.beanie_revision_id = new_revision()
        return converted

    def _refuse_unknown_names(self, output: DummyOutput) -> None:
        """A name assigned on `output_document` that the output class has no
        field for would be dropped on validation: a typo must not go
        unnoticed. This is checked at every level where the field is a
        model. A class that keeps extra values accepts any name."""
        model = self.output_model
        unknown = _unknown_names(output, model, "")
        if unknown:
            raise MigrationDefinitionError(
                f"the migration function {function_name(self.function)} "
                f"sets {', '.join(unknown)} on output_document, but "
                f"{model.__name__} has no such field",
                hint="Set only fields of the output model, or add the field to the model.",
            )

    async def _write(self, documents: list[Document], session: Any) -> None:
        """Write a batch with a replace by id; a row that the output
        collection does not have yet is inserted (a migration into another
        collection). With `run_actions` the hooks of the ValidateOnSave and Replace
        events of the output class run for each document: the before hooks before anything
        is written (they may change the document), the after hooks when the
        batch is written. No other event runs, because nothing else happens
        to the document. A write by `replace` in 2.2.0 validated each document
        first, which runs the ValidateOnSave hooks and the `validate_on_save`
        setting; that step runs here too, before the Replace hooks."""
        if self.run_actions:
            await prepare_many(
                documents, skip_actions=None, skip_actions_on=None
            )
            for document in documents:
                await run_hooks(document, Replace, Before, [])
        # the rows go through the row gateway of the output model: the cached
        # results of the collection are made stale there, also when the write
        # fails half way
        await RowGateway(self.output_model).bulk(
            [
                RowGateway.replace_operation(
                    {"_id": document.id},
                    Encoder.dump(document),
                    call="iterative_migration",
                    options={"upsert": True},
                )
                for document in documents
            ],
            session=session,
        )
        if self.run_actions:
            for document in documents:
                await run_hooks(document, Replace, After, [])


def iterative_migration(
    document_models: list[type[Document]] | None = None,
    *,
    batch_size: int = 10000,
    run_actions: bool = True,
) -> Callable[[MigrationFunction], IterativeMigration]:
    if document_models is not None:
        if callable(document_models) and not isinstance(document_models, type):
            raise MigrationDefinitionError(
                f"@iterative_migration cannot decorate "
                f"{function_name(document_models)} without parentheses",
                hint="Write @iterative_migration() with parentheses, "
                "for example @iterative_migration() or "
                "@iterative_migration(batch_size=100).",
            )
        extra_models = validated_document_models(document_models)
    else:
        extra_models = []

    if (
        not isinstance(batch_size, int)
        or isinstance(batch_size, bool)
        or batch_size < 1
    ):
        raise MigrationDefinitionError(
            f"batch_size must be an integer from 1, got {batch_size!r}",
            hint="Pass batch_size=100 or any whole number from 1.",
        )

    if not isinstance(run_actions, bool):
        raise MigrationDefinitionError(
            f"run_actions must be True or False, got {run_actions!r}",
            hint="Pass run_actions=True or run_actions=False.",
        )

    def decorate(function: MigrationFunction) -> IterativeMigration:
        if not inspect.iscoroutinefunction(function):
            raise MigrationDefinitionError(
                f"the migration function {function_name(function)} must "
                "be an async function",
                hint="Write the function as `async def` and decorate it with @iterative_migration().",
            )
        return IterativeMigration(
            function,
            extra_models,
            batch_size,
            run_actions=run_actions,
        )

    return decorate
