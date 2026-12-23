"""The admin server page says that the last way in of the last administrator
cannot be revoked, with the words of the refusal."""

from beanie.platform.access._accounts import LAST_WAY_IN
from tests.support.process import REPOSITORY


def test_the_admin_server_page_names_the_refusal() -> None:
    text = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert LAST_WAY_IN in text
