from typing import Any

from beanie._odm.interfaces.getters import GettersModelInterface
from beanie._odm.settings.base import ItemSettings


class ViewSettings(ItemSettings):
    """
    Settings of a view: a read-only collection that MongoDB computes from
    another collection or model by running an aggregation pipeline.
    """

    # The collection name or the model the view is built over
    source: str | type[GettersModelInterface]
    # The aggregation pipeline that defines the view
    pipeline: list[dict[str, Any]]
