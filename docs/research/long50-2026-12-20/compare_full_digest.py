"""Re-score the fresh run, verify all 200 baseline records and compare matching tasks."""

import csv
import json
import math
from collections import Counter
from statistics import median

# Resolve the local report module before batch prepends the older suites to sys.path.
import report  # isort: split

import batch
from run_full_digest import OUT, blocked, fingerprint

HERE = batch.HERE
DEST = HERE / "full-digest"
NEW, OLD = "new", "old"
NAMES = {
    NEW: "My-Agent 新版",
    OLD: "My-Agent 旧版",
    "openclaw": "OpenClaw",
    "hermes": "Hermes",
    "pi": "Pi",
}
TITLES = dict(zip((f"S{i}" for i in batch.ROWS), report.titles, strict=True))


def collect():
    tasks = batch.prepare()
    labels = {f"S{i}": r["answer"] for i, r in batch.prior.records()}
    with (HERE / "per-task.csv").open(encoding="utf-8-sig") as f:
        baseline = list(csv.DictReader(f))
    assert len(baseline) == 200
    records = {k: {} for k in tasks}
    for row in baseline:
        key, agent = row["case"], row["agent"]
        path = batch.OUT / f"{agent}-{key}.json"
        assert batch.sha(path.read_bytes()) == row["record_sha256"]
        parsed = {}
        for k, v in row.items():
            if k in (
                "case",
                "agent",
                "status",
                "hits",
                "target_pages",
                "loss_steps",
                "record_sha256",
                "final_presence",
            ):
                parsed[k] = v
            else:
                parsed[k] = float(v) if k == "seconds" else int(v) if v else None
        records[key][OLD if agent == "my-agent" else agent] = parsed
        if agent == "my-agent":
            previous = report.read(path)
            parsed["post_audit"] = followup_calls(previous["calls"], parsed["audit_seq"])
            parsed["aux_seconds"] = auxiliary_seconds(previous["calls"])
    assert all(len(group) == 4 for group in records.values())
    assert sum(group[OLD]["joint"] for group in records.values()) == 28
    assert report.read(OUT / "sources.json") == fingerprint()
    trace = {}
    report.OUT = OUT
    for key, case in tasks.items():
        path = OUT / f"my-agent-{key}.json"
        if not path.exists():
            continue
        r = report.read(path)
        if not r.get("end") or blocked(r):
            continue
        detail = report.detail(key, "my-agent", case, labels[key])
        assert detail and r["window"] == 64000 and r["timeout_seconds"] == 2400
        assert all(c["endpoint"] == "/responses" for c in r["calls"])
        v, _ = detail
        rec = records[key]
        rec[NEW] = v
        main = [c for c in r["calls"] if c["generation"] == "main"]
        aux = [c for c in r["calls"] if c["generation"] == "aux"]
        v["peak_digests"] = max((c.get("digests", 0) for c in main), default=0)
        v["aux_seconds"] = auxiliary_seconds(r["calls"])
        v["aux_over_1024"] = sum((c.get("output") or 0) > 1024 for c in aux)
        v["missing_ends"] = sorted(
            set(range(1, v["pages"] + 1)).difference(*(c["footers"] for c in main))
        )
        v["ids_in_digest"] = (
            sorted(set(case["pick"]) & set(main[-1].get("digest_ids", []))) if main else []
        )
        v["post_audit"] = followup_calls(r["calls"], v["audit_seq"])
        trace[key] = [
            {
                k: c[k]
                for k in (
                    "status",
                    "input",
                    "output",
                    "cached",
                    "generation",
                    "seconds",
                    "cleared",
                    "digests",
                    "headers",
                    "footers",
                    "codes",
                    "digest_ids",
                    "original_ids",
                    "actions",
                    "audit_visible",
                )
                if k in c
            }
            for c in r["calls"]
        ]
    return {k: rec for k, rec in records.items() if NEW in rec}, trace


def followup_calls(calls, audit_seq):
    if not audit_seq:
        return None
    return sum(c["generation"] == "main" for c in calls[audit_seq:])


def auxiliary_seconds(calls):
    return round(sum(c["seconds"] for c in calls if c["generation"] == "aux"), 2)


