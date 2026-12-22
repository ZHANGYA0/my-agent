"""Fresh run of the three previously failed ID checks. Keep the original results immutable."""

import json
import os
from concurrent.futures import ThreadPoolExecutor

import batch
from batch import bench

KEYS = ("S197", "S50", "S55")
OUT = batch.OUT.parent / "long50-digest-check"


def run(key, case):
    path = OUT / f"my-agent-{key}.json"
    path.with_suffix(".started").touch(exist_ok=False)
    files = list(case["pages"])
    seen = set()

    def history(handler, data, entry):
        # Metadata only, never modify, replay or save a provider request.
        digests, originals, actions = [], [], []
        for item in data["input"]:
            if item.get("type") == "function_call" and item["call_id"] not in seen:
                seen.add(item["call_id"])
                args = str(item.get("arguments", ""))
                page = next((i for i, f in enumerate(files, 1) if f in args), None)
                actions.append([item.get("name"), page])
            if item.get("type") == "function_call_output":
                output = str(item["output"])
                if "old_tool_result_cleared" not in output:
                    originals.append(output)
                elif (
                    "current_context_view: summarized" in output or "delivery: summarized" in output
                ):
                    digests.append(output)
        for name, texts in (("digest_ids", digests), ("original_ids", originals)):
            entry[name] = [i for i, v in enumerate(case["codes"], 1) if any(v in t for t in texts)]
        entry.update(
            digests=len(digests),
            actions=actions,
            audit_visible="Audit pages in required order" in str(data["input"]),
        )
        return False

    def progress(idx, c):
        with path.with_suffix(".progress").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(dict(idx=idx, **c)) + "\n")
        print(
            key,
            idx,
            c["status"],
            c["generation"],
            c.get("digests"),
            c.get("input"),
            c.get("output"),
            flush=True,
        )

    result = bench.launch("my-agent", dict(case, observe=progress, history_hook=history))
    bench.dump(path, result)
    print("done", key, result["ok"], result["seconds"], flush=True)


if __name__ == "__main__":
    assert bench.KEY and not os.getenv("PAIRED_VARIANT")
    tasks = batch.prepare()
    OUT.mkdir(exist_ok=True)
    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(run, key, tasks[key]) for key in KEYS]
        for job in jobs:
            job.result()
