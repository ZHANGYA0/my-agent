"""One supplementary rerun for a stream failure. Never overwrite the primary records."""

import json

from batch import HERE, OUT, bench, prepare, prior, sha


def read(path):
    return json.loads(path.read_text("utf8"))


def main():
    from analyse import audit

    key, agent = "S473", "my-agent"
    tasks = prepare()
    p = OUT / f"{agent}-{key}.json"
    source = read(p)
    assert not source["ok"] and source["calls"][-1]["issue"] == "ReadError"
    assert "response.completed" in source["error"]
    verify = OUT / "stream-check"
    verify.mkdir(exist_ok=True)
    path = verify / p.name
    if not path.exists():
        path.with_suffix(".started").touch(exist_ok=False)
        r = bench.launch(agent, tasks[key])
        bench.dump(path, r)
    truth = next(v["answer"] for i, v in prior.records() if i == 473)

    def get(file):
        record = read(file)
        assert record["task"] == tasks[key]["task"] and record["agent"] == agent
        metrics, trace = audit(record, key, truth, tasks[key])
        if file == p:
            metrics["status"] = "stream_failure"
        return {"sha256": sha(file.read_bytes()), "result": metrics, "calls": trace}

    result = {"main": get(p), "diagnostic": get(path)}
    bench.dump(HERE / "stream-check.json", result)
    print(
        [
            (
                k,
                v["result"]["status"],
                v["result"]["public"],
                v["result"]["ids_correct"],
                v["result"]["calls"],
            )
            for k, v in result.items()
        ]
    )


if __name__ == "__main__":
    main()
