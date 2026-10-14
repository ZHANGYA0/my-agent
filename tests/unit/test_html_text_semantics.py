"""HTML-to-text fidelity: no added summaries, duplicate tables or delivery policy."""

from __future__ import annotations

import re

import pytest

from my_agent.tools.readable import html_preview


def render(html: str) -> str:
    value, truncated = html_preview(html, "https://example.org/reports/page")
    assert not truncated
    return value


def test_one_table_preserves_context_cells_links_and_footer_in_source_order() -> None:
    text = render(
        "<h2>Selected period</h2><p>Unit: USD. Values are estimates.</p>"
        "<table><caption>Sales</caption><tr><th>Item</th><th>"
        '<a href="?sort=amount&amp;ref_=original">Amount</a></th></tr>'
        '<tr><td><a href="/item/alpha?edition=2">Unique Alpha</a></td>'
        "<td>10</td></tr></table><footer>Provisional figures.</footer>"
    )
    assert text.count("Unique Alpha") == 1
    assert text.count("## Table 1") == 1
    assert (
        text.index("Selected period")
        < text.index("Unit: USD")
        < text.index("Sales")
        < text.index("Row 1:")
        < text.index("Unique Alpha")
        < text.index("Provisional")
    )
    assert "Amount <https://example.org/reports/page?sort=amount&ref_=original>" in text
    assert re.search(r"\[Unique Alpha\]\[L\d+\]", text)
    assert "https://example.org/item/alpha?edition=2" in text
    assert "readable_text" not in text and "next_cursor" not in text


def test_source_repetition_is_not_semantically_deduplicated() -> None:
    text = render("<h2>Section A</h2><p>Not audited.</p><h2>Section B</h2><p>Not audited.</p>")
    assert text.count("Not audited.") == 2


def test_caption_and_plain_title_are_not_manufactured_twice() -> None:
    text = render(
        "<head><title>Unique title</title></head><h2>Revenue</h2>"
        "<table><caption>Unique caption</caption>"
        "<tr><th>Column</th></tr><tr><td>Unique cell</td></tr></table>"
    )
    assert text.count("Unique title") == 1
    assert text.count("Unique caption") == 1
    assert text.count("Unique cell") == 1


def test_select_exposes_exact_declared_state_values_and_disabled_groups() -> None:
    text = render(
        '<label>Measure</label><select name="measure">'
        '<option value="annual">Annual</option>'
        '<optgroup label="Other" disabled><option value="old">Old</option></optgroup>'
        '<option value="calendar" selected>Calendar</option></select>'
    )
    assert "[Select: measure]" in text
    assert "- Annual [value=annual]" in text
    assert "Other [disabled]:" in text
    assert "- Calendar [selected] [value=calendar]" in text
    assert text.count("[selected]") == 1
    assert "AnnualCalendar" not in text


def test_multiselect_keeps_each_selected_value() -> None:
    text = render(
        '<select name="regions" multiple><option selected value="A">North</option>'
        '<option value="B">South</option>'
        '<option selected value="C">East</option></select>'
    )
    assert "multiple" in text and text.count("[selected]") == 2
    assert "North [selected] [value=A]" in text and "East [selected] [value=C]" in text


def test_form_fields_preserve_checked_hidden_states_without_exposing_passwords() -> None:
    text = render(
        '<input type="checkbox" name="verified" checked value="yes">'
        '<input type="radio" name="region" value="N">'
        '<input type="hidden" name="period" value="2020">'
        '<input type="password" name="credential" value="do-not-expose">'
    )
    assert "verified; type=checkbox: yes] [checked]" in text
    assert "region; type=radio: N] [unchecked]" in text
    assert "period; type=hidden: 2020" in text
    assert "do-not-expose" not in text


def test_inline_spaces_and_preformatted_text_are_not_flattened() -> None:
    source = "a  b\nc    d\n\n  indented"
    text = render(
        "<p><span>alpha</span> <span>beta</span></p>"
        f"<pre>{source}</pre><p>Keep <code>x  +  y</code> intact.</p>"
    )
    assert "alpha beta" in text and "alphabeta" not in text
    assert source in text and "`x  +  y`" in text


def test_preformatted_content_inside_table_cell_is_preserved() -> None:
    source = "x  y\n  z"
    assert source in render(f"<table><tr><td><pre>{source}</pre></td></tr></table>")


def test_declared_hidden_content_remains_marked_not_silently_removed() -> None:
    text = render(
        "<p>Visible</p><p hidden>Hidden value</p>"
        '<span aria-hidden="true">Accessibility-hidden label</span>'
        "<nav>Navigation notes</nav><footer>Footnote</footer>"
    )
    assert "[hidden] Hidden value" in text
    assert "[aria-hidden=true] Accessibility-hidden label" in text
    assert "Navigation notes" in text and "Footnote" in text


def test_first_valid_base_and_complete_link_targets_are_preserved() -> None:
    text = render(
        '<base href="javascript:ignored"><base href="https://cdn.example.org/reports/">'
        '<a href="table.html?q=a&amp;ref_=unchanged">Data</a>'
    )
    assert "Data <https://cdn.example.org/reports/table.html?q=a&ref_=unchanged>" in text
    assert "https://example.org/reports/table.html" not in text


def test_adjacent_navigation_links_are_distinguishable() -> None:
    text = render('<a href="/a">Alpha</a><a href="/b">Beta</a>')
    assert "> Beta" in text


