"""Audit only visible inputs, API usage and native events. Do not redistribute the test corpus."""

import csv
import json
import re

from replay import COUNT, history
from suite import HERE, OUT, PAIRS, ROWS, bench, cases, prior, sha

AGENTS = ["my-agent", "pi", "openclaw", "hermes"]
NAMES = ["my-agent", "Pi", "OpenClaw", "Hermes"]
KEYS = [f"S{i}" for i in ROWS] + [f"B{i}" for i in PAIRS] + ["R2", "R3", "R4"]


def load(path):
    return json.loads(path.read_text("utf-8"))


def audit(r, key, truth, case):
    calls = r["calls"]
    a = r["agent"]
    seed = key.startswith("R")
    assert r["window"] == (case["window"] if not seed else 64000)
    if r.get("context_window"):
        assert r["window"] == r["context_window"]
    live = [v for v in calls if v["generation"] != "replay" and v.get("input") is not None]
    assert all(v.get("reported_model") == bench.MODEL for v in live)
    answer = (r.get("answer") or "").strip()
    completed = bool(r["ok"] and answer and not r.get("error"))
    cap = any(v.get("output") == 8192 for v in live)
    if completed:
        status = "answer"
    elif r.get("request_limit", True) is not None and len(calls) >= (
        40 if seed else 64 if key.startswith("X") else 32
    ):
        status = "request_limit"
    elif any(v.get("status") == 402 for v in calls):
        status = "balance"
    elif cap and ("truncat" in str(r.get("error")).lower() or live[-1].get("output") == 8192):
        status = "output_limit"
    elif r.get("problem") == "timeout":
        status = "timeout"
    else:
        status = "other"
    trace = []
    seen = set()
    last = set()
    restored = set()
    max_held = 0
    displaced = set()
    confirmed = []
    for i, v in enumerate(calls):
        tags = set(v["notice"])
        raw = set(v["raw_codes"]) if not seed else set(v["codes"])
        # OpenClaw can use the same tools during the checkpoint request.
        aux = v["generation"] == "aux" or (
            a == "openclaw"
            and v["generation"] != "replay"
            and "checkpoint" in tags
            and ("summary" in tags or "summariz" in tags)
            and (
                i + 1 < len(calls)
                and (
                    calls[i + 1]["prior_results"] < v["prior_results"]
                    or len(calls[i + 1]["raw_codes"]) < len(v["raw_codes"])
                )
            )
        )
        phase = "aux" if aux else v["generation"]
        drop = set()
        back = set()
        if not aux and v.get("status") == 200:
            drop = last - raw
            back = raw & displaced
            restored.update(back)
            displaced.update(drop)
            displaced -= raw
            if drop:
                confirmed.append(i + 1)
            last = raw
            seen.update(raw)
            max_held = max(max_held, len(raw))
        keys = [
            "input",
            "output",
            "cached",
            "status",
            "issue",
            "cleared",
            "prior_results",
            "raw_codes",
            "codes",
            "headers",
            "footers",
            "read_saved",
            "notice",
            "seconds",
            "note_starts",
            "emitted",
        ]
        trace.append(
            dict(
                case=key,
                agent=a,
                seq=i + 1,
                phase=phase,
                lost=sorted(drop),
                reappeared=sorted(back),
                **{k: v[k] for k in keys if k in v},
            )
        )
    if seed:
        expected = history(int(key[1:]))[1]
        expected_n = COUNT
        public = None
        fields = answer.upper().split() if completed else []
        strict = len(fields) == COUNT
        pick = list(range(1, COUNT + 1))
    else:
        pick = case["pick"]
        expected_n = len(case["codes"])
        expected = [case["codes"][i - 1] for i in pick]
        fields = answer.upper().split() if completed else []
        strict = bool(re.fullmatch(r"[ABCD](?:\s+[A-F0-9]{10}){3}", answer))
        public = int(bool(fields and fields[0] == truth))
        fields = fields[1:]
    hits = [int(i < len(fields) and f == fields[i]) for i, f in enumerate(expected)]
    score = sum(hits)
    early = hits[0]
    counts = [v["cleared"] for v in trace]
    num_clear = sum(x > y for x, y in zip(counts, [0, *counts], strict=False))
    aux_count = sum(v["phase"] == "aux" for v in trace)
    if a == "my-agent":
        summaries = r.get("context_events", []).count("context.compacted") + r.get(
            "context_events", []
        ).count("context.conversation_compacted")
    elif a == "hermes":
        summaries = r.get("compressions", 0)
    else:
        summaries = 0
        pending = False
        for j, v in enumerate(trace):
            if (
                v["phase"] == "aux"
                and v.get("output")
                and ({"summariz", "summary", "checkpoint"} & set(v["notice"]))
            ):
                pending = True
            elif pending and v["phase"] != "aux":
                # Require raw history reduction or independent summary insertion.
                before = trace[j - 1]
                m = next((z for z in reversed(trace[:j]) if z["phase"] != "aux"), None)
                if m and (
                    v["prior_results"] < m["prior_results"]
                    or v["lost"]
                    or (seed and len(v.get("note_starts", [])) < len(m.get("note_starts", [])))
                    or (a == "openclaw" and v["prior_results"] < before["prior_results"])
                ):
                    summaries += 1
                pending = False
    record = dict(
        case=key,
        agent=a,
        status=status,
        completed=int(completed),
        public=public,
        ids_correct=score,
        ids_total=len(expected),
        all_ids=int(score == len(expected)),
        strict=int(strict),
        joint=int(strict and score == len(expected) and (seed or public == 1)),
        hits="".join(map(str, hits)),
        first=early,
        middle=hits[len(hits) // 2],
        late=hits[-1],
        target_pages=pick,
        window=r["window"],
        pages=expected_n,
        observed=len(seen),
        last_visible=len(last),
        max_visible=max_held,
        returned=len(restored),
        target_returned=len(restored & set(pick)),
        loss_steps=confirmed,
        clearing_steps=num_clear,
        peak_cleared=max(counts or [0]),
        native_saved_calls=max([v["read_saved"] for v in trace] or [0]),
        aux_calls=aux_count,
        summary_events=summaries,
        compressed=int(bool(summaries or num_clear)),
        calls=len(calls),
        replayed=sum(v["phase"] == "replay" for v in trace),
        billed_responses=len(live),
        input=sum(c["input"] for c in live),
        output=sum(c["output"] for c in live),
        total=sum(c["input"] + c["output"] for c in live),
        cached=sum(c["cached"] for c in live),
        peak=max([c["input"] for c in live] or [0]),
        output_cap_hit=int(cap),
        seconds=r["seconds"],
    )
    return record, trace


def main():
    tasks = cases()
    answers = {i: t["answer"] for i, t in prior.records()}
    manifest = load(OUT / "manifest.json")
    for k, c in tasks.items():
        assert sha(c["prompt"].encode()) == manifest[k]["prompt"]
        assert [sha(v.encode()) for v in c["pages"].values()] == manifest[k]["pages"]
        if k.startswith("B"):
            assert manifest[k] == dict(manifest["S" + k[1:]], window=196608)
    scores = []
    traces = []
    for k in KEYS:
        line = []
        for a in AGENTS:
            p = OUT / f"{a}-{k}.json"
            if not p.exists():
                line.append("...")
                continue
            r = load(p)
            assert r["agent"] == a
            if not k.startswith("R"):
                assert r["task"] == manifest[k]["task"]
            v, t = audit(r, k, answers.get(int(k[1:])), tasks.get(k))
            v["record_sha"] = sha(p.read_bytes())
            scores.append(v)
            traces.extend(t)
            line.append(
                f"{v['status'][:2]}:{v['public']}/{v['ids_correct']}|{v['summary_events']}/{v['clearing_steps']}"
            )
        print(k, " ".join(line))
    stats = {}
    for group in "SBR":
        stats[group] = {}
        for a in AGENTS:
            s = [v for v in scores if v["agent"] == a and v["case"][0] == group]
            fields = (
                "joint completed ids_correct ids_total all_ids first middle late compressed "
                "summary_events clearing_steps aux_calls calls billed_responses input output "
                "total cached output_cap_hit"
            ).split()
            if group != "R":
                fields += ["public"]
            stats[group][a] = dict(
                n=len(s), **{field: sum(v[field] for v in s) for field in fields}
            )
    done = len(scores) == len(KEYS) * 4
    dest = HERE if done else OUT / "partial"
    dest.mkdir(exist_ok=True)
    bench.dump(dest / "manifest.json", manifest)
    bench.dump(dest / "summary.json", stats)
    bench.dump(dest / "trace.json", traces)
    with (dest / "per-task.csv").open("w", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=list(scores[0]))
        w.writeheader()
        w.writerows(scores)
    if (HERE / "report.html.in").exists():
        front_scores = {}
        for j in (12, 13, 14):
            key = f"R{j}"
            path = OUT / f"hermes-{key}.json"
            if path.exists():
                front_scores[j - 10] = audit(load(path), key, None, None)[0]
        payload = json.dumps(
            dict(rows=scores, stats=stats, trace=traces, frontScores=front_scores),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        (dest / "comparison.html").write_text(
            (HERE / "report.html.in")
            .read_text("utf8")
            .replace("__DATA__", payload)
            .replace("__POS__", json.dumps(load(HERE / "serialization.json"))),
            encoding="utf8",
        )
    print("complete", len(scores), "/", len(KEYS) * 4)


if __name__ == "__main__":
    main()
