import copy
import dataclasses
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, LiteralString, cast

from pydantic import BaseModel, ValidationError
from pydantic_core import (
    InitErrorDetails,
    PydanticCustomError,
    to_jsonable_python,
)

from beanie._odm import binding
from beanie._odm.enums import ModelType
from beanie._odm.fields.sensitive_value import MASK
from beanie._odm.lifecycle import mark_loaded
from beanie._odm.stored_keys import HIDDEN_FIELDS
from beanie._odm.utils.class_cache import ClassCache
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.raw_decode import reset_raw_decoder
from beanie._odm.utils.stored_walk import (
    reset_stored_walk,
    validate_stored,
)
from beanie._odm.utils.typing import get_model_fields
from beanie.exceptions import StoredDataError, UnknownClassValueError

if TYPE_CHECKING:
    from beanie.documents import Document


def _is_field_frozen(model: BaseModel, field_name: str) -> bool:
    """Check if a specific field on a model is frozen."""
    fields = get_model_fields(model)
    field_info = fields.get(field_name)
    if field_info is not None and field_info.frozen:
        return True
    return False


def _safe_setattr(
    model: BaseModel, field_name: str, value: Any, allow_frozen: bool
) -> None:
    """Set a field value; frozen fields are written only if allow_frozen."""
    if allow_frozen and _is_field_frozen(model, field_name):
        # Bypass Pydantic's __setattr__ which raises ValidationError
        # for frozen fields. Callers opt in explicitly, and only for
        # values that come from other already-validated models
        # (DB-fetched documents or models built via model_dump).
        object.__setattr__(model, field_name, value)
    else:
        model.__setattr__(field_name, value)


_NO_PARTNER = object()


def _named_values(value: Any) -> dict[str, Any] | None:
    """The fields of a model (and its extra fields) or of a dataclass by
    name; None for any other value."""
    if isinstance(value, BaseModel):
        return {**value.__dict__, **(value.model_extra or {})}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: getattr(value, field.name)
            for field in dataclasses.fields(value)
        }
    return None


def _holds_model(value: Any) -> bool:
    """Whether `value` is a model or a dataclass, or holds one in a tuple or
    a set (a member of a set is hashable, so it is no list or dict)."""
    if _named_values(value) is not None:
        return True
    if isinstance(value, (tuple, set, frozenset)):
        return any(_holds_model(item) for item in value)
    return False


def set_member_paths(value: Any) -> Any:
    """Where `value` holds a set that has models as members (pydantic cannot
    dump such a set: the dumps, dicts, cannot be set members). Nothing
    (None or an empty dict) when nowhere; True when `value` is such a set; else a dict in the form the
    `exclude` of `model_dump` takes: field name (or extra field name), list
    or tuple index or dict key, each with the paths below it."""
    if isinstance(value, (set, frozenset)):
        return True if _holds_model(value) else None
    named = _named_values(value)
    entries: Iterable[tuple[Any, Any]]
    if named is not None:
        entries = named.items()
    elif isinstance(value, (list, tuple)):
        entries = enumerate(value)
    elif isinstance(value, dict):
        entries = value.items()
    else:
        return None
    return {
        key: found
        for key, item in entries
        if (found := set_member_paths(item))
    }


def graft_set_members(dumped: Any, value: Any, paths: Any) -> Any:
    """`dumped` (the dump of `value` made with `paths` as its `exclude`) with
    the sets of `paths` put back as they are in `value`. The dump of a field
    that is excluded by its own setting is not there, and stays out."""
    if paths is True:
        return value
    named = _named_values(value)
    if named is not None and isinstance(dumped, dict):
        return dumped | {
            name: graft_set_members(dumped.get(name), named[name], sub)
            for name, sub in paths.items()
            if sub is True or name in dumped
        }
    if isinstance(value, (list, tuple)) and isinstance(dumped, (list, tuple)):
        rest = iter(dumped)
        return [
            item
            if paths.get(index) is True
            else graft_set_members(next(rest), item, paths[index])
            if index in paths
            else next(rest)
            for index, item in enumerate(value)
        ]
    if isinstance(value, dict) and isinstance(dumped, dict):
        return {
            key: item
            if paths.get(key) is True
            else graft_set_members(dumped[key], item, paths[key])
            if key in paths
            else dumped[key]
            for key, item in value.items()
        }
    return dumped


