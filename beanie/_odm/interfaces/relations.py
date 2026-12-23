from abc import abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar, cast

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._deprecation import warn_member
from beanie._odm.fields import FieldRef, Link, LinkInfo, LinkTypes
from beanie._odm.queries.links import LinkPlan
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.gather import gather_all
from beanie._odm.utils.typing import get_model_fields
from beanie.exceptions import DocumentNotFoundError, QueryError

if TYPE_CHECKING:
    from beanie._odm.namespaces import NameGroup


class RelationsModelInterface:
    """Resolves a document's `Link`/`BackLink` fields in place, for
    code that loaded a document without `fetch_links=True` and later
    decides it needs some or all of the linked data after all."""

    @classmethod
    @abstractmethod
    def find_one(cls, *conditions: Any, **kwargs: Any) -> Any:
        pass

    # the group of the links
    beanie_links: "ClassVar[NameGroup[Any]]"

    @classmethod
    def get_link_fields(cls) -> dict[str, LinkInfo] | None:
        warn_member("Model.get_link_fields()")
        return cls.beanie_links.fields

    async def fetch_link(
        self,
        field: str | Any,
        *,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
    ) -> None:
        """
        Resolve a single link field by name, in place.

        A `BackLink` field is always re-queried against the other
        side's collection (there's nothing stored on this side to
        tell whether it's "already resolved"). A forward `Link` field
        (or list of them) is only touched if it still holds unfetched
        `Link`s - an already-resolved value, or a list mixing
        resolved documents with unfetched `Link`s, is left as-is
        except for the entries that actually need fetching.

        A back link of a document that is not saved yet is left as it is:
        there is nothing stored on this side to query the other side by, so
        for a new object it fetches nothing.

        With a `session` every read joins it. With `with_deleted=True` the
        targets that are marked as deleted (soft delete) are loaded too.

        :raises QueryError: when the class has no field of that name, or the
            field is not a link (the message lists the link fields).
        """
        if isinstance(field, FieldRef):
            field = str(field)
        if not isinstance(field, str):
            raise QueryError(
                f"fetch_link() takes the name of a field as text, got "
                f"{type(field).__name__} ({field!r}). Example: "
                f'fetch_link("room").',
                hint="Pass the name of a link field as text, for example fetch_link('room').",
            )
        link_fields = self.beanie_links.fields
        link_info = link_fields.get(field) if link_fields else None
        if link_info is None:
            names = ", ".join(sorted(link_fields or {})) or "none"
            known = field in get_model_fields(cast("BaseModel", self))
            problem = (
                f"{str(field)!r} is not a link field of {type(self).__name__}"
                if known
                else f"{type(self).__name__} has no field {str(field)!r}"
            )
            raise QueryError(
                f"{problem}, so fetch_link() cannot load it. Link fields of "
                f"{type(self).__name__}: {names}",
                hint="Use the name of one of the link fields of the class.",
            )

        self._links_read_where_i_do()
        if link_info.link_type.is_back:
            await self._fetch_back_link(
                field, link_info, session, with_deleted
            )
            return

        value = getattr(self, field, None)
        if isinstance(value, Link):
            setattr(
                self,
                field,
                await value.fetch(
                    fetch_links=True,
                    session=session,
                    with_deleted=with_deleted,
                ),
            )
        elif isinstance(value, list) and value:
            setattr(
                self,
                field,
                await Link.fetch_list(
                    value,
                    fetch_links=True,
                    session=session,
                    with_deleted=with_deleted,
                ),
            )

    async def _fetch_back_link(
        self,
        field: str,
        link_info: LinkInfo,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
    ) -> None:
        self_id = getattr(self, "id", None)
        if self_id is None:
            # Nothing stored on this side to query the other side's
            # collection by - true for an unsaved Document, and always
            # true for a class with no `id` field at all (e.g. `View`).
            return
        plan = LinkPlan(link_info)
        query = {f"{plan.lookup_key}.$id": self_id}
        document_class = plan.target
        if plan.is_list:
            found = await (
                document_class.find(
                    query,
                    session=session,
                    with_deleted=with_deleted,
                    with_children=True,
                )
                ._in_database(self._own_database())
                .to_list()
            )
            if not found and link_info.link_type is (
                LinkTypes.OPTIONAL_BACK_LIST
            ):
                # an optional list that nobody fills is None, not empty
                setattr(self, field, None)
                return
            setattr(self, field, found)
            return
        result = await (
            document_class.find(
                query,
                session=session,
                with_deleted=with_deleted,
                with_children=True,
            )
            ._in_database(self._own_database())
            .first_or_none()
        )
        if result is not None:
            setattr(self, field, result)

    async def fetch_all_links(
        self,
        *,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
    ) -> None:
        """
        Resolve every link field declared on this document.

        Rather than one query per field (a genuine N+1 for a document
        with several link fields), this runs a
        single `find_one(fetch_links=True)` self-lookup, which already
        resolves every link field (forward and back) via one
        aggregation pipeline, and copies the results onto the fields
        that actually needed fetching.

        Falls back to fetching each field individually, concurrently,
        when this document has no id yet (nothing to look up by) -
        true for an unsaved Document, and always true for a class with
        no `id` field at all (e.g. `View`), which loses the single-query
        batching but stays correct either way. With a `session` every read
        joins it, and the fields are then fetched one after the other (the
        operations of one session must not overlap).

        The read comes from the database, never from the query cache of the
        model. The row of this document is read first, every time, also when
        every link is loaded already and also for a class without links. When
        it is not found, for example because it is marked as deleted (soft
        delete), the call raises `DocumentNotFoundError`;
        `with_deleted=True` reads the marked row and loads the marked targets
        too.

        :raises DocumentNotFoundError: the row of this document is not found.
        """
        declared_links = self.beanie_links.fields or {}
        self._links_read_where_i_do()

        fields_to_fetch = [
            field_name
            for field_name, link_info in declared_links.items()
            if self._link_field_needs_fetch(field_name, link_info)
        ]

        self_id = getattr(self, "id", None)
        if self_id is None:
            if not fields_to_fetch:
                return
            if session is not None:
                for field_name in fields_to_fetch:
                    await self.fetch_link(
                        field_name, session=session, with_deleted=with_deleted
                    )
                return
            await gather_all(
                [
                    self.fetch_link(field_name, with_deleted=with_deleted)
                    for field_name in fields_to_fetch
                ]
            )
            return

        fetched = (
            await type(self)
            .find_one(
                {"_id": self_id},
                # with no link left to fetch only the row is read
                fetch_links=bool(fields_to_fetch),
                session=session,
                with_deleted=with_deleted,
                # the call is made to get the targets as they are now
                ignore_cache=True,
            )
            ._in_database(self._own_database())
        )
        if fetched is None:
            name = type(self).__name__
            raise with_place(
                DocumentNotFoundError(
                    f"fetch_all_links(): the row of this {name} ({self_id}) is "
                    f"not found. If it is marked as deleted (soft delete), pass "
                    f"with_deleted=True.",
                    hint="Pass with_deleted=True if the row is soft deleted, otherwise insert the document first.",
                ),
                model=type(self),
                document_id=self_id,
            )
        for field_name in fields_to_fetch:
            setattr(self, field_name, getattr(fetched, field_name))

    def _own_database(self) -> Any:
        """The database this document was loaded from or inserted into. A
        view has none of its own (it follows the block); `Document` overrides
        this."""
        return None

    def _links_read_where_i_do(self) -> None:
        """A link that was put on a document after it was loaded does not
        know its database yet: it reads where the document was loaded from.
        A view has nothing to hand on; `Document` overrides this."""

    def _link_field_needs_fetch(
        self, field_name: str, link_info: LinkInfo
    ) -> bool:
        if link_info.link_type.is_back:
            return True
        value = getattr(self, field_name, None)
        if isinstance(value, Link):
            return True
        return isinstance(value, list) and any(
            isinstance(item, Link) for item in value
        )
