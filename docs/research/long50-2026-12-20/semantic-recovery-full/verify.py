"""Recompute the published metrics locally without access to the model or raw traces."""

import csv
import json
import statistics
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def read_csv(name):
    with (ROOT / name).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def totals(rows, version):
    def values(key):
        return [int(row[f"{version}_{key}"]) for row in rows]

    seconds = [float(row[f"{version}_seconds"]) for row in rows]
    return {
        "passed": sum(values("joint")),
        "submitted": sum(values("completed")),
        "correct_ids": sum(values("id_count")),
        "input_tokens": sum(values("input")),
        "output_tokens": sum(values("output")),
        "tokens": sum(values("total")),
        "median_tokens": statistics.median(values("total")),
        "seconds": round(sum(seconds), 2),
        "mean_seconds": round(statistics.mean(seconds), 2),
        "median_seconds": round(statistics.median(seconds), 2),
        "tool_summary_calls": sum(values("digest")),
        "compaction_calls": sum(values("compact_attempts")),
        "compactions": sum(values("compacted")),
        "cases_compacted": sum(bool(n) for n in values("compacted")),
    }


def main():
    pairs = read_csv("paired.csv")
    cases = json.loads((ROOT.parent / "manifest.json").read_text(encoding="utf8"))
    assert len(cases) == len(pairs) == 50 and set(cases) == {p["case"] for p in pairs}
    events = read_csv("compactions.csv")
    assert all(e["event"] == "context.compacted" for e in events)
    counts = Counter((e["case"], e["version"]) for e in events)
    versions = {"old": "上版", "new": "当前版"}
    for p in pairs:
        for v, label in versions.items():
            assert int(p[v + "_total"]) == int(p[v + "_input"]) + int(p[v + "_output"])
            assert int(p[v + "_compacted"]) == counts[p["case"], label]
            assert p[v + "_completed"] == "1" and p[v + "_id_count"] == "3"
            assert int(p[v + "_joint"]) == (p[v + "_answer"] == p["correct"])
        assert int(p["delta_tokens"]) == int(p["new_total"]) - int(p["old_total"])
    result = {}
    groups = {
        "full": pairs,
        "excluding_S36_S173": [p for p in pairs if p["case"] not in {"S36", "S173"}],
        "either_compacted": [p for p in pairs if int(p["old_compacted"]) + int(p["new_compacted"])],
    }
    for group, rows in groups.items():
        result[group] = {"n": len(rows), **{v: totals(rows, v) for v in versions}}
    for key, change in (("regressed", ("1", "0")), ("gained", ("0", "1"))):
        result[key] = [p["case"] for p in pairs if (p["old_joint"], p["new_joint"]) == change]

    def identity(row):
        return row["case"], row["version"], row["rep"]

    repeats = read_csv("repeats.csv")
    assert len(repeats) == 20
    assert {identity(r) for r in repeats} == {
        (k, v, str(i)) for k in result["regressed"] for v in versions for i in range(1, 6)
    }
    submitted = {}
    for r in repeats:
        assert int(r["passed"]) == (r["answer"] == r["gold"] and r["id_hits"] == "3")
        if r["answer"] != "FAIL":
            submitted[identity(r)] = r
    replays = read_csv("replay.csv")
    assert len(replays) == len(submitted) and {identity(q) for q in replays} == set(submitted)
    result["recheck"] = {}
    for case in result["regressed"]:
        subset = [r for r in repeats if r["case"] == case]
        outcomes = Counter()
        for q in (r for r in replays if r["case"] == case):
            assert q["edits"] == submitted[identity(q)]["final_digests"]
            if not int(q["edits"]):
                outcomes["identical_input"] += 1
            elif not all(q[a] in {"A", "B", "C", "D"} for a in ("keep", "hide")):
                outcomes["missing_choice"] += 1
            elif q["keep"] == q["hide"]:
                outcomes["same_choice"] += 1
            elif q["keep"] == q["key"]:
                outcomes["keep_correct"] += 1
            elif q["hide"] == q["key"]:
                outcomes["hide_correct"] += 1
            else:
                outcomes["both_wrong"] += 1
        result["recheck"][case] = {
            v: [r["answer"] for r in subset if r["version"] == v] for v in versions
        }
        result["recheck"][case]["replay_pairs"] = dict(outcomes)
    expected = json.loads((ROOT / "summary.json").read_text(encoding="utf8"))
    assert result == expected
    print(f"Verified {len(pairs)} pairs, {len(repeats)} repeats and {len(replays)} replay pairs.")


if __name__ == "__main__":
    main()
