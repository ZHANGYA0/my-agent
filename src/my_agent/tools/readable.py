"""Complete, dependency-free readable HTML projection for web tool results.

The preview is only an aid to navigation. Callers keep the original HTML in the
tool result, so extraction never becomes an irreversible substitute for source.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

from my_agent.tools.html_text import render_html

_SPACE = re.compile(r"[\t\r\f\v ]+")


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
        if self.group_title is None and "facet-group" in classes and attributes.get("data-title"):
            self.group_title = str(attributes["data-title"]).strip()
            self.group_depth = self.depth
            self.groups.append((self.group_title, []))
            return
        if self.group_title is None or tag != "a" or not self.groups:
            return
        title = attributes.get("data-title")
        if not title:
            return
        count = attributes.get("data-count")
        self.groups[-1][1].append((str(title).strip(), count))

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
    """Collect all top-level table rows/cells that a flat projection would lose."""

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
            if self.table_depth == 1:
                self.rows = []
            return
        if self.table_depth != 1 or self.rows is None:
            return
        if tag == "tr":
            self.row = []
        elif tag in {"th", "td"} and self.row is not None:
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
                self.row.append(value)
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


def html_filter_summary(raw_html: str, *, max_chars: int | None = None) -> str:
    """Return compact visible filter groups before long result lists consume the preview."""

    parser = _FacetParser()
    parser.feed(raw_html)
    parser.close()
    lines: list[str] = []
    for title, values in parser.groups:
        if not values:
            continue
        choices = "; ".join(f"{value} ({count})" if count else value for value, count in values)
        lines.append(f"- {title}: {choices}")
    if not lines:
        return ""
    return ("## Available filters\n" + "\n".join(lines))[:max_chars]


def html_table_summary(raw_html: str, *, max_chars: int | None = None) -> str:
    """Return all rows/cells; an optional explicit character limit is for callers only."""

    parser = _TableParser()
    parser.feed(raw_html)
    parser.close()
    sections: list[str] = []
    for table_number, rows in enumerate(parser.tables, start=1):
        rendered = [f"## Table {table_number}"]
        rendered.extend(
            f"Row {row_number}: " + " | ".join(cell.replace("|", "\\|") for cell in row)
            for row_number, row in enumerate(rows, start=1)
        )
        sections.append("\n".join(rendered))
    return "\n\n".join(sections)[:max_chars]


def html_preview(raw_html: str, base_url: str, *, max_chars: int | None = None) -> tuple[str, bool]:
    """Return complete readable text by default; context delivery owns automatic limits."""

    return render_html(raw_html, base_url, max_chars)
