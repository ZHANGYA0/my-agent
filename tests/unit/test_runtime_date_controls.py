from __future__ import annotations

import json
from pathlib import Path

from scripts.verify_runtime_date import control_tasks, write_fixture


def test_temporal_controls_have_pagination_and_future_data_without_answers(tmp_path: Path) -> None:
    write_fixture(tmp_path, 2033)
    index = json.loads((tmp_path / "index.json").read_text())
    assert index["rows"] == 5 and index["pages"] == 3
    rows = []
    page = index["first_page"]
    while page:
        record = json.loads((tmp_path / page).read_text())
        rows.extend(record["records"])
        page = record["next_page"]
    assert len(rows) == 5
    assert rows[-1]["date"] == "2035-01-01"
    assert [expected for _, _, expected in control_tasks(2033)] == ["2031", "none", "2"]
    assert all("FINAL ANSWER" not in p.read_text() for p in tmp_path.glob("*.json"))
