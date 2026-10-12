"""Small, dependency-free HTML preview for large web tool results.

The preview is only an aid to navigation. Callers keep the original HTML in the
tool result, so extraction never becomes an irreversible substitute for source.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

from my_agent.tools.network import validate_http_url

_SKIP = frozenset({"script", "style", "noscript", "template", "nav", "footer"})
_BLOCK = frozenset({
    "article", "br", "dd", "div", "dt", "h1", "h2", "h3", "h4", "h5", "h6",
    "li", "main", "p", "section", "svg", "table", "td", "th", "text", "tr",
})
_HEADINGS = {f"h{level}": level for level in range(1, 7)}
_SPACE = re.compile(r"[\t\r\f\v ]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_MAX_NAVIGATION_LINKS = 40
_MAX_FACET_GROUPS = 20
_MAX_FACET_VALUES = 10
_MAX_TABLES = 5
_MAX_TABLE_ROWS = 25
_MAX_TABLE_CELLS = 12
_MAX_IMAGE_LINKS = 40


class _ReadableParser(HTMLParser):
    def __init__(self, base_url: str, limit: int) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.limit = limit
        self.parts: list[str] = []
        self.length = 0
        self.skipped: list[str] = []
        self.link: str | None = None
        self.description = ""
        self.title = ""
        self.in_title = False
        self.truncated = False
        self.image_links = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag in _SKIP:
            self.skipped.append(tag)
            return
        if self.skipped:
            return
        if tag == "title":
            self.in_title = True
        if tag == "meta" and (attributes.get("name") or "").lower() == "description":
            self.description = attributes.get("content") or ""
        if tag == "a" and self.link is None:
            href = attributes.get("href")
            if href:
                candidate = urljoin(self.base_url, href)
                try:
                    validate_http_url(candidate)
                except ValueError:
                    pass
                else:
                    self.link = candidate[:400]
        if tag == "img":
            self._image(attributes)
        if tag in _HEADINGS:
            self._append("\n")
            self._append("#" * _HEADINGS[tag] + " ")
        elif tag == "li":
            self._append("\n")
            self._append("- ")
        elif tag in _BLOCK:
            self._append("\n")

    def _image(self, attributes: dict[str, str | None]) -> None:
        """Keep a bounded route to the pixels beside their surrounding text."""

        if attributes.get("role") == "presentation" or attributes.get("aria-hidden") == "true":
            return
        # Lazy-loaded images often have only a transparent placeholder in src.
        # Prefer the declared resource; downloads still use the normal network policy.
        candidates = [attributes.get(key) for key in ("data-original", "data-src", "src")]
        source = None
        for raw in candidates:
            if not raw or raw.startswith(("data:", "blob:")):
                continue
            candidate = urljoin(self.base_url, raw)
            try:
                validate_http_url(candidate)
            except ValueError:
                continue
            source = candidate
            break
        if source is None:
            return
        if self.image_links >= _MAX_IMAGE_LINKS or len(source) > 4_096:
            self.truncated = True
            return
        label = _SPACE.sub(" ", attributes.get("alt") or attributes.get("title") or "image")
        entry = f"\n[Image: {label[:160]}] <{source}>\n"
        if self.length + len(entry) > self.limit:
            self.truncated = True
            return
        self.image_links += 1
        self._append(entry)

    def handle_endtag(self, tag: str) -> None:
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.link is not None:
            self._append(f" <{self.link}>")
            self.link = None
        if tag in _BLOCK:
            self._append("\n")

    def handle_data(self, data: str) -> None:
        if self.skipped:
            return
        if self.in_title:
            self.title += data
        normalized = re.sub(r"\s+", " ", data)
        if normalized.strip():
            self._append(normalized)

    def _append(self, value: str) -> None:
        if value == "\n" and (not self.parts or self.parts[-1].endswith("\n")):
            return
        if self.length >= self.limit:
            if value.strip():
                self.truncated = True
            return
        portion = value[: self.limit - self.length]
        self.parts.append(portion)
        self.length += len(portion)
        if len(portion) < len(value):
            self.truncated = True


class _NavigationParser(HTMLParser):
    """Collect a small link map from nav elements without putting menu noise first."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.nav_depth = 0
        self.href: str | None = None
        self.label_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._seen: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "nav":
            self.nav_depth += 1
            return
        if self.nav_depth == 0 or tag != "a" or self.href is not None:
            return
        href = dict(attrs).get("href")
        if not href:
            return
        candidate = urljoin(self.base_url, href)
        try:
            validate_http_url(candidate)
        except ValueError:
            return
        self.href = candidate[:400]
        self.label_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.href is not None:
            label = _SPACE.sub(" ", " ".join(self.label_parts)).strip() or self.href
            if self.href not in self._seen and len(self.links) < _MAX_NAVIGATION_LINKS:
                self.links.append((label[:160], self.href))
                self._seen.add(self.href)
            self.href = None
            self.label_parts = []
        if tag == "nav" and self.nav_depth:
            self.nav_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.nav_depth and self.href is not None and data.strip():
            self.label_parts.append(data)


