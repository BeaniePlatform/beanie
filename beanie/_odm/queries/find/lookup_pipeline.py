from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from beanie._odm.fields import LinkInfo
from beanie._odm.queries.links import (
    LinkPlan,
    child_only_guard_stage,
    link_fields_of,
)
from beanie._odm.utils.close_match import close_match, close_text
from beanie.exceptions import QueryError

if TYPE_CHECKING:
    from beanie import Document


def refuse_unknown_depth_names(
    where: str,
    known: set[str],
    nesting_depths_per_field: Mapping[str, int] | None,
) -> None:
    """A name in `nesting_depths_per_field` that is no link field of `where`
    (a model, or the models of one batch) is an error, with the close name
    when there is one: a typo would otherwise change nothing, silently."""
    for name in nesting_depths_per_field or ():
        if name not in known:
            raise QueryError(
                f"nesting_depths_per_field names '{name}', which is "
                f"no link field of {where}"
                f"{close_text(close_match(name, known))}",
                hint="Use the names of the link fields: "
                f"{', '.join(sorted(known)) or '(none)'}.",
            )


class LookupPipelineBuilder:
    """Builds the `$lookup`-based aggregation-pipeline stages that
    resolve a `Document`'s `Link`/`BackLink` fields for a
    `fetch_links=True` query.
    """

    def build(
        self,
        cls: type["Document"],
        nesting_depth: int | None = None,
        nesting_depths_per_field: Mapping[str, int] | None = None,
        with_deleted: bool = False,
        with_children: bool = False,
    ) -> list[dict[str, Any]]:
        queries: list[dict[str, Any]] = []
        link_entries = link_fields_of(cls, with_children=with_children)
        refuse_unknown_depth_names(
            cls.__name__,
            {info.field_name for info, _ in link_entries.values()},
            nesting_depths_per_field,
        )
        class_key = cls.beanie_model.settings.class_key
        for link_info, owner_class_ids in link_entries.values():
            field_depth = (
                nesting_depths_per_field.get(link_info.field_name)
                if nesting_depths_per_field is not None
                else None
            )
            self.lookup_for(
                link_info=link_info,
                queries=queries,
                current_depth=(
                    field_depth if field_depth is not None else nesting_depth
                ),
                with_deleted=with_deleted,
            )
            if owner_class_ids is not None:
                queries.append(
                    child_only_guard_stage(
                        link_info.stored_key, class_key, owner_class_ids
                    )
                )
        return queries

    def lookup_for(
        self,
        link_info: LinkInfo,
        queries: list[dict[str, Any]],
        current_depth: int | None = None,
        with_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        return LinkPlan(link_info).stages(queries, current_depth, with_deleted)
