"""Check per-item scores independently against a locally saved GAIA reference scorer."""

import hashlib
import io
import json
import runpy
from contextlib import redirect_stdout

import pyarrow.parquet as pq
from bench import BASE, DATA

# https://huggingface.co/spaces/gaia-benchmark/leaderboard/raw/main/scorer.py
SCORER_SHA = "0d44c07f3046eec521697c22e3eaca8719cc81e422a8eaf32695c5f22bdac6e2"


def main():
    path = BASE / "reference_scorer.py"
    if hashlib.sha256(path.read_bytes()).hexdigest() != SCORER_SHA:
        raise ValueError("The GAIA scorer differs from the reviewed version.")
    score = runpy.run_path(str(path))["question_scorer"]
    gold = {
        r["task_id"]: r["Final answer"]
        for r in pq.read_table(
            DATA / "metadata.parquet", columns=["task_id", "Final answer"]
        ).to_pylist()
    }
    rows = json.loads((BASE / "scores.json").read_text("utf8"))
    for row in rows:
        folder = "core" if row["agent"] == "my-agent" else "first"
        file = BASE / folder / f"{row['agent']}-{row['row']}.json"
        rec = json.loads(file.read_text("utf8"))
        with redirect_stdout(io.StringIO()):
            match = score((rec.get("answer") or "").strip(), gold[row["task"]])
        if bool(match and rec["ok"]) != row["correct"]:
            raise ValueError(file.name)
    print(f"GAIA reference scorer agrees on {len(rows)} rows")


if __name__ == "__main__":
    main()
