"""Re-check Hermes record locations and optional OpenClaw budget sensitivity."""

import json
import os
import subprocess
import sys

from analyse import audit, load
from replay import history
from suite import HERE, OUT, bench, cases, prior


def serialize():
    rows = []
    for i in (2, 3, 4, 12, 13, 14):
        notes, codes = history(i)
        for j, (text, code) in enumerate(zip(notes, codes, strict=True)):
            rows.append(dict(seed=i, position=j + 1, text=text, code=code))
    r = subprocess.run(
        [
            str(bench.BASE / "hstable/Scripts/python.exe"),
            "-X",
            "utf8",
            str(HERE / "serialization.py"),
        ],
        input=json.dumps(rows),
        text=True,
        encoding="utf8",
        stdout=subprocess.PIPE,
        env={**os.environ, "HERMES_HOME": str(OUT / "serialize-home")},
        check=True,
    )
    values = json.loads(r.stdout.strip().splitlines()[-1])
    assert len(values) == 96
    bench.dump(HERE / "serialization.json", values)
    return values


def check():
    values = serialize() if "--serialize" in sys.argv else load(HERE / "serialization.json")
    all_records = []
    for i in (2, 3, 4, 12, 13, 14):
        if i >= 12:
            n, c = history(i - 10)
            new, c2 = history(i)
            assert c2 == c and all(
                sorted(u.splitlines()) == sorted(v.splitlines())
                for u, v in zip(n, new, strict=True)
            )
        key = f"R{i}"
        p = OUT / f"hermes-{key}.json"
        if not p.exists():
            continue
        r = load(p)
        score, trace = audit(r, key, None, None)
        seen_in_aux = set().union(*(set(v["codes"]) for v in trace if v["phase"] == "aux"))
        main = [v for v in trace if v["phase"] == "main"]
        extra = dict(
            visible_in_serialization=[
                v["position"] for v in values if v["seed"] == i and v["in_typed"]
            ],
            visible_in_summary_calls=sorted(seen_in_aux),
            final_visible=main[-1]["codes"] if main else [],
        )
        print(key, score["hits"], score["summary_events"], score["status"], extra)
        all_records.append(dict(score=score, extra=extra, trace=trace))
    tasks = cases()
    answers = {i: r["answer"] for i, r in prior.records()}
    for i in (15, 118):
        key = f"X{i}"
        p = OUT / f"openclaw-{key}.json"
        if not p.exists():
            continue
        r = load(p)
        score, trace = audit(r, key, answers[i], tasks[f"S{i}"])
        assert r["task"] == tasks[f"S{i}"]["task"]
        print(key, score["public"], score["ids_correct"], score["calls"], score["status"])
        all_records.append(dict(score=score, extra=dict(request_budget=64), trace=trace))
    if len(all_records) == 8:
        bench.dump(HERE / "diagnostics.json", all_records)


if __name__ == "__main__":
    check()
