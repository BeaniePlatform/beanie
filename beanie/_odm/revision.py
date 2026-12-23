"""The rule of the revision of a document, in one place.

Optimistic locking is four things: the condition in the filter, the new value
in the write, the value on the object after the write and the old value put
back when the write fails. `revision_rule` gives the first two for `replace`,
`replace_one` and `update`; the callers keep the last two where the write is.
`new_revision()` makes every new revision value; the stored key is named by
`revision_key_of`."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from bson import Binary

from beanie._odm import binding
from beanie._odm.stored_keys import StoredKey

if TYPE_CHECKING:
    from beanie.documents import Document


def revision_key_of(model: Any) -> str:
    """The stored name of the revision of a model (a class or an object)."""
    return binding.key_of(
        model if isinstance(model, type) else type(model), StoredKey.REVISION
    )


@dataclass(frozen=True)
class RevisionRule:
    """What a write asks of the revision.

    `where` is the part of the filter that asks for the revision of the copy
    (empty when nothing is checked), `new` the revision to write (`None` when
    the class has no revision) and `checking` whether the filter asks.
    """

    where: dict[str, Any]
    new: UUID | None
    checking: bool


def new_revision() -> UUID:
    """A new revision value: the one place that makes one."""
    return uuid4()


def make_revision(document: "Document") -> UUID | None:
    """A new revision for a write of this document, `None` for a class that
    has no revision. Every write changes the revision."""
    return (
        new_revision() if document.beanie_model.settings.use_revision else None
    )


@dataclass(frozen=True)
class RevisionChange:
    """The revision of the objects of one write: the new value made for each
    (`None` for a class without a revision), the old value, and the two moves
    that a write makes on the objects: `apply` puts the new value on them,
    `restore` puts the old one back. The write decides when (a failed write
    restores, a write that went through keeps the new value, a queued one
    changes the object when the writer applies it)."""

    documents: Sequence["Document"]
    previous: Sequence[UUID | None]
    new: Sequence[UUID | None]

    @classmethod
    def of(cls, documents: Sequence["Document"]) -> "RevisionChange":
        return cls(
            documents,
            [document.beanie_revision_id for document in documents],
            [make_revision(document) for document in documents],
        )

    @property
    def revision(self) -> UUID | None:
        """The new revision of a write of one document."""
        return self.new[0]

    def apply(self) -> None:
        for document, revision in zip(self.documents, self.new, strict=True):
            if revision is not None:
                document.beanie_revision_id = revision

    def restore(self, positions: Iterable[int] | None = None) -> None:
        """Put the old value back on the objects at `positions` (all by
        default)."""
        for position in (
            range(len(self.documents)) if positions is None else positions
        ):
            self.documents[position].beanie_revision_id = self.previous[
                position
            ]


def revision_rule(document: "Document", *, check: bool) -> RevisionRule:
    """The filter part and the new revision of a write of this document.
    With `check=False` (`ignore_revision`) the filter is not narrowed, the
    revision still changes."""
    new = make_revision(document)
    checking = new is not None and check
    where = (
        {revision_key_of(document): document.beanie_revision_id}
        if checking
        else {}
    )
    return RevisionRule(where=where, new=new, checking=checking)


def _is_revision_path(name: Any, key: str) -> bool:
    """The key itself or a path into it (`revision_id.x`)."""
    return isinstance(name, str) and (
        name == key or name.startswith(key + ".")
    )


def _names_revision(update: Any, key: str) -> bool:
    """Whether an encoded update (operators or pipeline) touches the revision
    key by itself: as a field of an operator, as a dotted path into it, as
    the source or the target of a `$rename`, or in a pipeline stage."""
    if isinstance(update, list):
        for stage in update:
            if not isinstance(stage, dict):
                continue
            for operator, body in stage.items():
                if operator == "$unset":
                    names = [body] if isinstance(body, str) else list(body)
                    if any(_is_revision_path(n, key) for n in names):
                        return True
                elif isinstance(body, dict) and any(
                    _is_revision_path(n, key) for n in body
                ):
                    return True
        return False
    if isinstance(update, dict):
        for operator, body in update.items():
            if not isinstance(body, dict):
                continue
            if any(_is_revision_path(n, key) for n in body):
                return True
            if operator == "$rename" and any(
                _is_revision_path(target, key) for target in body.values()
            ):
                return True
    return False


def with_new_revision(
    update: Any, *, key: str, new: UUID | None = None
) -> Any:
    """The encoded update of a write by query with the new revision added: a
    `$set` of the key (a stage of its own for a pipeline; `key` is the stored
    name of the class, `revision_key_of(model)`). The revision key
    is the ODM's: an update that writes it is refused. One
    uuid is made for the whole write, all the rows it touches get it."""
    # imported here: the exceptions import this module's neighbours
    from beanie.exceptions import UpdateError

    if _names_revision(update, key):
        raise UpdateError(
            f"the update writes {key}, the key of the revision of a "
            "document: Beanie writes a new revision with every write, so "
            "the key cannot be set by hand",
            hint=f"Remove {key} from the update; to write over "
            "another change use ignore_revision=True on a document method.",
        )
    # the update is sent as it is, so the uuid is written as the driver's
    # standard binary, the form the encoder gives it
    if not update:
        # an empty update stays what it is: the driver refuses it, as it
        # did before the revision (it is not a touch)
        return update
    revision = Binary.from_uuid(new_revision() if new is None else new)
    if isinstance(update, list):
        return [*update, {"$set": {key: revision}}]
    if isinstance(update, dict):
        merged = {**update}
        merged["$set"] = {**merged.get("$set", {}), key: revision}
        return merged
    return update
