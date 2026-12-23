from typing import TypeVar

from pydantic import BaseModel

from beanie._odm import binding
from beanie._odm.settings.config import nearest_declared_settings
from beanie._odm.utils.field_shapes import read_keys_of_field, stored_key

ProjectionModelType = TypeVar("ProjectionModelType", bound=BaseModel)


def get_projection(
    model: type[ProjectionModelType],
) -> dict[str, int] | None:
    """
    The fields a read asks the server for when it builds `model`: `None`
    for no projection, else a dict of stored field names. A class can name
    its own in `Settings.projection`.
    """
    if binding.family_of(model).inited:
        # A read of a class family gives the classes of all its members.
        return None
    declared = nearest_declared_settings(model)
    if "projection" in declared:
        projection = declared["projection"]
        return None if projection is None else dict(projection)
    if model.model_config.get("extra") == "allow":
        return None
    # a document class is stored under the alias; a model that only reads
    # rows (a projection model, a view) reads the key of its validation alias
    from beanie.documents import Document

    is_document = issubclass(model, Document)
    config = model.model_config
    by_name = bool(
        config.get("populate_by_name") or config.get("validate_by_name")
    )
    return {
        key: 1
        for name, field in model.model_fields.items()
        for key in (
            [stored_key(name, field.alias)]
            if is_document
            else read_keys_of_field(name, field, by_name)
        )
    }