def _canon(dumped: Any) -> Any:
    """A hashable form of a dump: lists as tuples, dicts as tuples of items."""
    if isinstance(dumped, (list, tuple)):
        return tuple(_canon(item) for item in dumped)
    if isinstance(dumped, dict):
        return tuple((key, _canon(item)) for key, item in dumped.items())
    return dumped


def _keyed(value: Any, dumped: Any) -> Any:
    """The key of `value` made from its JSON dump `dumped`, walking both
    together so a set has no order. A value whose dump has another shape (a
    serializer changed it) is keyed by the dump."""
    named = _named_values(value)
    if named is not None and isinstance(dumped, dict):
        return (
            type(value),
            frozenset(
                (
                    name,
                    _keyed(named[name], item)
                    if name in named
                    else _canon(item),
                )
                for name, item in dumped.items()
            ),
        )
    if (
        isinstance(value, (set, frozenset))
        and isinstance(dumped, list)
        and len(value) == len(dumped)
    ):
        return frozenset(
            _keyed(item, part)
            for item, part in zip(value, dumped, strict=True)
        )
    if (
        isinstance(value, tuple)
        and isinstance(dumped, list)
        and len(value) == len(dumped)
    ):
        return tuple(
            _keyed(item, part)
            for item, part in zip(value, dumped, strict=True)
        )
    return _canon(dumped)


def _member_key(member: Any) -> Any:
    """What makes a member of a set the partner of another: what is stored
    of it (its JSON dump, so a `Field(exclude=True)` field is not part of it,
    an extra field is, and a serializer's form is what counts), with the
    order of the members of a set inside it left out. A member that holds no
    model (a number, a text, a tuple of them) is its own key."""
    if _holds_model(member):
        return _keyed(member, to_jsonable_python(member, fallback=str))
    return member


def map_paired(held: Any, new: Any, leaf: Callable[[Any, Any], Any]) -> Any:
    """`new`, with `leaf(held_value, new_value)` in place of each value that
    has a partner in `held`: list items and tuple items by position, dict
    values by key, set members by `_member_key`. Whatever has no partner
    stays as it is in `new`. The container keeps its type (a
    `defaultdict` keeps its factory, an `OrderedDict` its order); only the
    containers of `new` are rebuilt, `held` is not changed. Everything
    that is not a list, tuple, dict or set is given to `leaf`.
    """
    if isinstance(held, list) and isinstance(new, list):
        paired_list = list(new)
        for index in range(min(len(held), len(new))):
            paired_list[index] = map_paired(held[index], new[index], leaf)
        return paired_list
    if isinstance(held, dict) and isinstance(new, dict):
        paired_dict = copy.copy(new)
        for key in new:
            if key in held:
                paired_dict[key] = map_paired(held[key], new[key], leaf)
        return paired_dict
    if isinstance(held, tuple) and isinstance(new, tuple):
        items = [
            map_paired(h, n, leaf) for h, n in zip(held, new, strict=False)
        ] + list(new[len(held) :])
        # pydantic gives a plain tuple or a named tuple (built from fields)
        return tuple(items) if type(new) is tuple else type(new)(*items)
    if isinstance(held, (set, frozenset)) and isinstance(
        new, (set, frozenset)
    ):
        partners = {_member_key(member): member for member in held}
        members = []
        for member in new:
            partner = partners.get(_member_key(member), _NO_PARTNER)
            members.append(
                member
                if partner is _NO_PARTNER
                else map_paired(partner, member, leaf)
            )
        return type(new)(members)
    return leaf(held, new)


def _carry_excluded(held: Any, fresh: Any) -> Any:
    """The leaf of `map_paired` for a write: `fresh` as a copy that has the
    `Field(exclude=True)` values of `held`, also in nested values and
    models, frozen or not."""
    if isinstance(held, BaseModel) and isinstance(fresh, BaseModel):
        fresh_fields = type(fresh).model_fields
        update = {}
        for name, info in type(held).model_fields.items():
            if name not in fresh_fields:
                continue
            value = getattr(held, name)
            update[name] = (
                value
                if info.exclude
                else map_paired(value, getattr(fresh, name), _carry_excluded)
            )
        return fresh.model_copy(update=update)
    return fresh


