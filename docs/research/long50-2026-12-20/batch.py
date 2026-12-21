"""50 independent LongBench-v2 documents. No limit on provider requests."""

import concurrent.futures as cf
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "compact-paired-2026-12-20"))
import suite  # noqa: E402
from suite import bench, prior, sha  # noqa: E402

OUT = bench.BASE / "long50-1220"
ROWS = (
    *suite.ROWS,
    230,
    421,
    364,
    445,
    224,
    125,
    145,
    188,
    437,
    8,
    41,
    383,
    489,
    356,
    288,
    106,
    476,
    310,
    261,
    235,
    207,
    248,
    265,
    239,
    197,
    309,
    50,
    72,
    55,
    61,
    36,
    490,
    444,
    366,
    254,
    130,
    173,
    473,
    177,
    404,
)
AGENTS = ("openclaw", "hermes", "my-agent", "pi")
prior.LONG_ROWS = ROWS


def prepare():
    OUT.mkdir(exist_ok=True, parents=True)
    manifest = {}
    tasks = {}
    for i, r in prior.records():
        key = f"S{i}"
        case = suite.make(i, r, 64000, hard_only=False)
        case.update(max_calls=None, timeout=2400)
        manifest[key] = dict(
            task=r["_id"],
            domain=r["domain"],
            category=r["sub_domain"],
            difficulty=r["difficulty"],
            length=r["length"],
            chars=len(r["context"]),
            source=sha(r["context"].encode()),
            question=sha(r["question"].encode()),
            prompt=sha(case["prompt"].encode()),
            pages=[sha(x.encode()) for x in case["pages"].values()],
            pick=case["pick"],
        )
        tasks[key] = case
    for field in ("task", "source", "question"):
        assert len(tasks) == len({m[field] for m in manifest.values()}) == 50, field
    prev = json.loads((suite.HERE / "manifest.json").read_text("utf8"))
    for i in suite.ROWS:
        k = f"S{i}"
        assert all(manifest[k][u] == prev[k][u] for u in ("prompt", "pages", "task"))
    path = OUT / "manifest.json"
    if path.exists():
        assert json.loads(path.read_text("utf8")) == manifest
    else:
        bench.dump(path, manifest)
    print(
        "verified:",
        len(tasks),
        "unique sources, questions & IDs",
        sum(len(x["pages"]) for x in tasks.values()),
        "pages per agent",
        flush=True,
    )
    return {f"S{i}": tasks[f"S{i}"] for i in ROWS}


def interrupted(r):
    if not any(c.get("status") == 402 for c in r["calls"]):
        return False
    # A completed answer remains valid if only a follow-up auxiliary request failed.
    return not (
        r.get("ok")
        and r.get("answer")
        and not r.get("error")
        and all(c["generation"] == "aux" for c in r["calls"] if c["status"] == 402)
    )


def archive_billing_interruptions(tasks):
    """Only after stopping the earlier batch and restoring the same provider."""
    for a in AGENTS:
        for key in tasks:
            path = OUT / f"{a}-{key}.json"
            if not path.exists():
                continue
            r = json.loads(path.read_text("utf8"))
            if not interrupted(r):
                continue
            assert r["agent"] == a and r["task"] == tasks[key]["task"]
            archive = OUT / "billing-interrupted" / f"{a}-{key}-{time.time_ns()}"
            archive.mkdir(parents=True, exist_ok=False)
            for ext in (".progress", ".json", ".started"):
                item = path.with_suffix(ext)
                if item.exists():
                    item.rename(archive / item.name)
            print("Archived provider interruption", a, key, flush=True)


def main():
    tasks = prepare()
    if "prepare" in sys.argv:
        return
    if "--resume-billing" in sys.argv:
        archive_billing_interruptions(tasks)
        sys.argv.remove("--resume-billing")
    assert bench.KEY and not os.getenv("PAIRED_VARIANT")
    stop = threading.Event()
    lanes = [int(n) for n in (sys.argv[1] if len(sys.argv) > 1 else "2,2,2,2").split(",")]
    assert len(lanes) == len(AGENTS)

    def run(agent, k):
        path = OUT / f"{agent}-{k}.json"
        now = time.time()
        claim = path.with_suffix(".started")
        try:
            claim.touch(exist_ok=False)
        except FileExistsError:
            return

        def obs(idx, c):
            if c["status"] == 402:
                stop.set()
            with path.with_suffix(".progress").open("a", encoding="utf8") as f:
                f.write(
                    json.dumps(
                        [
                            idx,
                            c["status"],
                            c.get("input"),
                            c.get("output"),
                            c.get("cached"),
                            c.get("generation"),
                            c["seconds"],
                            len(c["headers"]),
                            len(c["footers"]),
                            c["cleared"],
                        ]
                    )
                    + "\n"
                )

        print("start", agent, k, datetime.now().isoformat(timespec="seconds"), flush=True)
        try:
            result = bench.launch(agent, dict(tasks[k], observe=obs))
            result.update(start=now, end=time.time())
            tmp = path.with_suffix(".writing")
            bench.dump(tmp, result)
            tmp.replace(path)
            calls = result["calls"]
            print(
                "done",
                agent,
                k,
                len(calls),
                result["ok"],
                result["seconds"],
                str(result.get("error") or result.get("problem") or "")[:80],
                flush=True,
            )
            if (
                not calls
                or any(c["status"] == 402 for c in calls)
                or result.get("context_window", 64000) != 64000
            ):
                stop.set()
        except Exception as err:
            print("worker error", agent, k, type(err).__name__, flush=True)
            stop.set()
            raise

    def lane(agent):
        while not stop.is_set():
            if (OUT / "pause").exists():
                return
            remaining = [k for k in tasks if not (OUT / f"{agent}-{k}.started").exists()]
            if not remaining:
                return
            limits = lanes
            if (OUT / "lanes.json").exists():
                limits = json.loads((OUT / "lanes.json").read_text("utf8"))
            active = sum(
                1 for f in OUT.glob(agent + "-S*.started") if not f.with_suffix(".json").exists()
            )
            if active >= limits[AGENTS.index(agent)]:
                time.sleep(6)
                continue
            if sum(x > 0 for x in lanes) == 4:
                first = next(
                    (
                        i
                        for i, k in enumerate(tasks)
                        if any(not (OUT / f"{a}-{k}.json").exists() for a in AGENTS)
                    ),
                    len(tasks),
                )
                if list(tasks).index(remaining[0]) > first + 5:
                    time.sleep(10)
                    continue
            run(agent, remaining[0])

    with cf.ThreadPoolExecutor(sum(lanes)) as ex:
        futures = [ex.submit(lane, a) for a, n in zip(AGENTS, lanes, strict=True) for _ in range(n)]
        for f in cf.as_completed(futures):
            f.result()


if __name__ == "__main__":
    main()
