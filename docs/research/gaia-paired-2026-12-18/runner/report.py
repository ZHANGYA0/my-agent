"""Collect auditable telemetry without exposing GAIA questions, labels or model replies."""

import csv
import itertools
import json
import math
from statistics import median

from bench import AGENTS, BASE, MODEL, RUNNER, dump, sha

EXPECTED = {"my-agent": "read_text_file", "hermes": "read_file", "openclaw": "read", "pi": "read"}


def compare(rows, a, b):
    pairs = {}
    for r in rows:
        pairs.setdefault(r["task"], {})[r["agent"]] = r
    win = sum(p[a]["correct"] and not p[b]["correct"] for p in pairs.values())
    loss = sum(p[b]["correct"] and not p[a]["correct"] for p in pairs.values())
    n = win + loss
    p = min(1, 2 * sum(math.comb(n, k) for k in range(min(win, loss) + 1)) / (2**n))
    return {
        "agent": a,
        "against": b,
        "wins": win,
        "losses": loss,
        "ties": len(pairs) - n,
        "mcnemar_exact_two_sided_descriptive_only": p,
        "lower_input_count": sum(
            x[a]["input_tokens"] < x[b]["input_tokens"] for x in pairs.values()
        ),
        "faster_api_count": sum(x[a]["api_seconds"] < x[b]["api_seconds"] for x in pairs.values()),
    }


def stats(rows):
    fields = (
        "correct",
        "completed",
        "calls",
        "model_responses",
        "connect_failures",
        "reads",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cached",
        "uncached",
        "first_input",
        "seconds",
        "api_seconds",
    )
    return {
        "n": len(rows),
        "level1": sum(x["level"] == 1 and x["correct"] for x in rows),
        "level2": sum(x["level"] == 2 and x["correct"] for x in rows),
        "total": {k: round(sum(x[k] for x in rows), 2) for k in fields},
        "median": {k: round(median(x[k] for x in rows), 3) for k in fields},
    }


def main():
    manifest = json.loads((BASE / "manifest.json").read_text("utf8"))
    rows = json.loads((BASE / "scores.json").read_text("utf8"))
    expected = set(itertools.product(map(int, manifest), AGENTS))
    assert len(rows) == len(expected) == len(AGENTS) * 10
    assert {(r["row"], r["agent"]) for r in rows} == expected
    traces = []
    for r in rows:
        agent = r["agent"]
        folder = "core" if agent == "my-agent" else "first"
        path = BASE / folder / f"{agent}-{r['row']}.json"
        raw = json.loads(path.read_text("utf8"))
        assert raw["task"] == r["task"] == manifest[str(r["row"])]["task"]
        assert r["agent"] == raw["agent"]
        assert r["completed"] == raw["ok"]
        calls = raw["calls"]
        assert len(calls) == r["calls"] <= 6
        assert not raw["rejected"]
        responses = []
        for i, c in enumerate(calls, 1):
            assert c["model"] == MODEL
            assert c["tools"] == [EXPECTED[agent]]
            if c["status"] == 0 and c.get("issue") in ("ConnectTimeout", "ConnectError"):
                # Count transport attempts and their time, but never invent usage.
                assert "input" not in c and "output" not in c
            else:
                assert c["status"] == 200 and c.get("input") and c.get("output")
                assert c["reported_model"] == MODEL and not c.get("issue")
                responses.append(c)
            traces.append(dict(row=r["row"], agent=agent, seq=i, **c))
        assert responses and r["reads"] >= 1
        r["model_responses"] = len(responses)
        r["connect_failures"] = len(calls) - len(responses)
        r["first_input"] = responses[0]["input"]
        r["cached"] = sum(c["cached"] for c in responses)
        r["uncached"] = r["input_tokens"] - r["cached"]
        r["total_tokens"] = r["input_tokens"] + r["output_tokens"]
        r["record_sha256"] = sha(path.read_bytes())
    summary = {
        "by_agent": {a: stats([r for r in rows if r["agent"] == a]) for a in AGENTS},
        "paired": [compare(rows, a, b) for a, b in itertools.combinations(AGENTS, 2)],
        "distinct_attachments": len({v["source"] for v in manifest.values()}),
        "distinct_views": len({v["body_sha"] for v in manifest.values()}),
        "calls": len(traces),
    }
    out = BASE / "report"
    out.mkdir(exist_ok=True)
    summary["without_row_94"] = {
        a: stats([r for r in rows if r["agent"] == a and r["row"] != 94]) for a in AGENTS
    }
    comparison = BASE / "lean-scores.json"
    if comparison.exists():
        lean = [r for r in json.loads(comparison.read_text("utf8")) if r["agent"] == "my-agent"]
        assert {r["task"] for r in lean} == {r["task"] for r in rows}
        dump(out / "lean-control.json", lean)
    dump(out / "summary.json", summary)
    dump(out / "requests.json", traces)
    with (out / "per-task.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    template = (RUNNER / "report.html.in").read_text("utf8")
    page = template.replace("__DATA__", json.dumps(rows)).replace("__AGG__", json.dumps(summary))
    (out / "comparison.html").write_text(page, encoding="utf8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
