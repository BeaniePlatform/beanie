from typing import ForwardRef

from pydantic import BaseModel

from beanie._odm import process_state
from beanie.exceptions import LinkTargetNotListedError, ModelError


def not_listed_error(
    where: str, name: str, by_string: bool
) -> LinkTargetNotListedError:
    """The error for a link whose target class `init_beanie` was not given.
    One text for a class link and for a string link."""
    given = (
        "no class with that name is registered: init_beanie was not given it"
        if by_string
        else "init_beanie was not given it"
    )
    return LinkTargetNotListedError(
        f"{where} points to the class {name!r}"
        f"{' by a string' if by_string else ''}, and {given}. Add {name} to "
        f"document_models (every class that a link points to must be listed).",
        hint=f"Add {name} to document_models in init_beanie.",
    )


class DocsRegistry:
    _registry: dict[str, type[BaseModel]] = {}

    @classmethod
    def clear(cls) -> None:
        cls._registry.clear()

    @classmethod
    def register(cls, name: str, doc_type: type[BaseModel]) -> None:
        cls._registry[name] = doc_type
        # the full name finds the class even when another class took the bare name
        cls._registry[f"{doc_type.__module__}.{doc_type.__qualname__}"] = (
            doc_type
        )

    @classmethod
    def rebuild_model(
        cls, model: type[BaseModel], *, force: bool = True
    ) -> None:
        """Rebuild `model` using registered documents as fallback types so
        cross-module string forward references in Link/BackLink resolve."""
        model.model_rebuild(
            force=force,
            raise_errors=False,
            _types_namespace=cls._registry,
        )

    @classmethod
    def evaluate_fr(
        cls,
        forward_ref: "ForwardRef | type",
        owner: type | None = None,
        field_name: str | None = None,
    ) -> type[BaseModel]:
        """
        Evaluate forward ref

        :param forward_ref: ForwardRef - forward ref to evaluate
        :param owner: the class that has the link, for the error message
        :param field_name: the field that has the link, for the error message
        :return: Type[BaseModel] - class of the forward ref
        :raises LinkTargetNotListedError: for a string link to a class that init_beanie
            was not given
        """
        if isinstance(forward_ref, ForwardRef):
            name = forward_ref.__forward_arg__
            try:
                return cls._registry[name]
            except KeyError:
                where = (
                    f"{owner.__module__}.{owner.__qualname__}.{field_name}"
                    if owner is not None
                    else "a link"
                )
                raise not_listed_error(where, name, True) from None
        if isinstance(forward_ref, type) and issubclass(
            forward_ref, BaseModel
        ):
            return forward_ref
        raise ModelError(
            f"evaluate_fr() expected a registered ForwardRef or a "
            f"BaseModel subclass, got {forward_ref!r}",
            hint="Pass a class that is registered, or a ForwardRef to the name of one.",
        )


def _forget_classes(classes: set[type]) -> None:
    """The names of the classes of a closed result no longer find them."""
    for name in [
        name
        for name, doc_type in DocsRegistry._registry.items()
        if doc_type in classes
    ]:
        del DocsRegistry._registry[name]


process_state.register(
    "beanie/_odm/registry.py:DocsRegistry._registry",
    DocsRegistry.clear,
    _forget_classes,
)
