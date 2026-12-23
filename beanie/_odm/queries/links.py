"""The plan of one link: the one object that knows how a link
field is stored, how it is looked up, and how its stages are built.

`LinkPlan` is built from the `LinkInfo` that init detects. Everything the
query layer asks about a link (its stored key, the key a lookup matches on,
the `$lookup` stages that put the linked documents in place of the links)
is asked here, not worked out again in each place."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from beanie._odm import binding
from beanie._odm.database_context import collection_name_of
from beanie._odm.fields import LinkInfo, LinkTypes
from beanie._odm.queries.linked_write import any_key
from beanie._odm.queries.scope import (
    link_scope,
    member_scope,
    scope_filter,
)

if TYPE_CHECKING:
    from beanie import Document


@dataclass(frozen=True)
class LinkPlan:
    """One link of a model: what init knows (`info`) and the stages that
    open it."""

    info: LinkInfo

    @property
    def field_name(self) -> str:
        return self.info.field_name

    @property
    def stored_key(self) -> str:
        return self.info.stored_key

    @property
    def lookup_key(self) -> str:
        return self.info.lookup_key

    @property
    def is_back(self) -> bool:
        return self.info.link_type.is_back

    @property
    def is_list(self) -> bool:
        return self.info.link_type.is_list

    @property
    def target(self) -> "type[Document]":
        # LinkInfo.document_class is typed as the generic type[BaseModel]
        # (see fields/link.py's own comment on why), but a link's target
        # is always a Document subclass in practice.
        return cast("type[Document]", self.info.document_class)

    def stages(
        self,
        queries: list[dict[str, Any]],
        current_depth: int | None = None,
        with_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        """Append the stages that open this link to `queries` (and, through
        the links of the target, the nested ones) and return `queries`."""
        info = self.info
        if info.is_fetchable is False or (
            current_depth is not None and current_depth <= 0
        ):
            return queries

        document_class = self.target
        collection_name = collection_name_of(document_class)
        new_depth = current_depth - 1 if current_depth is not None else None

        is_back = self.is_back
        is_list = self.is_list
        link_field = f"{self.lookup_key}.$id"
        # A direct link is merged back onto its field from a staging field;
        # a list is written straight to the field.
        # A list of back links is written straight to the field. A direct
        # link and a list of forward links are merged back from a staging
        # field, so that the places of the list are kept.
        as_field = (
            self.stored_key
            if is_back and is_list
            else f"_link_{self.stored_key}"
        )

        lookup_stage = _plain_lookup_stage(
            collection_name,
            "_id" if is_back else link_field,
            link_field if is_back else "_id",
            as_field,
        )
        # a target with soft delete is left out of the join when it is
        # marked, unless the read asks for the marked documents. A back link
        # finds rows by the value of a field, so a row of a sibling class
        # that holds the same value is left out too (the class and its
        # children only); a link of one id points at one row and needs no
        # class rule
        hidden = scope_filter(
            document_class,
            member_scope(document_class, with_deleted)
            if is_back
            else link_scope(with_deleted),
        )
        sub_pipeline: list[dict[str, Any]] = [
            {"$match": dict(item)} for item in hidden
        ]
        if is_back and not is_list:
            # a single back link is one to one: the first match only
            sub_pipeline.append({"$limit": 1})
        if sub_pipeline:
            lookup_stage["$lookup"]["pipeline"] = sub_pipeline
        self._attach_nested(lookup_stage, new_depth, with_deleted)
        queries.append(lookup_stage)
        if info.link_type is LinkTypes.OPTIONAL_BACK_LIST:
            # an optional list that nobody fills stays None, no empty list
            # is made for it
            queries.append(_empty_list_to_null_stage(self.stored_key))
        if is_list and not is_back:
            queries.extend(_ordered_list_stages(self.stored_key))
        elif not is_list:
            queries.extend(_merge_lookup_result_stages(self.stored_key))
        return queries

    def _attach_nested(
        self,
        lookup_stage: dict[str, Any],
        nested_depth: int | None,
        with_deleted: bool,
    ) -> None:
        """Recurse into the nested links of the target, appending each one's
        own `$lookup` (and, transitively, its nested links) onto this
        `$lookup` stage's sub-pipeline, so a chain of linked documents
        resolves within one aggregation, not one round trip per level."""
        if not self.info.nested_links:
            return
        lookup_stage["$lookup"].setdefault("pipeline", [])
        for nested in self.info.nested_links.values():
            LinkPlan(nested).stages(
                lookup_stage["$lookup"]["pipeline"],
                nested_depth,
                with_deleted,
            )


@dataclass(frozen=True)
class ModelLinks:
    """The links of one model by the key they are stored under (the alias of
    a field that has one). A filter is written with stored keys, so every
    question about a filter key is asked here, once: the string key
    `customer.city` is resolved by the model, as in v2."""

    plans: Mapping[str, LinkPlan]

    def __bool__(self) -> bool:
        return bool(self.plans)

    def starts(self, key: str) -> bool:
        """True when the key starts with the name of a link field
        (`customer`, `customer.$id`, `customer.city`). A key that holds the
        same word further down (`meta.customer.city`) does not: it is a name
        in the data."""
        return key.split(".")[0] in self.plans

    def crosses(self, key: str) -> bool:
        """True when the key goes INTO a linked document: `customer.city`
        where `customer` is a link. A key that only names the link itself
        (`customer`, `customer.$id`) does not."""
        first, *rest = key.split(".")
        return (
            first in self.plans and bool(rest) and not rest[0].startswith("$")
        )

    def walks_into(self, node: Any) -> bool:
        """True when a key of the filter reaches a field of a linked
        document (see `crosses`)."""
        return self.crossed_link(node) is not None

    def crossed_link(self, node: Any) -> str | None:
        """The stored key of the first link whose linked document a key of
        the filter reaches into (see `crosses`), or None."""
        found: list[str] = []

        def crossing(key: str) -> bool:
            if not self.crosses(key):
                return False
            found.append(key.split(".")[0])
            return True

        return found[0] if any_key(node, crossing) else None

    def touches(self, node: Any) -> bool:
        """True when a key of the filter starts with the name of a link
        field (`customer`, `customer._id`, `customer.city`), or the filter
        has a `$expr`, which may read any field. Then the filter must run on
        the fetched documents, after the `$lookup` stages."""
        return any_key(node, lambda key: key == "$expr" or self.starts(key))


def link_fields_of(
    model: Any, *, with_children: bool = False
) -> dict[str, tuple[LinkInfo, list[str] | None]]:
    """The link fields of `model` (and of its descendants when
    `with_children=True`). Each entry maps field name to `(LinkInfo,
    owner_class_ids)`: `None` for links declared on `model` itself (present on
    every returned row) and the list of descendant class ids for child-only
    links."""
    own = model.beanie_links.fields or {}
    entries: dict[str, tuple[LinkInfo, list[str] | None]] = {
        name: (info, None) for name, info in own.items()
    }
    if with_children:
        for child_id, child in binding.family_of(model).children.items():
            for name, info in (child.beanie_links.fields or {}).items():
                if name in own:
                    continue
                existing = entries.get(name)
                if existing is not None and existing[1] is not None:
                    existing[1].append(child_id)
                else:
                    entries[name] = (info, [child_id])
    return entries


def links_of(model: Any, *, with_children: bool = False) -> ModelLinks:
    """The links of `model` (and its children when `with_children`), by stored
    key."""
    found = link_fields_of(model, with_children=with_children)
    return ModelLinks(
        {info.stored_key: LinkPlan(info) for info, _ in found.values()}
    )


def child_only_guard_stage(
    field_name: str, class_key: str, owner_class_ids: list[str]
) -> dict[str, Any]:
    """Keep a child-only link field only on rows of the classes that declare
    it; remove it from parent and sibling rows."""
    return {
        "$addFields": {
            field_name: {
                "$cond": {
                    "if": {"$in": [f"${class_key}", owner_class_ids]},
                    "then": f"${field_name}",
                    "else": "$$REMOVE",
                }
            }
        }
    }


def _merge_lookup_result_stages(field_name: str) -> list[dict[str, Any]]:
    """
    After a `$lookup` into the staging field `_link_<field_name>`,
    merge its (at most one, post-`$unwind`) result back onto
    `field_name` - keeping the field's current value (an unresolved
    `Link`/`BackLink`) when nothing was found - then drop the
    staging field.

    `$addFields`/`$project` rather than the equivalent `$set`/
    `$unset` aliases (the stages they are sugar for).
    """
    staging_field = f"_link_{field_name}"
    staging_path = f"${staging_field}"

    flatten_staged_lookup_result = {
        "$unwind": {
            "path": staging_path,
            "preserveNullAndEmptyArrays": True,
        }
    }
    keep_lookup_result_or_fall_back_to_existing_value = {
        "$cond": {
            "if": {"$ifNull": [staging_path, False]},
            "then": staging_path,
            "else": f"${field_name}",
        }
    }
    overwrite_field_with_merged_value = {
        "$addFields": {
            field_name: keep_lookup_result_or_fall_back_to_existing_value
        }
    }
    drop_staging_field = {"$project": {staging_field: 0}}

    return [
        flatten_staged_lookup_result,
        overwrite_field_with_merged_value,
        drop_staging_field,
    ]


def _ordered_list_stages(field_name: str) -> list[dict[str, Any]]:
    """
    After a `$lookup` of a list of links into `_link_<field_name>`: put
    the field together again from the list that was stored. Each place
    of the list gets the document that was found for its id, or keeps
    the link when nothing was found (the target is gone or soft
    deleted). So the order of the stored list is kept, and a place is
    never lost.

    The id is read with `$getField`, because the key of a reference is
    `$id`, which a field path cannot name.
    """
    staging = f"$_link_{field_name}"
    reference_id = {
        "$getField": {"field": {"$literal": "$id"}, "input": "$$ref"}
    }
    found = {
        "$first": {
            "$filter": {
                "input": staging,
                "as": "document",
                "cond": {"$eq": ["$$document._id", "$$ref_id"]},
                "limit": 1,
            }
        }
    }
    place = {
        "$let": {
            "vars": {"ref_id": reference_id},
            "in": {"$ifNull": [found, "$$ref"]},
        }
    }
    # a list that is null or missing is an empty list
    source = {"$cond": [{"$isArray": f"${field_name}"}, f"${field_name}", []]}
    return [
        {
            "$addFields": {
                field_name: {
                    "$map": {
                        "input": source,
                        "as": "ref",
                        "in": place,
                    }
                }
            }
        },
        {"$project": {f"_link_{field_name}": 0}},
    ]


def _empty_list_to_null_stage(field_name: str) -> dict[str, Any]:
    """Turn the empty list that a `$lookup` of an optional list of back
    links gives into null, so the field stays `None` when nothing was
    found."""
    path = f"${field_name}"
    return {
        "$addFields": {
            field_name: {
                "$cond": {
                    "if": {"$gt": [{"$size": path}, 0]},
                    "then": path,
                    "else": None,
                }
            }
        }
    }


def _plain_lookup_stage(
    collection_name: str,
    local_field: str,
    foreign_field: str,
    as_field: str,
) -> dict[str, Any]:
    """
    The `$lookup` form with `localField` and `foreignField`: a plain
    join against `collection_name`, with results gathered into
    `as_field`.
    Identical across every `LinkTypes` branch - only which
    field plays which role differs - so `LinkPlan.stages` builds
    this dict once, here, rather than repeating the same four keys
    in each branch.
    """
    return {
        "$lookup": {
            "from": collection_name,
            "localField": local_field,
            "foreignField": foreign_field,
            "as": as_field,
        }
    }
