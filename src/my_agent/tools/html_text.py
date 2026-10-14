"""Deterministic HTML-to-text rendering; no summary or context-delivery policy."""

from __future__ import annotations

import re
from collections.abc import Generator
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from my_agent.tools.network import validate_http_url

_VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_SKIP = frozenset({"script", "style", "template"})
_BLOCK = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "dd",
        "details",
        "dialog",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "header",
        "hgroup",
        "main",
        "nav",
        "ol",
        "p",
        "section",
        "summary",
        "ul",
        "svg",
        "text",
    }
)
_SPACE = re.compile(r"\s+")
_INLINE_SEMANTIC = frozenset({"sup", "sub", "del", "s", "ins"})


@dataclass
class Element:
    tag: str
    attrs: dict[str, str | None] = field(default_factory=lambda: dict[str, str | None]())
    children: list[Element | str] = field(default_factory=lambda: list[Element | str]())


@dataclass
class RenderRequest:
    node: Element | str
    cell: bool = False
    semantic: bool = False


RenderSteps = Generator[RenderRequest, str, str]


class Document(HTMLParser):
    """Small tree with common optional-end-tag handling, not a browser layout engine."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("document")
        self.stack = [self.root]

    def _close_optional(self, tags: set[str], boundaries: set[str]) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag in tags:
                del self.stack[index:]
                return
            if self.stack[index].tag in boundaries:
                return

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"td", "th"}:
            self._close_optional({"td", "th"}, {"tr", "table"})
        elif tag == "tr":
            self._close_optional({"tr"}, {"table"})
        elif tag == "option":
            self._close_optional({"option"}, {"select", "datalist"})
        elif tag == "li":
            self._close_optional({"li"}, {"ul", "ol"})
        elif tag in {"dt", "dd"}:
            self._close_optional({"dt", "dd"}, {"dl"})
        elif tag in {"thead", "tbody", "tfoot"}:
            self._close_optional({"thead", "tbody", "tfoot"}, {"table"})
        if tag in _BLOCK or tag in {"table", "pre", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._close_optional({"p"}, {"table", "td", "th", "document"})
        node = Element(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def walk(node: Element) -> list[Element]:
    """Iterative traversal avoids recursion through deeply nested page wrappers."""
    result: list[Element] = []
    pending = [node]
    while pending:
        current = pending.pop()
        result.append(current)
        if current.tag not in _SKIP:
            pending.extend(
                child for child in reversed(current.children) if isinstance(child, Element)
            )
    return result


def text_content(node: Element) -> str:
    parts: list[str] = []
    pending: list[Element | str] = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            parts.append(current)
        elif current.tag not in _SKIP:
            pending.extend(reversed(current.children))
    return "".join(parts)


class Renderer:
    def __init__(self, root: Element, page_url: str, raw_html: str) -> None:
        self.root = root
        self.base_url = page_url
        self.nodes = walk(root)
        for node in self.nodes:
            if node.tag == "base" and node.attrs.get("href"):
                candidate = self.url(str(node.attrs["href"]))
                if candidate and urlsplit(candidate).scheme in {"http", "https"}:
                    self.base_url = candidate
                    break
        self.table_number = 0
        self.ordered_items = {
            id(child)
            for node in self.nodes
            if node.tag == "ol"
            for child in node.children
            if isinstance(child, Element) and child.tag == "li"
        }
        self.links: dict[str, str] = {}
        self.protected: dict[str, str] = {}
        self.marker = "\ufdd0pre"
        while self.marker in raw_html:
            self.marker += "_"

    def url(self, href: str) -> str | None:
        try:
            candidate = urljoin(self.base_url, href)
            if urlsplit(candidate).scheme in {"mailto", "tel"}:
                return candidate
            validate_http_url(candidate)
        except (ValueError, PermissionError):
            return None
        return candidate

    def protect(self, text: str) -> str:
        marker = f"{self.marker}{len(self.protected)}\ufdd1"
        self.protected[marker] = text
        return marker

    @staticmethod
    def clean(text: str) -> str:
        # Preformatted fragments are protected before this normalization.
        lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
        return re.sub(r"\n{2,}", "\n", "\n".join(lines)).strip()

    def children(self, node: Element, *, cell: bool = False, semantic: bool = False) -> RenderSteps:
        parts: list[str] = []
        previous: Element | str | None = None
        for child in node.children:
            if (
                isinstance(previous, Element)
                and previous.tag == "a"
                and isinstance(child, Element)
                and child.tag == "a"
            ):
                parts.append(" ")
            parts.append((yield RenderRequest(child, cell=cell, semantic=semantic)))
            previous = child
        return "".join(parts)

    def link(self, label: str, href: str | None, *, reference: bool) -> str:
        if href is None:
            return label
        url = self.url(href)
        if not url:
            return label
        if label.strip() == url:
            return label
        if reference:
            if url not in self.links:
                self.links[url] = f"L{len(self.links) + 1}"
            return f"[{label.strip()}][{self.links[url]}]"
        return f"{label.rstrip()} <{url}>"

    def select(self, node: Element) -> RenderSteps:
        name = node.attrs.get("aria-label") or node.attrs.get("name") or node.attrs.get("id")
        flags = "; disabled" if "disabled" in node.attrs else ""
        if "multiple" in node.attrs:
            flags += "; multiple"
        options = [child for child in walk(node) if child.tag == "option"]
        groups = [group for group in walk(node) if group.tag == "optgroup"]
        disabled_options = {
            id(child)
            for group in groups
            if "disabled" in group.attrs
            for child in walk(group)
            if child.tag == "option"
        }
        selected = [child for child in options if "selected" in child.attrs]
        if "multiple" not in node.attrs:
            selected = selected[-1:]
            if not selected and (node.attrs.get("size") or "1") == "1":
                selected = next(
                    (
                        [option]
                        for option in options
                        if "disabled" not in option.attrs and id(option) not in disabled_options
                    ),
                    list[Element](),
                )
        lines = [f"[Select{': ' + str(name) if name else ''}{flags}]"]

        pending = list(reversed(node.children))
        while pending:
            option = pending.pop()
            if isinstance(option, str):
                continue
            if option.tag == "optgroup":
                state = " [disabled]" if "disabled" in option.attrs else ""
                lines.append(f"{option.attrs.get('label') or 'optgroup'}{state}:")
                pending.extend(reversed(option.children))
                continue
            if option.tag != "option":
                continue
            label = self.clean((yield from self.children(option)))
            state = " [selected]" if any(option is value for value in selected) else ""
            if "disabled" in option.attrs:
                state += " [disabled]"
            value = option.attrs.get("value")
            if value is not None:
                # An option value is not necessarily a URL; retain its literal identity.
                state += f" [value={value}]"
            lines.append(f"- {label}{state}")

        return "\n" + "\n".join(lines) + "\n"

    def table(self, node: Element) -> RenderSteps:
        self.table_number += 1
        number = self.table_number
        table_nodes = walk(node)
        rows = [child for child in table_nodes if child.tag == "tr"]
        complex_table = any(child.tag == "table" and child is not node for child in table_nodes)
        complex_table |= any(child.tag in {"col", "colgroup"} for child in table_nodes)
        complex_table |= any(
            child.tag in {"td", "th"} and any(key in child.attrs for key in ("rowspan", "colspan"))
            for child in table_nodes
        )
        if complex_table:
            # Retain the semantic HTML for spans/nested tables rather than invent
            # a flattened rectangular grid or repeat spanning cell values.
            return f"\n## Table {number}\n" + (yield RenderRequest(node, semantic=True)) + "\n"
        lines = [f"## Table {number}"]
        row_number = 0

        if not rows:
            return "\n" + "\n".join(lines) + (yield from self.children(node)) + "\n"
        pending: list[tuple[Element | str, tuple[str, ...]]] = [
            (child, ()) for child in reversed(node.children)
        ]
        while pending:
            current, inherited = pending.pop()
            if isinstance(current, str):
                if current.strip():
                    lines.append(_SPACE.sub(" ", current).strip())
                continue
            states = tuple(dict.fromkeys((*inherited, *self.visibility(current))))
            if current.tag == "tr":
                row_number += 1
                cells = [
                    child
                    for child in current.children
                    if isinstance(child, Element) and child.tag in {"td", "th"}
                ]
                values: list[str] = []
                for child in cells:
                    value = yield RenderRequest(child, cell=child.tag == "td")
                    values.append(self.clean(value).replace("|", "\\|").replace("\n", "<br>"))
                row_text = f"Row {row_number}: " + " | ".join(values)
                lines.append(self.mark_visibility(row_text, states))
            elif current.tag == "caption":
                lines.append(self.clean((yield RenderRequest(current))))
            else:
                if current.tag not in _SKIP:
                    pending.extend((child, states) for child in reversed(current.children))
        return "\n" + "\n".join(lines) + "\n"

    def semantic_table(self, node: Element | str) -> RenderSteps:
        """Only span/nesting markup is retained; captions, links and text stay in place."""
        if isinstance(node, str):
            return escape(_SPACE.sub(" ", node))
        if node.tag in {
            "table",
            "thead",
            "tbody",
            "tfoot",
            "tr",
            "td",
            "th",
            "caption",
            "col",
            "colgroup",
        }:
            attrs = "".join(
                f' {key}="{escape(value or "", quote=True)}"'
                for key, value in node.attrs.items()
                if key
                in {
                    "rowspan",
                    "colspan",
                    "scope",
                    "headers",
                    "id",
                    "hidden",
                    "aria-hidden",
                    "style",
                    "span",
                }
            )
            content = yield from self.children(node, semantic=True)
            if node.tag == "col":
                return f"<col{attrs}>"
            newline = "\n" if node.tag in {"table", "thead", "tbody", "tfoot", "tr"} else ""
            return f"{newline}<{node.tag}{attrs}>{content}</{node.tag}>{newline}"
        if node.tag == "a":
            href = node.attrs.get("href")
            target = self.url(href) if href is not None else None
            label = yield from self.children(node, semantic=True)
            if not label.strip():
                label = escape(node.attrs.get("aria-label") or "")
            result = f'<a href="{escape(target, quote=True)}">{label}</a>' if target else label
            return self.mark_visibility(result, self.visibility(node))
        if node.tag in _SKIP:
            return ""
        if node.tag == "pre":
            return self.protect("<pre>" + escape(text_content(node)) + "</pre>")
        if node.tag in {"br", "img", "select", "input"}:
            return escape((yield RenderRequest(node)))
        return (yield from self._render_node(node, semantic_children=True))

    def render(self, node: Element | str, *, cell: bool = False) -> str:
        """Drive suspended render steps with a stack, independent of HTML depth."""
        pending = [self._render_node(node, cell=cell)]
        value: str | None = None
        while pending:
            try:
                request = next(pending[-1]) if value is None else pending[-1].send(value)
                value = None
                step = (
                    self.semantic_table(request.node)
                    if request.semantic
                    else self._render_node(request.node, cell=request.cell)
                )
                pending.append(step)
            except StopIteration as completed:
                pending.pop()
                value = str(completed.value)
        return value or ""

    @staticmethod
    def visibility(node: Element) -> tuple[str, ...]:
        attrs = node.attrs
        states: list[str] = []
        if "hidden" in attrs:
            states.append("hidden")
        if attrs.get("aria-hidden") == "true":
            states.append("aria-hidden=true")
        if re.search(
            r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b",
            attrs.get("style") or "",
            re.I,
        ):
            states.append("style=hidden")
        return tuple(states)

    @staticmethod
    def mark_visibility(text: str, states: tuple[str, ...]) -> str:
        return "[" + "; ".join(states) + "] " + text.strip() if states and text.strip() else text

    def _render_node(
        self,
        node: Element | str,
        *,
        cell: bool = False,
        semantic_children: bool = False,
    ) -> RenderSteps:
        if isinstance(node, str):
            return escape(_SPACE.sub(" ", node)) if semantic_children else _SPACE.sub(" ", node)
        tag, attrs = node.tag, node.attrs
        if tag in _SKIP or tag in {"head", "title", "meta", "base", "link"}:
            return ""
        if tag == "table":
            result = yield from self.table(node)
        elif tag == "select":
            result = yield from self.select(node)
        elif tag == "pre":
            result = "\n" + self.protect(text_content(node)) + "\n"
        elif tag == "code":
            value = text_content(node)
            fence = "`" * (1 + max((len(run) for run in re.findall(r"`+", value)), default=0))
            result = self.protect(f"{fence}{value}{fence}")
        elif tag == "a":
            label = yield from self.children(node, cell=cell)
            if not label.strip():
                label = attrs.get("aria-label") or ""
            if attrs.get("title") and attrs["title"] != self.clean(label):
                label += f" [title={attrs['title']}]"
            result = self.link(label, attrs.get("href"), reference=cell)
        elif tag == "img":
            source = next(
                (
                    self.url(str(attrs[key]))
                    for key in ("data-original", "data-src", "src")
                    if attrs.get(key) and self.url(str(attrs[key]))
                ),
                None,
            )
            label = attrs.get("alt") or attrs.get("title") or "image"
            result = f"\n[Image: {label}]" + (f" <{source}>" if source else "") + "\n"
        elif tag in {"br", "hr"}:
            result = "\n"
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            content = yield from self.children(node, cell=cell, semantic=semantic_children)
            result = f"\n{'#' * int(tag[1])} {content}\n"
        elif (
            tag in _INLINE_SEMANTIC
            or tag == "ol"
            or (tag == "li" and id(node) in self.ordered_items)
        ):
            content = yield from self.children(node, cell=cell, semantic=semantic_children)
            retained = {
                "ol": {"start", "reversed", "type"},
                "li": {"value"},
                "del": {"cite", "datetime"},
                "ins": {"cite", "datetime"},
            }.get(tag, set())
            attributes = "".join(
                f' {key}="{escape(value or "", quote=True)}"'
                for key, value in attrs.items()
                if key in retained
            )
            result = f"<{tag}{attributes}>{content}</{tag}>"
            if tag in {"ol", "li"}:
                result = f"\n{result}\n"
        elif tag == "li":
            content = yield from self.children(node, cell=cell, semantic=semantic_children)
            result = f"\n- {content}\n"
        elif tag == "input":
            name = attrs.get("aria-label") or attrs.get("name") or attrs.get("id") or "input"
            value = attrs.get("value") or attrs.get("placeholder") or ""
            if attrs.get("type") == "password":
                value = "[password]"
            state = (
                (" [checked]" if "checked" in attrs else " [unchecked]")
                if attrs.get("type") in {"checkbox", "radio"}
                else ""
            )
            kind = f"; type={attrs['type']}" if attrs.get("type") else ""
            result = f"[{name}{kind}: {value}]{state}"
        else:
            content = yield from self.children(node, cell=cell, semantic=semantic_children)
            result = f"\n{content}\n" if tag in _BLOCK else content
        # Preserve declared visibility/accessibility state, not a heuristic
        # decision to silently remove potentially meaningful source text.
        states = self.visibility(node)
        if states and result.strip():
            result = "\n" + self.mark_visibility(result, states) + "\n"
        return result

    def document_text(self) -> str:
        title = next((text_content(node).strip() for node in self.nodes if node.tag == "title"), "")
        description = next(
            (
                node.attrs.get("content") or ""
                for node in self.nodes
                if node.tag == "meta" and (node.attrs.get("name") or "").lower() == "description"
            ),
            "",
        )
        pagination: list[str] = []
        head_nodes = [child for node in self.nodes if node.tag == "head" for child in walk(node)]
        for node in self.nodes:
            if node.tag != "link" and not (
                node.tag == "a" and any(node is child for child in head_nodes)
            ):
                continue
            href = node.attrs.get("href") or ""
            if not href or not self.url(href):
                continue
            for relation in ("next", "prev"):
                if relation in (node.attrs.get("rel") or "").lower().split():
                    pagination.append(f"- {relation} href: {href}")
        parts = [title, description]
        if pagination:
            parts.append("## Source pagination\n" + "\n".join(pagination))
        parts.append(self.render(self.root))
        if self.links:
            parts.append("\n".join(f"[{name}]: {url}" for url, name in self.links.items()))
        text = self.clean("\n".join(part for part in parts if part))
        for marker, original in self.protected.items():
            text = text.replace(marker, original)
        return text


def render_html(raw_html: str, page_url: str, max_chars: int | None = None) -> tuple[str, bool]:
    document = Document()
    document.feed(raw_html)
    document.close()
    text = Renderer(document.root, page_url, raw_html).document_text()
    if max_chars is None or len(text) <= max_chars:
        return text, False
    stop = max_chars
    # Compatibility for explicit callers only: never produce an invented partial URL.
    for match in re.finditer(r"<https?://[^>]*>", text):
        if match.start() < stop < match.end():
            stop = match.start()
            break
    return text[:stop], True
