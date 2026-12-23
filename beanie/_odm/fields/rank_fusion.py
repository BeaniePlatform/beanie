from typing import Any

from pydantic import Field

from beanie._odm.fields.score_markers import (
    RANK_FUSION_DETAILS,
    RANK_FUSION_SCORE,
)


def RankFusionScore(default: float = 0.0) -> Any:
    """
    Sentinel default for a projection-model field that should be populated
    with the fused score (`{"$meta": "score"}`) after a `rank_fusion()`
    call, e.g.:

    ```python
    class ProductResult(Product):
        score: float = RankFusionScore()
    ```
    """
    return Field(default=default, json_schema_extra={RANK_FUSION_SCORE: True})


def RankFusionDetails(default: Any = None) -> Any:
    """
    Sentinel default for a projection-model field that should be populated
    with how each pipeline contributed to the fused score
    (`{"$meta": "scoreDetails"}`) after a `rank_fusion()` call. Having such
    a field turns `scoreDetails` on for the query.

    ```python
    class ProductResult(Product):
        details: dict[str, Any] | None = RankFusionDetails()
    ```
    """
    return Field(
        default=default, json_schema_extra={RANK_FUSION_DETAILS: True}
    )