def merge_models(
    left: BaseModel,
    right: BaseModel,
    *,
    allow_frozen: bool = False,
    keep_excluded: bool = False,
    keep_hidden: bool = False,
) -> None:
    """
    Merge two models
    :param left: left model
    :param right: right model
    :param allow_frozen: overwrite frozen fields instead of raising. Only
        pass True when right is a validated, trusted model.
    :param keep_excluded: leave a `Field(exclude=True)` field of left as it
        is, also inside a nested model, a list item, a dict value or a frozen
        model that is replaced as a whole (a write does not store it, so the
        model that comes back has only its default). The two hidden fields
        of a document (the revision and the soft delete mark) are not
        meant: they are read from the row.
    :return: None
    """
    from beanie._odm.fields import BackLink, Link

    excluded = (
        {
            name
            for name, info in type(left).model_fields.items()
            if info.exclude and (keep_hidden or name not in HIDDEN_FIELDS)
        }
        if keep_excluded
        else set()
    )

    # Use BaseModel.__iter__ to bypass custom __iter__ overrides
    # (e.g. RootModel subclasses that yield non-tuple values).
    for k, right_value in BaseModel.__iter__(right):
        if k in excluded:
            continue
        current_value = getattr(left, k, None)
        if isinstance(right_value, BaseModel) and isinstance(
            current_value, BaseModel
        ):
            if type(current_value) is not type(
                right_value
            ) or current_value.model_config.get("frozen"):
                if keep_excluded:
                    right_value = map_paired(
                        current_value, right_value, _carry_excluded
                    )
                _safe_setattr(left, k, right_value, allow_frozen)
            else:
                merge_models(
                    current_value,
                    right_value,
                    allow_frozen=allow_frozen,
                    keep_excluded=keep_excluded,
                    keep_hidden=keep_hidden,
                )
            continue
        if isinstance(right_value, list):
            if any(isinstance(i, (Link, BackLink)) for i in right_value):
                continue
            if (
                keep_hidden
                and isinstance(current_value, list)
                and len(current_value) == len(right_value)
                and all(
                    isinstance(cur, BaseModel)
                    and type(cur) is type(new)
                    and not cur.model_config.get("frozen")
                    for cur, new in zip(
                        current_value, right_value, strict=True
                    )
                )
            ):
                for cur, new in zip(current_value, right_value, strict=True):
                    merge_models(
                        cur,
                        new,
                        allow_frozen=allow_frozen,
                        keep_excluded=keep_excluded,
                        keep_hidden=keep_hidden,
                    )
                continue
        elif isinstance(right_value, (Link, BackLink)):
            continue
        if keep_excluded:
            right_value = map_paired(
                current_value, right_value, _carry_excluded
            )
        _safe_setattr(left, k, right_value, allow_frozen)


def save_state(item: Any) -> None:
    model = type(item)
    if (
        hasattr(model, "beanie_model")
        and model.beanie_model.model_type is ModelType.Document
    ):
        item.beanie_state._record()


@dataclass(slots=True)
class _ParsePlan:
    """What parse_obj has to do for one class, decided once.

    Built lazily on the first parse of an initialised class and stored in the
    the table `_plans`; `init_beanie` resets it. `kind` is
    one of the module constants below, `tracks` says whether a loaded row
    needs a state snapshot (state management on).
    """

    kind: int
    tracks: bool


_PLAIN = 0
_INHERITED = 2
_NOT_INITIALISED = 3

# A model that is not a Beanie document (a projection, a plain BaseModel):
# nothing to dispatch on, nothing to snapshot. Shared, never stored.
_FOREIGN_PLAN = _ParsePlan(_PLAIN, False)
# A Beanie class that has not been initialised yet: not cached, so the
# error it raises later is the one it always raised.
_UNINITIALISED_PLAN = _ParsePlan(_NOT_INITIALISED, False)


# The parse plan of each class
_plans: ClassCache[_ParsePlan] = ClassCache()


def _make_plan(model: Any) -> _ParsePlan:
    if not hasattr(model, "beanie_model"):
        return _FOREIGN_PLAN
    model_type = model.beanie_model.model_type
    if binding.settings_of(model) is None:
        return _UNINITIALISED_PLAN
    kind = (
        _INHERITED
        if model_type is ModelType.Document and binding.family_of(model).inited
        else _PLAIN
    )
    tracks = (
        model_type is ModelType.Document
        and model.beanie_model.use_state_management
    )
    plan = _ParsePlan(kind, tracks)
    _plans.put(model, plan)
    return plan


