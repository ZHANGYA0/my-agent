"""Use the original scorer. Export only counts and page numbers, no document contents."""

import csv
import json

import batch
from analyse import audit
from rerun_digest import KEYS, OUT

HERE = batch.HERE


def inspect(path, key, case, label):
    raw = json.loads(path.read_text("utf8"))
    assert raw["agent"] == "my-agent" and raw["task"] == case["task"]
    assert raw["request_limit"] is None and not raw.get("rejected")
    row, _ = audit(raw, key, label, case)
    calls = raw["calls"]
    main = [(n, c) for n, c in enumerate(calls, 1) if c["generation"] == "main"]
    aux = [c for c in calls if c["generation"] == "aux"]
    targets = case["pick"]
    last_page = len(case["pages"])
    first_audit = next((n for n, c in main if last_page in c["footers"]), None)
    fields = (raw.get("answer") or "").upper().split()[1:]
    ids = case["codes"]
    keep = (
        "status",
        "public",
        "ids_correct",
        "hits",
        "joint",
        "target_pages",
        "calls",
        "aux_calls",
        "input",
        "output",
        "total",
        "cached",
        "seconds",
        "output_cap_hit",
        "summary_events",
        "peak_cleared",
        "window",
    )
    result = {k: row[k] for k in keep}
    result.update(
        sha256=batch.sha(path.read_bytes()),
        models=sorted({c.get("reported_model", "unknown") for c in calls}),
        http_errors=sum(c["status"] != 200 or bool(c.get("issue")) for c in calls),
        submitted_pages=[ids.index(v) + 1 if v in ids else None for v in fields],
        page_ends=len(set().union(*(c["footers"] for _, c in main))),
        missing_page_ends=sorted(
            set(range(1, last_page + 1)).difference(*(c["footers"] for _, c in main))
        ),
        audit_request=first_audit,
        main_calls=len(main),
        main_after_audit=sum(first_audit is not None and n > first_audit for n, _ in main),
        aux_tokens=sum((c.get("input") or 0) + (c.get("output") or 0) for c in aux),
        aux_trace=[
            {"source_ids": c["codes"], "input": c.get("input"), "output": c.get("output")}
            for c in aux
        ],
        uncached_input=row["input"] - row["cached"],
    )
    trace = []
    for n, c in main:
        step = {
            "request": n,
            "cleared": c["cleared"],
            "page_ends": c["footers"],
            "visible": [i for i in targets if i in c["codes"]],
            "tool_visible": [i for i in targets if i in c["raw_codes"]],
        }
        if "digests" in c:
            step.update(
                digests=c["digests"],
                digest_ids=c["digest_ids"],
                original_ids=c["original_ids"],
                actions=c["actions"],
                audit_visible=c["audit_visible"],
            )
        trace.append(step)
    result["main_trace"] = trace
    return result


def main():
    tasks = batch.prepare()
    labels = {f"S{i}": r["answer"] for i, r in batch.prior.records()}
    with (HERE / "per-task.csv").open(encoding="utf-8-sig") as stream:
        previous = {r["case"]: r for r in csv.DictReader(stream) if r["agent"] == "my-agent"}
    data = {}
    for key in KEYS:
        filename = f"my-agent-{key}.json"
        data[key] = {}
        for tag, folder in (("before", batch.OUT), ("after", OUT)):
            if not (folder / filename).exists():
                print(key, "pending")
                continue
            obs = inspect(folder / filename, key, tasks[key], labels[key])
            if tag == "before":
                assert obs["sha256"] == previous[key]["record_sha256"]
                for name in ("hits", "public", "joint", "total"):
                    assert str(obs[name]) == previous[key][name]
            data[key][tag] = obs
            print(key, tag, {k: v for k, v in obs.items() if not k.endswith("_trace")})
            print("last", obs["main_trace"][-1:])
    if all("after" in record for record in data.values()):
        (HERE / "digest-check.json").write_text(
            json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf8"
        )


if __name__ == "__main__":
    main()
