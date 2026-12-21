"""Repeat all 50 tasks without using any outputs from the three-case pilot."""

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout

import batch
import rerun_digest
from batch import bench

OUT = batch.OUT.parent / "long50-full-digest"


def fingerprint():
    sources = sorted((bench.ROOT / "src/my_agent").rglob("*.py"))
    sources += [bench.RUNNER / s for s in ("bench.py", "worker.py")]
    return {str(p.relative_to(bench.ROOT)): batch.sha(p.read_bytes()) for p in sources}


def blocked(result):
    return not result["ok"] and any(c["status"] in (402, 429) for c in result["calls"])


def archive(tasks):
    keep = {}
    for key in tasks:
        path = OUT / f"my-agent-{key}.json"
        if not path.exists():
            continue
        result = json.loads(path.read_text("utf8"))
        assert result["task"] == tasks[key]["task"] and result["agent"] == "my-agent"
        if not blocked(result):
            keep[key] = batch.sha(path.read_bytes())
            continue
        dest = OUT / "interrupted" / f"{key}-{time.time_ns()}"
        dest.mkdir(parents=True, exist_ok=False)
        for ext in (".started", ".progress", ".json"):
            item = path.with_suffix(ext)
            if item.exists():
                assert item.resolve().parent == OUT.resolve() and dest.resolve().is_relative_to(
                    OUT.resolve()
                )
                item.rename(dest / item.name)
        print("Archived", key)
    bench.dump(OUT / f"checkpoint-{time.time_ns()}.json", keep)
    print("Preserved", len(keep), "remaining", len(tasks) - len(keep))


def main():
    assert bench.KEY and not os.getenv("PAIRED_VARIANT") and bench.MODEL == "deepseek-flash"
    tasks = batch.prepare()
    assert len(tasks) == 50 and all(t["max_calls"] is None for t in tasks.values())
    OUT.mkdir(exist_ok=True)
    rerun_digest.OUT = OUT
    snapshot = OUT / "sources.json"
    if snapshot.exists():
        assert json.loads(snapshot.read_text("utf8")) == fingerprint()
    else:
        bench.dump(snapshot, fingerprint())
    if "--archive-only" in sys.argv:
        archive(tasks)
        return
    for path in OUT.glob("checkpoint-*.json"):
        for key, digest in json.loads(path.read_text("utf8")).items():
            assert batch.sha((OUT / f"my-agent-{key}.json").read_bytes()) == digest
    limit = OUT / "lanes.txt"
    if not limit.exists():
        limit.write_text("8", encoding="utf8")
    stop = threading.Event()
    lock = threading.Lock()
    remaining = iter(k for k in tasks if not (OUT / f"my-agent-{k}.json").exists())

    def lane(index):
        while not stop.is_set():
            with lock:
                if (OUT / "pause").exists():
                    return
                if index < int(limit.read_text("utf-8-sig").strip()):
                    key = next(remaining, None)
                    if not key:
                        stop.set()
                        return
                else:
                    key = None
            if not key:
                time.sleep(2)
                continue
            start = time.time()
            try:
                print("start", key, start, flush=True)
                rerun_digest.run(key, tasks[key])
                file = OUT / f"my-agent-{key}.json"
                r = json.loads(file.read_text("utf8"))
                r.update(start=start, end=time.time())
                temp = file.with_suffix(".writing")
                bench.dump(temp, r)
                temp.replace(file)
                if not r["calls"] or any(c["status"] in (401, 402, 403, 429) for c in r["calls"]):
                    stop.set()
                print("finished", key, r["ok"], r["seconds"], flush=True, file=sys.stderr)
            except Exception:
                stop.set()
                raise

    with (OUT / "progress.log").open("a", encoding="utf8") as f, redirect_stdout(f):
        with ThreadPoolExecutor(12) as pool:
            list(pool.map(lane, range(12)))
    assert json.loads(snapshot.read_text("utf8")) == fingerprint()
    print("records", len(list(OUT.glob("my-agent-S*.json"))))


if __name__ == "__main__":
    main()
