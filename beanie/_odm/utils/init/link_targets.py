"""The targets of the links of the classes of one `init_beanie` call. Every
class that a link points to must be in the list of the call: a target that is
missing used to pass the init and fail at the first use."""

from collections.abc import Iterable
from typing import ForwardRef

from beanie._odm.registry import DocsRegistry, not_listed_error
from beanie._odm.utils.typing import (
    get_model_fields,
    walk_annotation,
)
from beanie._odm.views import View
from beanie.documents import Document

# the base classes themselves are no model of any collection and cannot be
# listed: `Link[Document]` points to a document of any class
_BASES = (Document, View)


def check_link_targets(models: Iterable[type]) -> None:
    """Refuse a link whose target class is not among `models`.

    :raises LinkTargetNotListedError: the owner, the field and the class are
        named, with the hint to add the class to `document_models`.
    """
    listed = set(models)
    for owner in dict.fromkeys(models):
        for name, field in get_model_fields(owner).items():
            for is_link, found in walk_annotation(field.annotation):
                if not is_link or not isinstance(found, (ForwardRef, type)):
                    continue
                target = DocsRegistry.evaluate_fr(found, owner, name)
                if target not in listed and target not in _BASES:
                    where = f"{owner.__module__}.{owner.__qualname__}.{name}"
                    raise not_listed_error(
                        where,
                        target.__name__,
                        isinstance(found, ForwardRef),
                    )
