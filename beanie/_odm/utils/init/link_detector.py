from typing import Any, cast, get_args, get_origin

from pydantic.fields import FieldInfo

from beanie._odm import binding
from beanie._odm.fields import (
    BackLink,
    FieldHandle,
    FieldRef,
    Link,
    LinkInfo,
    LinkTypes,
)
from beanie._odm.registry import DocsRegistry
from beanie._odm.utils.field_shapes import class_key, stored_key
from beanie._odm.utils.init.model_checks import (
    mentions_link,
    unsupported_link_shape,
)
from beanie._odm.utils.typing import (
    get_extra_field_info,
    get_model_fields,
    unwrap_optional,
)
from beanie.exceptions import InitError

_LINK_LIKE_CLASSES = (Link, BackLink)


def _original_field_name(field: FieldInfo) -> str:
    # A BackLink field's own declaration always stamps its "original_field"
    # extra with the name of the Link field on the other side - unlike
    # get_extra_field_info()'s other callers (e.g. the "hidden" flag),
    # this one is always a field name, never a bool or anything else.
    return cast(str, get_extra_field_info(field, "original_field"))


def _is_link_field(field: FieldInfo) -> bool:
    """Whether the field is a `Link` (bare, in a list or optional), not a
    `BackLink` and not any other field."""
    annotation = unwrap_optional(field.annotation) or field.annotation
    if get_origin(annotation) is list:
        args = get_args(annotation)
        annotation = args[0] if len(args) == 1 else annotation
    return get_origin(annotation) is Link


def _check_original_field(
    owner: type | None, field_name: str, target: Any, original: str
) -> None:
    """The `original_field` of a BackLink names a Link field of the target
    class; a wrong name would give an empty list at every
    `fetch_links` without a word."""
    fields = get_model_fields(target)
    field = fields.get(original)
    if field is not None and _is_link_field(field):
        return
    # the stored key of a Link field (its alias) is a spelling that works
    # too: the lookup uses the string as the stored key
    for name, candidate in fields.items():
        if (
            _is_link_field(candidate)
            and stored_key(name, candidate.alias) == original
        ):
            return
    owner_name = getattr(owner, "__name__", "?")
    target_name = getattr(target, "__name__", str(target))
    links = [name for name, f in fields.items() if _is_link_field(f)]
    what = (
        f"is not a field of {target_name}"
        if field is None
        else f"is a field of {target_name} that is not a Link"
    )
    raise InitError(
        f"{owner_name}.{field_name}: the BackLink says original_field="
        f"{original!r}, which {what}",
        hint=(
            f"Name a Link field of {target_name} that points back to "
            f"{owner_name}: {', '.join(links)}."
            if links
            else f"{target_name} has no Link field; add one that points "
            f"to {owner_name} and name it in original_field."
        ),
    )


class LinkDetector:
    """Recognizes a `Link`/`BackLink` field - in any of its supported
    spellings (bare, `list[...]`, `Optional[...]`, `Optional[list[...]]`)
    - and resolves the `LinkInfo` describing it, including recursively
    discovering nested links up to a configured depth."""

    def __init__(self, handle: FieldHandle | None = None) -> None:
        # the field plan of the init_beanie call that this detector serves
        self.handle = handle if handle is not None else FieldHandle()

    def init_fields(self, cls: Any) -> None:
        """Give every field of a Document or View a `FieldRef` (so
        `Model.field` works in queries) and register its link fields, with
        the depth rules of the class settings."""
        link_fields: dict[str, LinkInfo] = {}
        binding.set_link_fields(cls, link_fields)
        settings = cls.beanie_model.settings
        self.handle.register(cls)
        key = class_key(cls)
        for name, field in get_model_fields(cls).items():
            setattr(
                cls,
                name,
                FieldRef(
                    self.handle,
                    key,
                    (("attr", name),),
                    cls.__name__,
                ),
            )
            link_info = self.detect_link(field, name, cls)
            if link_info is None:
                continue
            depth_level = settings.max_nesting_depths_per_field.get(name)
            if depth_level is None:
                depth_level = settings.max_nesting_depth
            if depth_level > 0:
                link_fields[name] = link_info
                self.check_nested_links(link_info, current_depth=depth_level)
            else:
                link_info.is_fetchable = False
                link_fields[name] = link_info

    def detect_link(
        self, field: FieldInfo, field_name: str, owner: type | None = None
    ) -> LinkInfo | None:
        """
        Classify `field`'s annotation as one of the 8 supported link
        shapes - `Link`/`BackLink`, each bare, in a `list[...]`, or
        wrapped in `Optional[...]`/`| None` (including optional list)
        - and build the matching `LinkInfo`. Returns `None` for any
        annotation that isn't a link at all, which is the common case.
        """
        annotation = field.annotation
        unwrapped = unwrap_optional(annotation)
        is_optional = unwrapped is not None
        if is_optional:
            annotation = unwrapped
        origin = get_origin(annotation)
        args = get_args(annotation)

        is_list = origin is list
        if is_list:
            if len(args) != 1:
                return self._not_a_link(field, field_name, owner)
            annotation = args[0]
            origin = get_origin(annotation)
            args = get_args(annotation)

        if origin not in _LINK_LIKE_CLASSES:
            return self._not_a_link(field, field_name, owner)

        is_back = origin is BackLink
        link_type = {
            (False, False, False): LinkTypes.DIRECT,
            (False, False, True): LinkTypes.BACK_DIRECT,
            (False, True, False): LinkTypes.LIST,
            (False, True, True): LinkTypes.BACK_LIST,
            (True, False, False): LinkTypes.OPTIONAL_DIRECT,
            (True, False, True): LinkTypes.OPTIONAL_BACK_DIRECT,
            (True, True, False): LinkTypes.OPTIONAL_LIST,
            (True, True, True): LinkTypes.OPTIONAL_BACK_LIST,
        }[is_optional, is_list, is_back]

        key = stored_key(field_name, field.alias)
        document_class = DocsRegistry.evaluate_fr(args[0], owner, field_name)
        if is_back:
            _check_original_field(
                owner, field_name, document_class, _original_field_name(field)
            )
        return LinkInfo(
            field_name=field_name,
            stored_key=key,
            lookup_field_name=(
                _original_field_name(field) if is_back else key
            ),
            document_class=document_class,
            link_type=link_type,
        )

    @staticmethod
    def _not_a_link(
        field: FieldInfo, field_name: str, owner: type | None
    ) -> None:
        """A field that is not a link: fine, unless a Link or BackLink stands
        in its annotation in a shape that is not supported."""
        if mentions_link(field.annotation):
            raise unsupported_link_shape(owner, field_name, field.annotation)
        return None

    def check_nested_links(
        self, link_info: LinkInfo, current_depth: int | None
    ) -> None:
        """
        Populate `link_info.nested_links` by scanning
        `link_info.document_class`'s own fields for further links, and
        recursing into each one found, down to `current_depth` levels
        (unlimited when `current_depth` is `None`).
        """
        if current_depth == 1:
            return

        next_depth = None if current_depth is None else current_depth - 1
        for nested_field_name, nested_field in get_model_fields(
            link_info.document_class
        ).items():
            nested_link_info = self.detect_link(
                nested_field, nested_field_name, link_info.document_class
            )
            if nested_link_info is not None:
                nested_links = link_info.nested_links
                if nested_links is None:
                    nested_links = {}
                    link_info.nested_links = nested_links
                nested_links[nested_field_name] = nested_link_info
                self.check_nested_links(nested_link_info, next_depth)