def reset_parse_plan(model: Any) -> None:
    """Forget the stored plan of `model` (called when its settings change)."""
    _plans.forget(model)
    reset_raw_decoder(model)
    reset_stored_walk(model)


def _object_class_name(data: Any) -> Any:
    """The class value of a data object (not a dict). It is the class id the
    registry of binding keeps for the object's class, whatever `class_key` is
    set to: that setting only names the key of the stored row."""
    return binding.family_of(type(data)).class_id


def _hashable(value: Any) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _class_key(target: Any) -> str:
    return str(target.beanie_model.settings.class_key)


def _class_value(target: Any, data: Any) -> Any:
    """The class value of a stored row or of a data object, or None when the
    row has none. A value that cannot be a key (a list, a dict) is a data
    problem: it names no class, so it is refused with the usual error."""
    if isinstance(data, dict):
        value = data.get(_class_key(target))
    else:
        value = _object_class_name(data)
    if not _hashable(value):
        raise UnknownClassValueError(
            _unknown_value_text(target, value, "the family"),
            hint="The class value of the row must be one class name (a string), not a list or a dict: fix or migrate the row.",
            field=_class_key(target),
        )
    return value


def _unknown_value_text(target: Any, class_value: Any, what: str) -> str:
    """The message for a row whose class value has no class."""
    settings = target.beanie_model.settings
    return (
        f"a row of {target.__name__} (collection {settings.name!r}) has the "
        f"class value {class_value!r} in {settings.class_key!r}, and {what} "
        f"has no class with that value. This is a data problem: restore the "
        f"class, or migrate the rows to a class value that exists."
    )


def _family_knows(target: Any, class_value: Any) -> bool:
    """Whether a class of the whole family (not only below `target`) has
    this class value."""
    family = binding.family_of(binding.root_of(target))
    return class_value == family.class_id or class_value in family.children


def _problems(error: ValidationError) -> list[tuple[str, str]]:
    """The path (dotted, empty for the row itself) and the kind of each
    error of pydantic. No value, no `input`, no `ctx`."""
    return [
        (".".join(str(part) for part in item["loc"]), item["type"])
        for item in error.errors(
            include_url=False, include_context=False, include_input=False
        )
    ]


def _stored_text(target: Any, data: Any, error: ValidationError) -> str:
    """The message of StoredDataError: where the row is and which fields are
    wrong, from the paths and the kinds of the errors only. No value of the
    row (and no `input`, no `ctx`) goes into it, so a Sensitive field is safe."""
    settings = (
        binding.settings_of(target)
        if hasattr(target, "beanie_model")
        else None
    )
    where = f"a stored row of {target.__name__}"
    if settings is not None:
        where += f" (collection {settings.name!r}"
        if isinstance(data, dict) and "_id" in data:
            where += f", _id {data['_id']!r}"
        where += ")"
    problems = [
        f"{path or 'the row'} ({kind})" for path, kind in _problems(error)
    ]
    shown = ", ".join(problems[:10])
    if len(problems) > 10:
        shown += f" and {len(problems) - 10} more"
    return f"{where} does not fit the model: {shown}."


def scrub_validation_error(error: ValidationError) -> ValidationError:
    """Rebuild a Pydantic `ValidationError` without raw row inputs.

    Preserves `title`, `type`, `loc`, and `msg` for every line error while
    replacing `input` with `MASK` and setting `hide_input=True` so stored
    values and `Sensitive` secrets never leak through `__cause__`, `errors()`,
    `json()`, or formatted tracebacks.
    """
    line_errors = [
        InitErrorDetails(
            type=PydanticCustomError(
                cast(LiteralString, item["type"]),
                "{message}",
                {"message": item["msg"]},
            ),
            loc=item["loc"],
            input=MASK,
        )
        for item in error.errors(
            include_url=False,
            include_context=False,
            include_input=False,
        )
    ]
    return ValidationError.from_exception_data(
        error.title,
        line_errors,
        hide_input=True,
    )


