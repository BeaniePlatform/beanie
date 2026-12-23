"""The check of the expressions of an update.

An update operator whose body is not a mapping (`{"$set": 5}`) is no update
the server takes, so it is refused before anything is sent. Aggregation
pipelines (lists) and operator objects are not looked at.

The merging of the changes of a before hook into an update, and the
`on_conflict` choice that went with it, are gone (decision odm-23): what an
Update action changes in the object is not written, so nothing is merged.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from beanie._odm.operators.update import BaseUpdateOperator
from beanie.exceptions import UpdateError

SET_HINT = (
    'Write the change with an operator, for example {"$set": {"name": '
    '"x"}} or Set({Model.name: "x"}).'
)


def refuse_no_change(update_args: Sequence[Any]) -> None:
    """Refuse an update that was given no change at all.

    :raises UpdateError: when `update_args` is empty
    """
    if not update_args:
        raise UpdateError(
            "update() has no change: nothing was given to write",
            hint=SET_HINT,
        )


def check_update_expressions(
    update_args: list[dict[str, Any] | Mapping[str, Any]],
) -> None:
    """Refuse an update operator whose body is not a mapping.

    ``{"$set": 5}`` is no update the server takes, and the merge would have
    to drop it silently. Aggregation pipelines (lists) and operator objects
    are not looked at.

    :raises UpdateError: for such an operator, for a key that is not an
        operator (no `$` at the start) and for an empty mapping
    """
    for arg in update_args:
        if isinstance(arg, list) and not arg:
            raise UpdateError(
                "the update is an empty pipeline, it changes nothing",
                hint=SET_HINT,
            )
        if isinstance(arg, (list, BaseUpdateOperator)):
            continue
        if not isinstance(arg, Mapping):
            raise UpdateError(
                f"Unsupported update expression type: {type(arg)!r}",
                hint="Pass a dict, an update operator such as Set({...}), or a list of pipeline stages.",
            )
        if not arg:
            raise UpdateError(
                "the update is an empty mapping, it changes nothing",
                hint=SET_HINT,
            )
        for operator_key, body in arg.items():
            if not str(operator_key).startswith("$"):
                raise UpdateError(
                    f"the key {operator_key!r} of the update is not an "
                    "update operator: an update takes operators such as "
                    "$set, not field names",
                    hint=SET_HINT,
                )
            if not isinstance(body, Mapping):
                raise UpdateError(
                    f"the body of the update operator {operator_key!r} must "
                    f"be a mapping of fields, got {type(body).__name__}",
                    hint="Give the fields as a mapping, for example "
                    f'{{{operator_key!r}: {{"field": value}}}}.',
                )
