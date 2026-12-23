"""The labels that mark a field of a projection model as the place of a score
(`json_schema_extra={label: True}`). One home for the writer (the fields
`VectorSearchScore()`, `SearchScore()`, `RankFusionScore()`,
`RankFusionDetails()`) and the reader (the score stage of a search query)."""

RANK_FUSION_SCORE = "rank_fusion_score"
RANK_FUSION_DETAILS = "rank_fusion_details"
VECTOR_SEARCH_SCORE = "vector_search_score"
SEARCH_SCORE = "search_score"