def _validated(target: Any, data: Any) -> Any:
    """`validate_stored`, with the error of pydantic on a stored row turned
    into StoredDataError (a scrubbed ValidationError stays as the cause)."""
    try:
        return validate_stored(target, data)
    except ValidationError as error:
        first_path = _problems(error)[0][0]
        stored_error = with_place(
            StoredDataError(
                _stored_text(target, data, error),
                hint="Fix the row in the database, or migrate the data to the "
                "model. The values are left out of this text on purpose.",
            ),
            model=target if hasattr(target, "beanie_model") else None,
            document_id=data.get("_id") if isinstance(data, dict) else None,
            field=first_path or None,
        )
        scrubbed = scrub_validation_error(error)
    raise stored_error from scrubbed


def parse_obj(
    model: type[BaseModel] | type["Document"],
    data: Any,
    track: bool = True,
) -> BaseModel:
    """Build `model` from `data`. With `track=False` the state snapshot of a
    state-managed document is not taken, for a caller that only reads the
    result and throws it away. A row that does not fit the model raises
    StoredDataError."""
    return _parse(model, data, track, _validated, True)


def _validate_user_input(target: Any, data: Any) -> Any:
    """Validate user input without `STORED_CONTEXT` so nested links stay user
    input too."""
    return target.model_validate(data)


def parse_input(
    model: type[BaseModel] | type["Document"], data: Any
) -> BaseModel:
    """`parse_obj` for data that is user input and not a stored row (the
    validator of a link): a bad value raises `pydantic.ValidationError`, which
    the validator that called us reports at the field. No baseline snapshot is
    recorded and the lifecycle stays NEW/BUILT."""
    return _parse(model, data, False, _validate_user_input, None)


def _parse(
    model: type[BaseModel] | type["Document"],
    data: Any,
    track: bool,
    validate: Callable[[Any, Any], Any],
    loaded: bool | None,
) -> BaseModel:
    result = _parse_row(model, data, track, validate, loaded)
    if loaded:
        from beanie.documents import Document

        if isinstance(result, Document):
            mark_loaded(result)
    return result


def check_known_class_value(target: Any, data: Any) -> Any:
    """Return the class value of `data` for `target`, raising
    `UnknownClassValueError` when the value is unhashable or unknown to the
    class family."""
    class_name = _class_value(target, data)
    if class_name is not None and not _family_knows(target, class_name):
        raise UnknownClassValueError(
            _unknown_value_text(target, class_name, "the family"),
            hint="Store only the class names that the family declares, or add the class to document_models.",
            field=_class_key(target),
        )
    return class_name


def _named_class(target: Any, data: Any) -> Any:
    """The class a row names below `target`, or `target` itself when the row
    names none or names `target`. An unknown class value raises
    `UnknownClassValueError`."""
    class_name = check_known_class_value(target, data)
    child = (
        binding.family_of(target).children.get(class_name)
        if isinstance(class_name, str)
        else None
    )
    return target if child is None else child


def class_of_row(target: Any, data: Any) -> Any:
    """The class that a document of the collection of `target` belongs to,
    by the class value it holds: the one rule of the family, for a read, a
    write of the access layer and the panel. A class with no family is its
    own class."""
    plan = _plans.get(target)
    if plan is None:
        plan = _make_plan(target)
    return _named_class(target, data) if plan.kind == _INHERITED else target


def class_key_of(target: Any) -> str | None:
    """The stored field that names the class of a document of `target`, or
    None when `target` has no class family."""
    plan = _plans.get(target)
    if plan is None:
        plan = _make_plan(target)
    return _class_key(target) if plan.kind == _INHERITED else None


def _parse_row(
    model: type[BaseModel] | type["Document"],
    data: Any,
    track: bool,
    validate: Callable[[Any, Any], Any],
    loaded: bool | None,
) -> BaseModel:
    target: Any = model
    plan = _plans.get(target)
    if plan is None:
        plan = _make_plan(target)
    kind = plan.kind

    if kind == _PLAIN:
        result = validate(target, data)
        if track and plan.tracks:
            result.beanie_state._record()
        return result

    if kind == _INHERITED:
        child = _named_class(target, data)
        if child is not target:
            return _parse_row(child, data, track, validate, loaded)
        result = validate(target, data)
        if track and plan.tracks:
            result.beanie_state._record()
        return result

    # Not initialised: validate (which raises the usual error) and snapshot
    # exactly as before.
    result = validate(target, data)
    if track:
        save_state(result)
    return result
