"""Lightweight HTML accessibility scanner for rendered admin pages (helpers only, never models)."""

from __future__ import annotations

from collections.abc import Iterator
from html.parser import HTMLParser

CONTROLS = frozenset({"input", "select", "textarea"})
NO_LABEL_NEEDED = frozenset({"hidden", "submit", "button", "reset", "image"})
VOID = frozenset(
    {"input", "img", "br", "hr", "meta", "link", "source", "wbr", "col"}
)


class _Node:
    def __init__(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        parent: _Node | None,
    ) -> None:
        self.tag = tag
        self.attrs: dict[str, str] = {k: v or "" for k, v in attrs}
        self.parent = parent
        self.children: list[_Node] = []
        self.text: list[str] = []

    def inner_text(self) -> str:
        parts = list(self.text)
        for child in self.children:
            parts.append(child.inner_text())
            if child.tag == "img" and child.attrs.get("alt"):
                parts.append(child.attrs["alt"])
        return " ".join(p.strip() for p in parts if p.strip())

    def walk(self) -> Iterator[_Node]:
        yield self
        for child in self.children:
            yield from child.walk()

    def has_ancestor(self, tag: str) -> bool:
        node = self.parent
        while node is not None:
            if node.tag == tag:
                return True
            node = node.parent
        return False


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", [], None)
        self.cursor = self.root

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        node = _Node(tag, attrs, self.cursor)
        self.cursor.children.append(node)
        if tag not in VOID:
            self.cursor = node

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        node = _Node(tag, attrs, self.cursor)
        self.cursor.children.append(node)

    def handle_endtag(self, tag: str) -> None:
        node: _Node | None = self.cursor
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.cursor = node.parent

    def handle_data(self, data: str) -> None:
        self.cursor.text.append(data)


def _labelled(node: _Node, label_targets: set[str]) -> bool:
    attrs = node.attrs
    if attrs.get("aria-label") or attrs.get("aria-labelledby"):
        return True
    if node.has_ancestor("label"):
        return True
    return attrs.get("id") in label_targets


def scan_a11y(html: str, *, page: bool = True) -> list[str]:
    """Return accessibility findings for a full HTML page or fragment."""
    builder = _Builder()
    builder.feed(html)
    nodes = list(builder.root.walk())
    found: list[str] = []
    if page:
        html_node = next((n for n in nodes if n.tag == "html"), None)
        if html_node is None or not html_node.attrs.get("lang"):
            found.append("the page has no lang on <html>")
        title = next((n for n in nodes if n.tag == "title"), None)
        if title is None or not title.inner_text():
            found.append("the page has no title")
        if not any(n.tag == "main" for n in nodes):
            found.append("the page has no <main> landmark")
        h1s = [n for n in nodes if n.tag == "h1"]
        if len(h1s) != 1:
            found.append(f"the page has {len(h1s)} <h1>, it needs exactly one")
        if not any(
            n.tag == "a"
            and n.attrs.get("href", "").startswith("#")
            and "skip" in n.attrs.get("class", "")
            for n in nodes
        ):
            found.append("the page has no skip link")
        last = 0
        for n in nodes:
            if n.tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                level = int(n.tag[1])
                if last and level > last + 1:
                    found.append(f"the heading <{n.tag}> skips a level")
                last = level
    ids = [n.attrs["id"] for n in nodes if n.attrs.get("id")]
    for name in sorted({i for i in ids if ids.count(i) > 1}):
        found.append(f"the id {name!r} is used more than once")
    label_targets = {
        n.attrs["for"]
        for n in nodes
        if n.tag == "label" and n.attrs.get("for")
    }
    for n in nodes:
        tag = n.tag
        if tag in CONTROLS:
            kind = n.attrs.get("type", "text")
            if tag == "input" and kind in NO_LABEL_NEEDED:
                continue
            if not _labelled(n, label_targets):
                found.append(
                    f"a <{tag} name={n.attrs.get('name')!r}> has no label"
                )
        elif tag == "button":
            if not (n.inner_text() or n.attrs.get("aria-label")):
                found.append("a <button> has no name")
        elif tag == "a" and "href" in n.attrs:
            if not (
                n.inner_text()
                or n.attrs.get("aria-label")
                or n.attrs.get("title")
            ):
                found.append(f"a link to {n.attrs['href']!r} has no name")
        elif tag == "img" and "alt" not in n.attrs:
            found.append("an <img> has no alt")
        elif tag == "svg" and n.attrs.get("role") == "img":
            if not (
                n.attrs.get("aria-label") or n.attrs.get("aria-labelledby")
            ):
                found.append("an <svg role=img> has no aria-label")
        elif (
            tag == "th" and n.has_ancestor("thead") and "scope" not in n.attrs
        ):
            found.append(f"a header cell {n.inner_text()!r} has no scope")
        elif tag == "nav" and not n.attrs.get("aria-label"):
            found.append("a <nav> has no aria-label")
        elif tag == "table" and not any(
            c.tag in ("thead", "tbody") for c in n.children
        ):
            found.append("a <table> has no thead or tbody")
        if "tabindex" in n.attrs:
            try:
                if int(n.attrs["tabindex"]) > 0:
                    found.append("a positive tabindex changes the tab order")
            except ValueError:
                found.append("a tabindex is not a number")
    return found
