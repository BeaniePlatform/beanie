"""BEANI-2328, row 980 (decision A of Roman): the direct notebook image is not
part of 3.0. docs/batteries/admin-notebook-container.md says nothing of
`images/notebook-direct`, its build script or a pinned `RUST_TOOLCHAIN`; the
repository has the kernel and the server images only, and the page describes
those. The image may come back when it is built."""

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
DOCS = ROOT / "docs"
CONTAINER = DOCS / "batteries" / "admin-notebook-container.md"
GONE = (
    "images/notebook-direct",
    "notebook-direct/build.py",
    "RUST_TOOLCHAIN",
    "beanie-notebook-direct",
)


def test_the_container_page_does_not_name_the_direct_image():
    text = CONTAINER.read_text("utf-8")
    assert [word for word in GONE if word in text] == []


def test_no_page_names_the_direct_image_or_its_build():
    offenders = {
        str(page.relative_to(DOCS)): [
            word for word in GONE if word in page.read_text("utf-8")
        ]
        for page in sorted(DOCS.rglob("*.md"))
        if page.name != "changelog.md"
    }
    assert {name: words for name, words in offenders.items() if words} == {}


def test_the_examples_of_the_runner_use_an_image_name_that_exists():
    """The image of the examples is the one that the rest of the notebook pages
    use (`beanie-notebook`), not the removed direct one."""
    text = CONTAINER.read_text("utf-8")
    assert (
        "--image default=registry.example.com/beanie-notebook@sha256:" in text
    )
    assert (
        'image = ["default=registry.example.com/beanie-notebook@sha256:'
        in text
    )
