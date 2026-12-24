"""The rules of a model that every read adds to the criteria of the user:
which class is visible, whether its children are,
and what is done with the rows marked deleted.

They are the field `scope` of the `QuerySpec`, not criteria in the list of the
user. One function, `scope_filter`, turns a scope into criteria, and the find,
the count, the update, the delete, the frame and the link joins all take them
from it. The names of the stored keys are written here and nowhere else in
the code of the queries.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from beanie._odm import binding
from beanie._odm.enums import ModelType
from beanie._odm.stored_keys import StoredKey, default_key
from beanie._odm.utils.typing import stored_names
from beanie._time import utcnow
from beanie.exceptions import (
    DocumentNotFoundError,
    SoftDeleteNotEnabledError,
    UsageError,
)

if TYPE_CHECKING:
    from beanie.documents import Document

Deleted = Literal["hidden", "all", "only"]

# The default stored name of the deleted mark, for the places that know no
# class (the data service reads raw collections). A class stores the mark
# under `binding.key_of(model, StoredKey.DELETED)`.
DELETED_KEY = default_key(StoredKey.DELETED)


# The one sentence that every error about a marked row carries:
# the write of a document and `replace_many` both use it.
MARKED_ROW_RULE = (
    "a row that is marked as deleted is found only with with_deleted=True"
)


def deleted_key_of(model: Any) -> str:
    """The stored name of the deleted mark of a model (a class or an
    object)."""
    return binding.key_of(
        model if isinstance(model, type) else type(model), StoredKey.DELETED
    )


def marked_error(document: "Document") -> DocumentNotFoundError:
    name = type(document).__name__
    return DocumentNotFoundError(
        f"the {name} {document.id} is not found: {MARKED_ROW_RULE}",
        hint=f"Call restore() on the {name} to bring it back, or pass "
        "with_deleted=True to write the marked row.",
    )


@dataclass(frozen=True, slots=True)
class Scope:
    """The rules of the model for one query.

    :param with_children: the children of the class are visible too
    :param deleted: `"hidden"` leaves out the rows marked deleted (a model
        with soft delete), `"all"` shows them with the others, `"only"` shows
        only them (`restore()`)
    :param classes: the rule of the class applies; False for the target of a
        link and for the Frame of a root
    :param in_stage: the rules are already inside the `$vectorSearch` stage of
        the query, so no criteria are added again
    """

    with_children: bool = False
    deleted: Deleted = "hidden"
    classes: bool = True
    in_stage: bool = False

    @property
    def shows_deleted(self) -> bool:
        """The rows marked deleted are read with the others."""
        return self.deleted == "all"


def link_scope(with_deleted: bool) -> Scope:
    """The scope of the target of a link: its own rules, no class rule."""
    return Scope(deleted="all" if with_deleted else "hidden", classes=False)


def scoped_stored_names(model: Any, scope: Scope) -> set[str]:
    """The names under which the classes that a query of `model` in `scope`
    reads keep their fields: with the children, theirs too."""
    names = stored_names(model)
    if scope.with_children:
        for child in binding.family_of(model).children.values():
            names |= stored_names(child)
    return names


def _has_class_rule(model: "type[Document]") -> bool:
    return (
        model.beanie_model.model_type == ModelType.Document
        and binding.family_of(model).inited
    )


def scope_of(
    *,
    with_children: bool = False,
    with_deleted: bool = False,
) -> Scope:
    """The scope of a find of a model: the class rule is always on, whatever
    the criteria of the user say about the class key (they narrow the query
    inside the class, they do not widen it)."""
    return Scope(
        with_children=with_children,
        deleted=link_scope(with_deleted).deleted,
    )


def frame_scope(model: "type[Document]") -> Scope:
    """The scope of a Frame of `model`: a child of a family reads its own
    class and its children (as `find()` does). A root and a model with no
    family add no class condition, as a Frame always read them."""
    family = binding.family_of(model)
    child = family.inited and family.parent is not None
    return Scope(with_children=True, classes=child)


def member_scope(model: "type[Document]", with_deleted: bool) -> Scope:
    """The scope of a model that a concat or a join of a Frame adds: the rows
    of its class and its children (a child of a family), the deleted mark as
    asked."""
    return replace(
        frame_scope(model), deleted=link_scope(with_deleted).deleted
    )


def _class_filter(
    model: "type[Document]", scope: Scope
) -> list[dict[str, Any]]:
    settings = model.beanie_model.settings
    if not scope.classes or not _has_class_rule(model):
        return []
    family = binding.family_of(model)
    is_root = family.parent is None
    wanted: Any
    if scope.with_children:
        values: list[Any] = [family.class_id, *family.children]
        if is_root:
            values.append(None)
        wanted = {"$in": values}
    elif is_root:
        wanted = {"$in": [family.class_id, None]}
    else:
        wanted = family.class_id
    return [{settings.class_key: wanted}]


def deleted_condition(
    deleted: Deleted, key: str = DELETED_KEY
) -> dict[str, Any] | None:
    """The condition on the deleted mark for a mode, by itself: for a place
    that knows the collection and not the model (the data service; `key` is
    then the default). None when the mode shows every row."""
    if deleted == "all":
        return None
    if deleted == "only":
        return {key: {"$ne": None}}
    return {key: None}


def deleted_row_expr(row: str, key: str = DELETED_KEY) -> dict[str, Any]:
    """The aggregation expression that is true for a joined `row` (a path such
    as `"$$this"`) that no soft delete marked. A row of a collection that has
    no mark has no key, so a missing key counts as not marked."""
    return {"$eq": [{"$ifNull": [f"{row}.{key}", None]}, None]}


def _deleted_filter(
    model: "type[Document]", scope: Scope
) -> list[dict[str, Any]]:
    if not binding.has_soft_delete(model):
        return []
    condition = deleted_condition(scope.deleted, deleted_key_of(model))
    return [condition] if condition else []


def scope_filter(
    model: "type[Document]", scope: Scope
) -> list[dict[str, Any]]:
    """The criteria of `scope` for `model`: the class, then the deleted mark.
    Empty for a model that has neither rule, and for a scope that is already
    inside the vector search stage."""
    if scope.in_stage:
        return []
    mixed = _family_branches(model, scope)
    if mixed is not None:
        return [{"$or": mixed}]
    return [*_class_filter(model, scope), *_deleted_filter(model, scope)]


def scope_stages(
    model: "type[Document]",
    *,
    with_children: bool = False,
    with_deleted: bool = False,
) -> list[dict[str, Any]]:
    """Return the `$match` stage that enforces `model`'s class and soft-delete
    scope, reusing `scope_filter`.

    Intended for aggregation sub-pipelines such as `$lookup` and `$unionWith`
    that read from another Beanie Document's collection.

    :param model: an initialized `Document` subclass
    :param with_children: include descendant classes of a class family
    :param with_deleted: include soft-deleted documents
    :return: `[{"$match": ...}]`, or `[]` when the model has no active scope
    :raises UsageError: `model` is not a `Document` subclass
    :raises CollectionNotInitializedError: `model` has not been initialized
    """
    from beanie.documents import Document

    if not (isinstance(model, type) and issubclass(model, Document)):
        raise UsageError(
            f"scope_stages() expects a Document subclass, got {model!r}",
            hint="Pass a Document subclass initialized with init_beanie().",
        )
    _ = model.beanie_model.settings
    criteria = scope_filter(
        model,
        scope_of(with_children=with_children, with_deleted=with_deleted),
    )
    if not criteria:
        return []
    query = criteria[0] if len(criteria) == 1 else {"$and": criteria}
    return [{"$match": query}]


def _family_branches(
    model: "type[Document]", scope: Scope
) -> list[dict[str, Any]] | None:
    """A read with children where the classes do not agree on soft delete:
    one branch for each class, with the deleted rule of that
    class, so the rows that a child deleted are not shown because the class
    the call was made on has no soft delete. A row of a class that no member
    knows keeps showing, as before. None when every class has the same rule
    and the one condition of `_class_filter` and `_deleted_filter` is right."""
    settings = model.beanie_model.settings
    if (
        not scope.with_children
        or scope.deleted == "all"
        or not binding.family_of(model).inited
        or not binding.family_of(model).children
    ):
        return None
    members = [model, *binding.family_of(model).children.values()]
    if len({binding.has_soft_delete(member) for member in members}) == 1:
        return None
    known: list[Any] = [
        binding.family_of(member).class_id for member in members
    ]
    if binding.family_of(model).parent is None:
        known.append(None)
    branches: list[dict[str, Any]] = []
    for member in members:
        rule = _deleted_filter(member, scope)
        if scope.deleted == "only" and not rule:
            continue
        member_family = binding.family_of(member)
        class_match: Any = (
            {"$in": [member_family.class_id, None]}
            if member_family.parent is None
            else member_family.class_id
        )
        branches.append(
            {settings.class_key: class_match, **rule[0]}
            if rule
            else {settings.class_key: class_match}
        )
    # a row of no known class shows only where the plain filter had no class
    # condition (a Frame of the root): `find` of any class never showed it
    if scope.deleted != "only" and not (
        scope.classes and _has_class_rule(model)
    ):
        branches.append({settings.class_key: {"$nin": known}})
    return branches


def row_is_marked(row: Mapping[str, Any], key: str = DELETED_KEY) -> bool:
    """Whether a stored row carries the deleted mark (under `key`, the
    default for a place that knows no model). The one place that reads the
    mark of a row, next to the one that writes it."""
    return row.get(key) is not None


def refuse_restore_without_soft_delete(model: "type[Document]") -> None:
    """The one refusal of `restore()`, in the document form and the query
    form, on a class that does not use soft delete."""
    if not binding.has_soft_delete(model):
        raise SoftDeleteNotEnabledError(
            f"{model.__name__}.restore(): this class does not use soft "
            "delete, so there is nothing to restore. Set "
            "Settings.use_soft_delete = True on the class.",
            hint="Set use_soft_delete = True in the Settings of the class.",
        )


def soft_delete_update(model: "type[Document]") -> dict[str, Any] | None:
    """The update a delete of a model with soft delete runs instead of
    removing rows; None for a model without it."""
    if not binding.has_soft_delete(model):
        return None
    return soft_delete_mark(deleted_key_of(model))


def soft_delete_mark(key: str = DELETED_KEY) -> dict[str, Any]:
    """The update that marks a row deleted, by itself: for a place that knows
    the collection and not the model (the data service; `key` is then the
    default)."""
    return {"$set": {key: utcnow()}}


def restore_update(key: str = DELETED_KEY) -> dict[str, Any]:
    """The update that brings the rows marked deleted back."""
    return {"$set": {key: None}}