class _FacetParser(HTMLParser):
    """Extract compact filter choices from common faceted-search markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.group_depth: int | None = None
        self.group_title: str | None = None
        self.groups: list[tuple[str, list[tuple[str, str | None]]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.depth += 1
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if (
            self.group_title is None
            and "facet-group" in classes
            and attributes.get("data-title")
            and len(self.groups) < _MAX_FACET_GROUPS
        ):
            self.group_title = str(attributes["data-title"]).strip()[:160]
            self.group_depth = self.depth
            self.groups.append((self.group_title, []))
            return
        if self.group_title is None or tag != "a" or not self.groups:
            return
        title = attributes.get("data-title")
        if not title or len(self.groups[-1][1]) >= _MAX_FACET_VALUES:
            return
        count = attributes.get("data-count")
        self.groups[-1][1].append((str(title).strip()[:160], count))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        del tag
        if self.group_depth == self.depth:
            self.group_depth = None
            self.group_title = None
        self.depth = max(0, self.depth - 1)


class _TableParser(HTMLParser):
    """Collect bounded row/cell structure that a flat text preview would lose."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_depth = 0
        self.tables: list[list[list[str]]] = []
        self.rows: list[list[str]] | None = None
        self.row: list[str] | None = None
        self.cell_parts: list[str] | None = None
        self.skipped: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag in {"script", "style", "noscript", "template"}:
            self.skipped.append(tag)
            return
        if self.skipped:
            return
        if tag == "table":
            self.table_depth += 1
            if self.table_depth == 1 and len(self.tables) < _MAX_TABLES:
                self.rows = []
            return
        if self.table_depth != 1 or self.rows is None:
            return
        if tag == "tr" and len(self.rows) < _MAX_TABLE_ROWS:
            self.row = []
        elif tag in {"th", "td"} and self.row is not None:
            if len(self.row) < _MAX_TABLE_CELLS:
                self.cell_parts = []
        elif tag == "br" and self.cell_parts is not None:
            self.cell_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if self.table_depth == 1 and self.rows is not None:
            if tag in {"th", "td"} and self.cell_parts is not None and self.row is not None:
                value = _SPACE.sub(" ", "".join(self.cell_parts)).strip()
                self.row.append(value[:300])
                self.cell_parts = None
            elif tag == "tr" and self.row is not None:
                if any(cell for cell in self.row):
                    self.rows.append(self.row)
                self.row = None
        if tag == "table" and self.table_depth:
            if self.table_depth == 1 and self.rows is not None:
                if self.rows:
                    self.tables.append(self.rows)
                self.rows = None
                self.row = None
                self.cell_parts = None
            self.table_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self.skipped and self.cell_parts is not None and data.strip():
            self.cell_parts.append(data)


def html_filter_summary(raw_html: str, *, max_chars: int = 4_000) -> str:
    """Return compact visible filter groups before long result lists consume the preview."""

    parser = _FacetParser()
    parser.feed(raw_html)
    parser.close()
    lines: list[str] = []
    for title, values in parser.groups:
        if not values:
            continue
        choices = "; ".join(
            f"{value} ({count})" if count else value for value, count in values
        )
        lines.append(f"- {title}: {choices}")
    if not lines:
        return ""
    return ("## Available filters\n" + "\n".join(lines))[:max_chars]


def html_table_summary(raw_html: str, *, max_chars: int = 6_000) -> str:
    """Return a bounded row-preserving view of ordinary HTML tables."""

    parser = _TableParser()
    parser.feed(raw_html)
    parser.close()
    sections: list[str] = []
    for table_number, rows in enumerate(parser.tables, start=1):
        rendered = [f"## Table {table_number}"]
        rendered.extend(
            f"Row {row_number}: "
            + " | ".join(cell.replace("|", "\\|") for cell in row)
            for row_number, row in enumerate(rows, start=1)
        )
        sections.append("\n".join(rendered))
    return "\n\n".join(sections)[:max_chars]


def html_preview(raw_html: str, base_url: str, *, max_chars: int = 16_000) -> tuple[str, bool]:
    """Return a bounded visible-text preview and whether visible text was omitted."""

    parser = _ReadableParser(base_url, max_chars)
    parser.feed(raw_html)
    parser.close()
    navigation = _NavigationParser(base_url)
    navigation.feed(raw_html)
    navigation.close()
    tables = html_table_summary(raw_html, max_chars=min(6_000, max_chars // 2))
    prefix = "\n".join(
        part for part in (parser.title.strip(), parser.description.strip()) if part
    )
    body = _BLANK_LINES.sub("\n\n", _SPACE.sub(" ", "".join(parser.parts))).strip()
    navigation_text = ""
    if navigation.links:
        navigation_text = "## Navigation\n" + "\n".join(
            f"- {label} <{href}>" for label, href in navigation.links
        )
    text = "\n\n".join(part for part in (prefix, tables, body, navigation_text) if part)
    navigation_omitted = len(navigation.links) >= _MAX_NAVIGATION_LINKS
    return text[:max_chars], parser.truncated or navigation_omitted or len(text) > max_chars