def test_spanning_cells_keep_structure_without_repeating_header_values() -> None:
    text = render(
        "<h2>Revenue</h2><p>Unit: USD</p><table><caption>Period 2020</caption>"
        '<tr><th rowspan="2">Region</th><th colspan="2">Amount</th></tr>'
        "<tr><th>Domestic</th><th>Foreign</th></tr>"
        "<tr><td>North</td><td>10</td><td>20</td></tr></table>"
    )
    assert '<th rowspan="2">Region</th>' in text
    assert '<th colspan="2">Amount</th>' in text
    assert text.count("Region") == 1 and text.count("Domestic") == 1
    assert text.index("Unit: USD") < text.index("Period 2020") < text.index("rowspan")


def test_nested_table_values_and_links_are_preserved_once() -> None:
    text = render(
        "<table><tr><td>Outer<table><tr><td>"
        '<a href="/inner">Inner</a></td></tr></table></td></tr></table>'
    )
    assert text.count("Outer") == 1 and text.count("Inner") == 1
    assert text.count("<table>") == 2
    assert '<a href="https://example.org/inner">Inner</a>' in text


def test_complex_table_preserves_paragraph_boundaries() -> None:
    text = render('<table><tr><td colspan="2"><p>First</p><p>Second</p></td></tr></table>')
    assert "FirstSecond" not in text
    assert "First" in text and "Second" in text


def test_common_omitted_table_end_tags_preserve_column_boundaries() -> None:
    text = render("<table><tr><th>One<th>Two<tr><td>A<td>B</table>")
    assert "Row 1: One | Two" in text
    assert "Row 2: A | B" in text


@pytest.mark.parametrize("hidden_value", ["hidden", "hidden=until-found"])
def test_boolean_and_until_found_hidden_states_still_preserve_text(hidden_value: str) -> None:
    assert "Original text" in render(f"<div {hidden_value}>Original text</div>")


@pytest.mark.parametrize(
    "wrapper",
    [
        "{}",
        "<table><tr><td>{}</td></tr></table>",
        '<table><tr><td colspan="2">{}</td></tr></table>',
    ],
)
def test_named_anchor_does_not_invent_a_link(wrapper: str) -> None:
    text = render(wrapper.format('<a id="note">Footnote</a>'))
    assert "Footnote" in text
    assert "https://" not in text


def test_explicit_empty_href_remains_a_real_link() -> None:
    assert "Self <https://example.org/reports/page>" in render('<a href="">Self</a>')


@pytest.mark.parametrize("tag", ["sup", "sub", "del", "s", "ins"])
@pytest.mark.parametrize(
    "wrapper",
    [
        "{}",
        "<table><tr><td>{}</td></tr></table>",
        '<table><tr><td colspan="2">{}</td></tr></table>',
    ],
)
def test_meaningful_inline_markup_is_preserved(tag: str, wrapper: str) -> None:
    text = render(wrapper.format(f"Before<{tag}>2</{tag}>After"))
    assert f"Before<{tag}>2</{tag}>After" in text


def test_ordered_list_keeps_start_type_reversal_item_values_and_nested_lists() -> None:
    text = render(
        '<ol start="3" type="I" reversed><li>First'
        '<ul><li>Bullet</li></ul></li><li value="8">Second'
        "<ol><li>Nested</li></ol></li></ol>"
    )
    assert '<ol start="3" type="I" reversed="">' in text
    assert '<li value="8">Second' in text
    assert text.count("<ol") == 2 and text.count("</ol>") == 2
    assert "- Bullet" in text
    assert "<li>Nested" in text


@pytest.mark.parametrize(
    "attribute,marker",
    [
        ("hidden", "[hidden]"),
        ('aria-hidden="true"', "[aria-hidden=true]"),
        ('style="display:none"', "[style=hidden]"),
    ],
)
def test_simple_table_cell_visibility_is_preserved(attribute: str, marker: str) -> None:
    text = render(
        f"<table><tr><th>Public</th><th {attribute}>Internal</th></tr>"
        f"<tr><td>10</td><td {attribute}>999</td></tr></table>"
    )
    assert f"Row 1: Public | {marker} Internal" in text
    assert f"Row 2: 10 | {marker} 999" in text


def test_simple_table_row_and_group_visibility_is_preserved() -> None:
    text = render(
        "<table><tbody hidden><tr><td>Hidden group</td></tr></tbody>"
        '<tbody><tr aria-hidden="true"><td>Hidden row</td></tr>'
        "<tr><td>Visible row</td></tr></tbody></table>"
    )
    assert "[hidden] Row 1: Hidden group" in text
    assert "[aria-hidden=true] Row 2: Hidden row" in text
    assert "\nRow 3: Visible row" in text


def test_complex_table_keeps_hidden_column_and_nested_span_state() -> None:
    text = render(
        '<table><colgroup><col><col style="display:none"></colgroup>'
        '<tr><td colspan="1">Public</td><td>'
        "<span hidden>Internal</span></td></tr></table>"
    )
    assert '<col style="display:none">' in text
    assert "[hidden] Internal" in text


@pytest.mark.parametrize("tag", ["div", "span", "blockquote", "sup"])
def test_deep_nesting_is_not_truncated_or_recursive(tag: str) -> None:
    depth = 1600
    text = render(f"<{tag}>" * depth + "Deep value" + f"</{tag}>" * depth)
    assert text.count("Deep value") == 1
    if tag == "sup":
        assert text.count("<sup>") == text.count("</sup>") == depth


def test_deep_complex_tables_do_not_overflow_or_repeat_content() -> None:
    depth = 500
    source = '<table><tr><td colspan="2">' * depth
    text = render(source + "Deep table value" + "</td></tr></table>" * depth)
    assert text.count("Deep table value") == 1
    assert text.count("<table>") == text.count("</table>") == depth
