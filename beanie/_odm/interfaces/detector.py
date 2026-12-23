from typing import TYPE_CHECKING, Any, ClassVar

from beanie._deprecation import warn_member
from beanie._odm.enums import ModelType

if TYPE_CHECKING:
    from beanie._odm.namespaces import NameGroup


class DetectionModelInterface:
    # the group that holds the work of the flat names below
    beanie_model: "ClassVar[NameGroup[Any]]"

    @classmethod
    def get_model_type(cls) -> ModelType:
        warn_member("Model.get_model_type()")
        return cls.beanie_model.model_type
