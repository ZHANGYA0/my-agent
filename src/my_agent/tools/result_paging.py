"""Stable readable views and budgeted pages over immutable tool results."""

from __future__ import annotations

import base64
import bisect
import hashlib
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, cast

from my_agent.context.protocol import TokenEstimator
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_data_boundary import wrap_tool_data
from my_agent.context.tool_text import render_tool_result
from my_agent.domain.models import ModelInputItem

ResultFits = Callable[[Any], bool]
INLINE_RESULT_TOKENS = 10_000
# Optimization only, not a content cap: avoid constructing huge speculative pages.
_FULL_PAGE_PROBE_CHARS = 10_000
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def serialize_result(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def result_fits(
    name: str,
    call_id: str = "result-page",
    *,
    max_bytes: int = 65_536,
    estimator: TokenEstimator | None = None,
    literal: bool = False,
) -> ResultFits:
    counter = estimator or HeuristicTokenEstimator()

    def fits(value: Any) -> bool:
        rendered = value if literal and isinstance(value, str) else render_tool_result(value)
        # Include the context wrapper in the one shared delivery budget. Explicit
        # read/search tools use this same policy, so their pages need no second cut.
        delivered = wrap_tool_data(rendered)
        return (
            len(delivered.encode("utf-8")) <= max_bytes
            and counter.estimate_items(
                [ModelInputItem.tool_result(call_id, name, delivered)],
                include_media=False,
            )
            <= INLINE_RESULT_TOKENS
        )

    return fits


def _render(value: Any, path: str = "$") -> Iterator[str]:
    """Display all leaves with paths; string newlines stay real, not JSON escapes."""
    if isinstance(value, dict) and value:
        for key, child in cast(dict[str, Any], value).items():
            yield from _render(child, f"{path}[{json.dumps(key, ensure_ascii=False)}]")
    elif isinstance(value, list) and value:
        for index, child in enumerate(cast(list[Any], value)):
            yield from _render(child, f"{path}[{index}]")
    else:
        yield f"[{path}]\n"
        yield value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        yield "\n"


@dataclass(frozen=True)
class ResultView:
    text: str
    digest: str
    starts: tuple[int, ...]
    structure_warning: str | None = None

    @classmethod
    def from_text(cls, raw: str) -> ResultView:
        warning: str | None = None
        text = raw
        try:
            value = json.loads(raw)
            if isinstance(value, (dict, list)):
                text = "".join(_render(value))
                if isinstance(value, dict):
                    candidate = cast(dict[str, Any], value).get("structure_warning")
                    if isinstance(candidate, str):
                        warning = candidate[:768]
        except (ValueError, RecursionError):
            # Non-JSON output is already a readable view. Raw bytes remain stored separately.
            pass
        starts = (
            (0, *(m.end() for m in re.finditer("\n", text) if m.end() < len(text))) if text else ()
        )
        return cls(text, hashlib.sha256(text.encode("utf-8")).hexdigest(), starts, warning)

    def line(self, position: int) -> int:
        return bisect.bisect_right(self.starts, position) if self.starts else 0

    def cursor(self, ref: str, position: int, purpose: str = "read") -> str:
        binding = hashlib.sha256(f"{ref}\0{self.digest}\0{purpose}".encode()).digest()
        payload = b"\x01" + binding + position.to_bytes(8, "big")
        return base64.urlsafe_b64encode(payload).decode().rstrip("=")

    def position(self, ref: str, cursor: str, purpose: str = "read") -> int:
        try:
            data = base64.b64decode(
                cursor + "=" * (-len(cursor) % 4),
                altchars=b"-_",
                validate=True,
            )
            binding = hashlib.sha256(f"{ref}\0{self.digest}\0{purpose}".encode()).digest()
            position = int.from_bytes(data[33:], "big")
            if (
                len(data) != 41
                or data[0] != 1
                or data[1:33] != binding
                or not 0 <= position <= len(self.text)
            ):
                raise ValueError
            return position
        except (ValueError, TypeError, UnicodeError) as error:
            raise ValueError(
                "Invalid cursor, changed query, or different result/view version."
            ) from error


def fit_prefix(maximum: int, build: Callable[[int], dict[str, Any]], fits: ResultFits) -> int:
    """Find a bounded Unicode prefix, counting the final model-visible envelope."""
    if not fits(build(0)):
        raise ValueError("Output budget cannot hold pagination metadata; no progress is possible.")
    # Most line-bounded reads already fit. One exact check avoids repeated rendering
    # and token estimation. Large results retain the original bounded binary search.
    if 0 < maximum <= _FULL_PAGE_PROBE_CHARS and fits(build(maximum)):
        return maximum
    low, high = 0, maximum
    while low < high:
        middle = (low + high + 1) // 2
        if fits(build(middle)):
            low = middle
        else:
            high = middle - 1
    while low and not fits(build(low)):
        low -= 1
    return low


def read_page(
    view: ResultView,
    ref: str,
    fits: ResultFits,
    *,
    start_line: int = 1,
    limit: int = 100,
    cursor: str | None = None,
    extra: dict[str, Any] | None = None,
    recoverable: bool = True,
) -> dict[str, Any]:
    total = len(view.starts)
    total_chars = len(view.text)
    if cursor is not None:
        start = view.position(ref, cursor)
    else:
        if not 1 <= start_line <= total + 1:
            raise ValueError(f"start_line must be between 1 and {total + 1}.")
        start = view.starts[start_line - 1] if start_line <= total else total_chars
    first_line = view.line(start)
    line_index = max(0, first_line - 1)
    stop_index = line_index + limit
    stop = view.starts[stop_index] if stop_index < total else total_chars
    starts_mid_line = bool(total and start != view.starts[line_index])

    def build(count: int) -> dict[str, Any]:
        end = start + count
        partial_start = bool(count and starts_mid_line)
        partial_end = bool(count and end < total_chars and view.text[end - 1] != "\n")
        return {
            **(extra or {}),
            "ref": ref,
            "view": "readable-text-v1",
            "start_line": first_line if count else None,
            "end_line": view.line(end - 1) if count else None,
            "total_lines": total,
            "total_chars": total_chars,
            "returned_chars": count,
            "partial_start_line": partial_start,
            "partial_end_line": partial_end,
            "partial_line": partial_start or partial_end,
            "content": view.text[start:end],
            "has_more": end < total_chars,
            "next_cursor": (view.cursor(ref, end) if recoverable and end < total_chars else None),
            "limited_by": "output_budget" if end < stop else None,
            "guidance": (
                "Local display page of the saved tool result, not source/API pagination. "
                + (
                    "Continue with tool_result_read using the same ref and cursor=next_cursor, "
                    "or search this ref with tool_result_search. "
                    "No need to rerun the original action to read saved output."
                    if end < total_chars
                    else "End of the saved result view."
                )
                if recoverable
                else "Full result capture failed; omitted content is unavailable."
            ),
            **({"structure_warning": view.structure_warning} if view.structure_warning else {}),
        }

    count = fit_prefix(max(0, stop - start), build, fits)
    if start < total_chars and count == 0:
        raise ValueError("Output budget cannot hold one character and pagination metadata.")
    # Keep the fitted prefix, even if it ends inside a later long line. Backing
    # up to a newline can waste almost the whole budget; the exact cursor and
    # partial-line flags allow lossless continuation without line alignment.
    result = build(count)
    if not fits(result):
        raise ValueError("Pagination output budget invariant failed.")
    return result


def search_page(
    view: ResultView,
    ref: str,
    query: str,
    fits: ResultFits,
    *,
    cursor: str | None = None,
    case_sensitive: bool = False,
    max_matches: int = 10,
    context_chars: int = 200,
    max_scan_chars: int = 1024 * 1024,
) -> dict[str, Any]:
    purpose = (
        "search:"
        + hashlib.sha256(
            json.dumps([query, case_sensitive], ensure_ascii=False).encode(),
        ).hexdigest()
    )
    total_chars = len(view.text)
    start = view.position(ref, cursor, purpose) if cursor else 0
    end = min(len(view.text), start + max_scan_chars)
    haystack = view.text if case_sensitive else view.text.translate(_ASCII_LOWER)
    needle = query if case_sensitive else query.translate(_ASCII_LOWER)
    matches: list[dict[str, Any]] = []

    def build(position: int) -> dict[str, Any]:
        return {
            "ref": ref,
            "view": "readable-text-v1",
            "query": query,
            "total_chars": total_chars,
            "matches": matches,
            "total_lines": len(view.starts),
            "scanned_chars": position - start,
            "has_more": position < len(view.text),
            "next_cursor": (
                view.cursor(ref, position, purpose) if position < len(view.text) else None
            ),
            "guidance": "Search covers only the scanned range. Continue with the same "
            "query and next_cursor if has_more; use read_cursor to inspect a hit.",
            **({"structure_warning": view.structure_warning} if view.structure_warning else {}),
        }

    if not fits(build(start)):
        raise ValueError("Output budget cannot hold search metadata.")
    position = start
    while position < end and len(matches) < max_matches:
        # Include query overlap: matches beginning inside this scan cannot disappear at its edge.
        found = haystack.find(needle, position, min(len(haystack), end + len(needle) - 1))
        if found < 0 or found >= end:
            position = end
            break
        # Context is an upper bound, not a demand to repeat a whole page around every hit.
        # Distribute context for dense hits, but retain the requested heading context
        # for an isolated hit. A caller can always inspect more via read_cursor.
        next_found = haystack.find(
            needle, found + len(needle), min(len(haystack), end + len(needle) - 1)
        )
        dense = max_matches > 1 and 0 <= next_found < end
        radius = min(context_chars, 1024 // max_matches) if dense else context_chars
        while True:
            context_start = max(0, found - radius)
            context_end = min(len(view.text), found + len(query) + radius)
            candidate = {
                "line": view.line(found),
                "offset_bytes": len(view.text[:found].encode("utf-8")),
                "context": view.text[context_start:context_end],
                "read_cursor": view.cursor(ref, context_start),
            }
            matches.append(candidate)
            if fits(build(found + len(query))):
                break
            matches.pop()
            if matches:
                return build(position)
            if radius == 0:
                raise ValueError("Output budget cannot hold one search match.")
            radius //= 2
        position = found + len(query)
    result = build(position)
    if not fits(result):
        raise ValueError("Search output budget invariant failed.")
    return result
