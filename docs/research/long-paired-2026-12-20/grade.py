"""Offline paired scoring. No prompt, answer or provider secret is exported."""

import csv
import io
import json
import runpy
from contextlib import redirect_stdout

import pyarrow.parquet as pq
from run import HERE, OUT, bench, records, sha
from verify import SCORER_SHA

AGENTS = ["my-agent", "pi", "openclaw", "hermes"]


def read(p):
    return json.loads(p.read_text("utf8"))


def score():
    path = bench.BASE / "reference_scorer.py"
    assert sha(path.read_bytes()) == SCORER_SHA
    scorer = runpy.run_path(str(path))["question_scorer"]
    rows = pq.read_table(
        bench.DATA / "metadata.parquet", columns=["task_id", "Final answer"]
    ).to_pylist()
    labels = {r["task_id"]: r["Final answer"] for r in rows}
    info = {}
    for i, x in records():
        labels[x["_id"]] = x["answer"]
        info["L" + str(i)] = {k: x[k] for k in ["domain", "sub_domain", "length", "difficulty"]}
        info["L" + str(i)]["source_chars"] = len(x["context"])
    scores = []
    trace = []
    manifest = {}
    for group in ("gaia", "long", "control"):
        manifest.update(read(OUT / f"manifest-{group}.json"))
    wide_path = OUT / "manifest-wide.json"
    if wide_path.exists():
        for k, m in read(wide_path).items():
            assert m == dict(manifest[k[1:]], output_cap=16384)
            manifest[k] = m
    for key, m in manifest.items():
        last = len(m["pages"])
        for a in AGENTS[:2] if key.startswith("W") else AGENTS:
            p = OUT / f"{a}-{key}.json"
            if not p.exists():
                continue
            r = read(p)
            assert a == r["agent"] and r["task"] == m["task"]
            calls = r["calls"]
            if not calls or all(c["status"] == 402 for c in calls):
                continue
            answer = (r.get("answer") or "").strip()
            ref = labels[r["task"]]
            if key.removeprefix("W").startswith("L"):
                match = answer == ref
            else:
                with redirect_stdout(io.StringIO()):
                    match = bool(scorer(answer, ref))
                assert match == bench.gaia_answer_matches(answer, ref)
            success = [c for c in calls if c["status"] == 200 and "output" in c]
            assert all(c.get("reported_model") == bench.MODEL for c in success)
            visible = [set(c["headers"]) & set(c["footers"]) for c in success]
            cap = m.get("output_cap", 8192)
            limits = [i for i, c in enumerate(success, 1) if c["output"] == cap]
            seen = set().union(*visible)
            inp = sum(c["input"] for c in success)
            out = sum(c["output"] for c in success)
            cached = sum(c["cached"] for c in success)
            completed = bool(r["ok"] and answer and not r.get("error"))
            issue = str(r.get("error") or r.get("problem") or "").lower()
            if completed:
                outcome = "correct" if match else "wrong_answer"
            elif "turns" in issue:
                outcome = "turn_limit"
            elif "truncated" in issue or "output token limit" in issue:
                outcome = "output_limit"
            else:
                outcome = "no_answer"
            scores.append(
                dict(
                    case=key,
                    agent=a,
                    correct=int(match and completed),
                    completed=int(completed),
                    runtime_ok=int(r["ok"]),
                    outcome=outcome,
                    pages=last,
                    both_edges_seen=len(seen),
                    last_request_edges=len(visible[-1]) if visible else 0,
                    attempts=len(calls),
                    responses=len(success),
                    output_cap=cap,
                    max_output=max((c["output"] for c in success), default=0),
                    cap_hits=len(limits),
                    after_cap=int(bool(limits and limits[0] < len(success))),
                    input=inp,
                    output=out,
                    total=inp + out,
                    cached=cached,
                    peak_input=max([c["input"] for c in success] or [0]),
                    seconds=r["seconds"],
                    api_seconds=round(sum(c["seconds"] for c in calls), 2),
                    record_sha=sha(p.read_bytes()),
                )
            )
            for j, c in enumerate(calls):
                trace.append(
                    {
                        "case": key,
                        "agent": a,
                        "index": j + 1,
                        **{k: v for k, v in c.items() if k != "error"},
                    }
                )
    for k in manifest:
        print(
            k,
            *[
                next(
                    (
                        ("Y" if v["correct"] else "n" if v["completed"] else "X")
                        + f" {v['both_edges_seen']}/{v['pages']} {v['responses']}r {v['cap_hits']}c"
                        for v in scores
                        if v["case"] == k and v["agent"] == a
                    ),
                    "-",
                )
                for a in AGENTS
            ],
        )
    expected = sum(2 if k.startswith("W") else 4 for k in manifest)
    if len(scores) != expected:
        print(len(scores), "of", expected, "ready")
        return
    summary = {}
    for group in ("G", "L", "GL", "C"):
        summary[group] = {}
        for a in AGENTS:
            sub = [v for v in scores if v["case"][0] in group and v["agent"] == a]
            fields = (
                "correct completed attempts responses pages both_edges_seen "
                "input output total cached cap_hits after_cap seconds"
            ).split()
            summary[group][a] = dict(
                n=len(sub), **{k: round(sum(v[k] for v in sub), 2) for k in fields}
            )
            print(
                group,
                a,
                len(sub),
                *[
                    summary[group][a][k]
                    for k in ["correct", "completed", "responses", "total", "cap_hits"]
                ],
            )
    probes = {}
    for a in AGENTS:
        r = read(OUT / f"probe_{a}.json")
        calls = r["calls"]
        assert [v["event"] for v in calls[:12]] == ["read"] * 11 + ["limit"]
        assert all(v["prior_pages"] == list(range(1, min(i, 11) + 1)) for i, v in enumerate(calls))
        probes[a] = dict(
            requests=len(calls),
            next_request=len(calls) > 12,
            sentinel=r["received_sentinel"],
            pages=[len(v["prior_pages"]) for v in calls],
            endpoint=calls[0]["endpoint"],
        )
    with (HERE / "per-task.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(scores[0]))
        writer.writeheader()
        writer.writerows(scores)
    bench.dump(HERE / "requests.json", trace)
    bench.dump(HERE / "manifest.json", {"tasks": manifest, "longbench": info})
    bench.dump(HERE / "summary.json", summary)
    bench.dump(HERE / "offline-probe.json", probes)
    payload = json.dumps(dict(rows=scores, trace=trace, probe=probes), ensure_ascii=False).replace(
        "<", r"\u003c"
    )
    (HERE / "comparison.html").write_text(
        (HERE / "report.html.in").read_text("utf8").replace("__PAYLOAD__", payload), encoding="utf8"
    )
    print(probes)


if __name__ == "__main__":
    score()
