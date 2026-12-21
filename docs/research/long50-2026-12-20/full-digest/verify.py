"""Cross-check published scores and usage without provider credentials or test data."""

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    scores, trace, summary = (
        json.loads((ROOT / f"{name}.json").read_text("utf8"))
        for name in ("scores", "trace", "summary")
    )
    with (ROOT / "paired.csv").open(encoding="utf-8-sig") as stream:
        pairs = list(csv.DictReader(stream))
    with (ROOT.parent / "per-task.csv").open(encoding="utf-8-sig") as stream:
        baseline = list(csv.DictReader(stream))
    assert len(pairs) == len(scores) == 50 and len(baseline) == 200
    assert set(scores) == set(trace) == {p["case"] for p in pairs}
    assert len({(r["case"], r["agent"]) for r in baseline}) == 200
    for r in baseline:
        agent = "old" if r["agent"] == "my-agent" else r["agent"]
        entry = scores[r["case"]][agent]
        for name in ("joint", "public", "ids_correct", "total", "record_sha256"):
            assert r[name] == str(entry[name])
    for p in pairs:
        k = p["case"]
        for tag in ("old", "new"):
            entry = scores[k][tag]
            for name in ("joint", "public", "ids_correct", "total", "calls", "seconds"):
                assert p[f"{tag}_{name}"] == str(entry[name])
            assert entry["joint"] == int(
                entry["completed"]
                and entry["strict"]
                and entry["public"]
                and entry["ids_correct"] == 3
            )
        calls = trace[k]
        assert len(calls) == scores[k]["new"]["calls"]
        for name in ("input", "output", "cached"):
            assert sum(c[name] for c in calls) == scores[k]["new"][name]
    for agent in ("new", "old", "openclaw", "hermes", "pi"):
        rows = [v[agent] for v in scores.values()]
        for name in ("joint", "public", "completed", "all_ids", "total", "calls", "seconds"):
            assert round(sum(r[name] for r in rows), 2) == summary[agent][name]
        print(agent, summary[agent]["joint"], "passed,", summary[agent]["total"], "tokens")


if __name__ == "__main__":
    main()