def stats(records, agent):
    rows = [v[agent] for v in records.values()]
    fields = (
        "joint public completed all_ids ids_correct all_ends total input output cached "
        "summary_tokens summary_events summarized elided calls aux_calls seconds "
        "pressure_before_audit network_issues above_window early_at_audit "
        "failed_summaries output_cap_hit"
    ).split()
    if agent in (OLD, NEW):
        fields.extend(["aux_seconds", "post_audit"])
    if agent == NEW:
        fields.append("aux_over_1024")
    out = {k: round(sum(r.get(k) or 0 for r in rows), 2) for k in fields}
    out.update(
        n=len(rows),
        status=dict(Counter(r["status"] for r in rows)),
        uncached=out["input"] - out["cached"],
        main_calls=out["calls"] - out["aux_calls"],
        main_tokens=out["total"] - out["summary_tokens"],
        audit_seen=sum(r["audit_seq"] is not None for r in rows),
    )
    for k in ("seconds", "total"):
        series = sorted(r[k] for r in rows)
        out["mean_" + k] = round(sum(series) / len(series), 2)
        out["median_" + k] = round(median(series), 3)
        out["p90_" + k] = series[math.ceil(len(series) * 0.9) - 1]
    return out


def pair(records, agent, metric):
    won = [k for k, v in records.items() if v[NEW][metric] > v[agent][metric]]
    lost = [k for k, v in records.items() if v[NEW][metric] < v[agent][metric]]
    n = len(won) + len(lost)
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(min(len(won), len(lost)) + 1)) / 2**n)
    return dict(won=won, lost=lost, tied=len(records) - n, p=p)


def summarize(records):
    summary = {k: stats(records, k) for k in NAMES}
    for k in NAMES:
        if k != NEW:
            for metric in ("joint", "public", "all_ids"):
                summary[k][metric + "_vs_new"] = pair(records, k, metric)
    return summary


def transition(v):
    return (("仍未通过", "转为通过"), ("退化", "保持通过"))[v[OLD]["joint"]][v[NEW]["joint"]]


def export(records, trace, summary):
    DEST.mkdir(exist_ok=True)
    common = {
        k: v for k, v in records.items() if all(r["pressure_before_audit"] for r in v.values())
    }
    summary["common"] = {k: stats(common, k) for k in NAMES} if common else {}
    report.dump(DEST / "summary.json", summary)
    report.dump(DEST / "trace.json", trace)
    report.dump(DEST / "scores.json", records)
    payload = json.dumps(
        dict(scores=records, summary=summary, names=NAMES, titles=TITLES),
        ensure_ascii=False,
    ).replace("<", r"\u003c")
    template = HERE / "full-digest.html.in"
    if template.exists():
        report.write(DEST / "index.html", template.read_text("utf8").replace("__DATA__", payload))
    rows = []
    for k, v in records.items():
        row = {"case": k, "title": TITLES[k], "change": transition(v)}
        for col in (
            "joint",
            "public",
            "ids_correct",
            "hits",
            "status",
            "total",
            "seconds",
            "input",
            "cached",
            "output",
            "calls",
            "aux_calls",
            "summary_tokens",
            "summary_events",
            "all_ends",
            "early_at_audit",
            "aux_seconds",
            "post_audit",
            "record_sha256",
        ):
            for tag in (OLD, NEW):
                row[f"{tag}_{col}"] = v[tag][col]
        for col in ("total", "seconds"):
            row["delta_" + col] = round(v[NEW][col] - v[OLD][col], 2)
        for col in ("peak_digests", "ids_in_digest", "missing_ends"):
            row[col] = v[NEW][col]
        for tag in ("openclaw", "hermes", "pi"):
            row[tag + "_joint"] = v[tag]["joint"]
        rows.append(row)
    with (DEST / "paired.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    records, trace = collect()
    if records:
        summary = summarize(records)
        print(len(records), "complete", summary[OLD]["joint_vs_new"])
        for agent in (OLD, NEW):
            print(
                agent,
                {
                    k: summary[agent][k]
                    for k in (
                        "joint",
                        "public",
                        "completed",
                        "all_ids",
                        "total",
                        "seconds",
                        "aux_calls",
                        "network_issues",
                        "all_ends",
                        "summary_events",
                    )
                },
            )
        if len(records) == 50:
            export(records, trace, summary)
