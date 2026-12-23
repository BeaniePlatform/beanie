import pytest
from pydantic import ConfigDict

from beanie import Document
from beanie._odm.utils.projection import get_projection

pytestmark = pytest.mark.unit


class PlainArticle(Document):
    title: str
    views: int = 0


class ProjectedArticle(Document):
    title: str
    body: str

    class Settings:
        projection = {"title": 1}


class FlexibleArticle(Document):
    model_config = ConfigDict(extra="allow")

    title: str


def test_get_projection_handles_plain_custom_and_extra_allow_models() -> None:
    plain_projection = get_projection(PlainArticle)
    expected_plain = {
        field.alias or name: 1
        for name, field in PlainArticle.model_fields.items()
    }
    assert plain_projection == expected_plain
    assert plain_projection is not None
    assert plain_projection["_id"] == 1
    assert plain_projection["title"] == 1
    assert plain_projection["views"] == 1

    assert get_projection(ProjectedArticle) == {"title": 1}
    assert get_projection(FlexibleArticle) is None
