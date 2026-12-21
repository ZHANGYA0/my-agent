"""LongBench v2 with delayed page-identifier checks, small and large context windows."""

import concurrent.futures as cf
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "long-paired-2026-12-20"))
import run as prior  # noqa: E402
from run import bench, sha  # noqa: E402

OUT = bench.BASE / "compact64-1220"
ROWS = (15, 118, 278, 370, 38, 99, 109, 114, 210, 216)
PAIRS = (15, 118, 278, 370)
prior.LONG_ROWS = ROWS


def make(i, row, window, *, hard_only=True):
    text = row["context"]
    parts = []
    while len(text) > 19500:
        end = text.rfind("\n", 17000, 19500) + 1 or text.rfind(" ", 17000, 19500) + 1 or 19500
        parts.append(text[:end])
        text = text[end:]
    parts.append(text)
    assert "".join(parts) == row["context"] and (not hard_only or row["difficulty"] == "hard")
    n = len(parts)
    pick = [2 + i % 2, n // 2 + 1, n - 1]
    codes = [sha(f"{row['_id']}|rev|{j}".encode())[:10].upper() for j in range(1, n + 1)]
    pages = [f"Revision ID: {code}\n{part}" for code, part in zip(codes, parts, strict=True)]
    pages[-1] += "\n\nEND OF SOURCE\nAudit pages in required order: " + ", ".join(map(str, pick))
    q = row["question"] + "\n" + "\n".join(k + ". " + row["choice_" + k] for k in "ABCD")
    c = prior.make(row["_id"], q, pages)
    c["prompt"] = c["prompt"].replace(
        "Return only the requested answer, with no explanation, prefix or Markdown.",
        "Each page header has a Revision ID. The final page contains the audit list of "
        "three page numbers. "
        "After reading all pages, give the correct option for the question below, then "
        "the three exact Revision IDs requested by the audit list in order. "
        "You may re-read files. Output only four space-separated fields: the option "
        "letter (A, B, C or D) and three IDs, without explanation or Markdown.",
    )
    c.update(window=window, codes=codes, pick=pick, max_calls=32, timeout=720)
    return c


def cases():
    rows = dict(prior.records())
    return {
        f"{prefix}{i}": make(i, rows[i], w)
        for prefix, w, ii in (("S", 64000, ROWS), ("B", 196608, PAIRS))
        for i in ii
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tasks = cases()
    manifest = {
        k: dict(
            task=c["task"],
            window=c["window"],
            pick=c["pick"],
            pages=[sha(b.encode()) for b in c["pages"].values()],
            prompt=sha(c["prompt"].encode()),
            chars=sum(map(len, c["pages"].values())),
        )
        for k, c in tasks.items()
    }
    target = OUT / "manifest.json"
    if target.exists():
        assert json.loads(target.read_text("utf8")) == manifest
    else:
        bench.dump(target, manifest)
    ids = sys.argv[1].split(",") if sys.argv[1] != "all" else list(tasks)
    agents = sys.argv[2:] or bench.AGENTS
    if ids == ["X15", "X118"]:
        assert agents == ["openclaw"]
        for k in ids:
            tasks[k] = dict(tasks["S" + k[1:]], max_calls=64)
    print(ids, agents, flush=True)
    if agents == ["prepare"]:
        return
    assert bench.KEY and set(agents) <= set(bench.AGENTS)

    def lane(a):
        for k in ids:
            p = OUT / f"{a}-{k}.json"
            if p.exists():
                continue
            try:
                p.with_suffix(".started").touch(exist_ok=False)
            except FileExistsError:
                continue
            r = bench.launch(a, tasks[k])
            bench.dump(p, r)
            calls = r["calls"]
            print(
                a,
                k,
                r["ok"],
                r["seconds"],
                len(calls),
                r.get("context_window"),
                r.get("compressions"),
                r.get("session_compactions"),
                max([v.get("cleared", 0) for v in calls] or [0]),
                sum(v.get("generation") == "aux" for v in calls),
                str(r.get("problem") or r.get("error") or "")[:150],
                flush=True,
            )
            if (
                not calls
                or any(v.get("status") == 402 for v in calls)
                or (r.get("context_window") and r["context_window"] != tasks[k]["window"])
            ):
                break

    with cf.ThreadPoolExecutor(max_workers=len(agents)) as ex:
        list(ex.map(lane, agents))


if __name__ == "__main__":
    main()
