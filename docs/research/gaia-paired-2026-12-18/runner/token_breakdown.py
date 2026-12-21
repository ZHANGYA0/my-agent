"""Token accounting for the paired GAIA sample. No model calls."""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SITE = HERE.parents[2] / "workspace" / "paired-bench-20261218"
calls = json.loads((HERE / "requests.json").read_text("utf8"))
rows = sorted({c["row"] for c in calls})
agents = ["my-agent", "openclaw", "hermes", "pi"]
stats = {}
for a in agents:
    runs = []
    for row in rows:
        items = sorted(
            (x for x in calls if x["row"] == row and x["agent"] == a and x["status"] == 200),
            key=lambda x: x["seq"],
        )
        assert [x["prior_results"] for x in items[:2]] == [0, 1]
        runs.append(items)
    first = [r[0]["input"] for r in runs]
    delta = [r[1]["input"] - r[0]["input"] for r in runs]
    more = sum(c["input"] for r in runs for c in r[2:])
    output = sum(c["output"] for r in runs for c in r)
    parts = [2 * sum(first), sum(delta), more, output]
    assert sum(parts) == sum(c["input"] + c["output"] for r in runs for c in r)
    stats[a] = dict(first=first, second_increment=delta, parts=parts, total=sum(parts))
for a in agents[1:]:
    main = stats["my-agent"]
    rec = stats[a]
    gap = [x - y for x, y in zip(rec["first"], main["first"], strict=True)]
    diff = [x - y for x, y in zip(rec["parts"], main["parts"], strict=True)]
    print(a, "initial gap range", min(gap), max(gap), "components", diff, "net", sum(diff))
lean = [json.loads((SITE / "first" / f"my-agent-{r}.json").read_text("utf8")) for r in rows]
print(
    "core minus lean, first requests",
    [x - y["calls"][0]["input"] for x, y in zip(stats["my-agent"]["first"], lean, strict=True)],
)
print(json.dumps(stats, indent=2))
