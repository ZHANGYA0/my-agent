"""Paired offline paging verification against an exact pre-change working-tree snapshot."""

from __future__ import annotations

import argparse
import asyncio
import gc
import hashlib
import importlib.util
import json
import statistics
import sys
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FILES = (
    "src/my_agent/tools/result_paging.py",
    "src/my_agent/context/tool_delivery.py",
    "src/my_agent/tools/builtin/results.py",
    "src/my_agent/context/tool_text.py",
    "src/my_agent/context/tool_data_boundary.py",
    "src/my_agent/tools/executor.py",
    "scripts/verify_tool_result_paging.py",
    "tests/fixtures/tool_result_paging_cases.json",
)


def save(path: Path, value: Any) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def hashes() -> dict[str, str]:
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in FILES}


async def functional(output: Path) -> dict[str, Any]:
    from scripts import verify_tool_result_paging as acceptance

    original = acceptance.CountingStore
    stores: list[Any] = []

    class MeasuredStore(original):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.read_calls = 0
            self.read_bytes_total = 0
            stores.append(self)

        async def read_text(self, *args: Any, **kwargs: Any) -> Any:
            self.read_calls += 1
            result = await super().read_text(*args, **kwargs)
            self.read_bytes_total += result.returned_bytes
            return result

    acceptance.CountingStore = MeasuredStore
    try:
        started = time.perf_counter()
        report = await acceptance.verify(output)
        report["elapsed_seconds"] = time.perf_counter() - started
        report["store_io"] = [
            {
                "case": case["case"],
                "save_calls": store.saves,
                "read_calls": store.read_calls,
                "read_bytes": store.read_bytes_total,
            }
            for case, store in zip(report["cases"], stores, strict=True)
        ]
        save(output / "measured-report.json", report)
        return report
    finally:
        acceptance.CountingStore = original


def load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def paired_benchmark(output: Path) -> dict[str, Any]:
    import my_agent.tools.result_paging as current
    from my_agent.context import tool_delivery as current_delivery
    from my_agent.context.tool_text import decode_tool_result, render_tool_result
    from my_agent.domain.models import ModelInputItem, ToolSpec

    plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
    for relative in FILES:
        saved = output / "before-src" / Path(relative).name
        assert hashlib.sha256(saved.read_bytes()).hexdigest() == plan["source_hashes"][relative]
    baseline = load_module("_paging_metadata_before", output / "before-src/result_paging.py")
    original = sys.modules["my_agent.tools.result_paging"]
    try:
        sys.modules["my_agent.tools.result_paging"] = baseline
        before_delivery = load_module(
            "_paging_delivery_before",
            output / "before-src/tool_delivery.py",
        )
    finally:
        sys.modules["my_agent.tools.result_paging"] = original
    # Alternate order in-process: both variants share Python/dependencies/hardware.
    raw = json.dumps(
        {
            "new_unknown_field": [None, True, {"keep": "exact"}],
            "body": "\n".join(f"ROW-{n}: 中文🙂 payload " + "x" * 75 for n in range(3000)),
        },
        ensure_ascii=False,
    )
    single = "首🙂" * 140_000
    versions = [(baseline, before_delivery), (current, current_delivery)]
    jobs: dict[str, list[Any]] = {}
    for index, (paging, delivery) in enumerate(versions):
        view = paging.ResultView.from_text(raw)
        giant = paging.ResultView.from_text(single)
        fits = paging.result_fits("fixture")
        cursor = view.cursor("ref", view.starts[900])
        spec = ToolSpec(name="fixture", description="offline", input_schema={"type": "object"})
        item = ModelInputItem.tool_result("origin", "fixture", raw)
        small = ModelInputItem.tool_result("origin", "fixture", '{"value":42,"content":"exact"}')
        run_id = UUID("00000000-0000-0000-0000-000000000001")
        actions = {
            "build_readable_view": lambda p=paging: p.ResultView.from_text(raw),
            "first_delivery": lambda d=delivery, i=item, r=run_id, s=spec: d.project_tool_result(
                i, r, s
            ),
            "inline_delivery": lambda d=delivery, i=small, r=run_id, s=spec: d.project_tool_result(
                i, r, s
            ),
            "read_100_lines": lambda p=paging, v=view, f=fits: p.read_page(v, "ref", f),
            "cursor_read": lambda p=paging, v=view, f=fits, c=cursor: p.read_page(
                v, "ref", f, cursor=c
            ),
            "huge_single_line": lambda p=paging, v=giant, f=fits: p.read_page(v, "ref", f),
            "search": lambda p=paging, v=view, f=fits: p.search_page(
                v, "ref", "ROW-1200", f, max_matches=1
            ),
        }
        for name, action in actions.items():
            jobs.setdefault(name, [None, None])[index] = action

    results: dict[str, Any] = {}
    for name, actions in jobs.items():
        for action in actions:
            for _ in range(3):
                action()
        samples: list[list[float]] = [[], []]
        cpu_samples: list[list[float]] = [[], []]
        for iteration in range(31):
            for index in [0, 1] if iteration % 2 == 0 else [1, 0]:
                gc.collect()
                cpu_started = time.process_time_ns()
                started = time.perf_counter_ns()
                actions[index]()
                samples[index].append((time.perf_counter_ns() - started) / 1_000_000)
                cpu_samples[index].append((time.process_time_ns() - cpu_started) / 1_000_000)
        memory: list[int] = []
        for action in actions:
            peaks: list[int] = []
            for _ in range(3):
                gc.collect()
                tracemalloc.start()
                action()
                peaks.append(tracemalloc.get_traced_memory()[1])
                tracemalloc.stop()
            memory.append(int(statistics.median(peaks)))
        timing: list[dict[str, Any]] = [
            {
                "median_ms": statistics.median(s),
                "p95_ms": sorted(s)[29],
                "samples_ms": s,
                "cpu_median_ms": statistics.median(cpu_samples[index]),
                "cpu_samples_ms": cpu_samples[index],
            }
            for index, s in enumerate(samples)
        ]
        before, after = timing
        # Predeclared noise tolerance, not a claim that every individual sample is faster.
        median_limit = max(before["median_ms"] * 1.15, before["median_ms"] + 0.20)
        p95_limit = max(before["p95_ms"] * 1.25, before["p95_ms"] + 0.50)
        memory_limit = max(memory[0] * 1.05, memory[0] + 8192)
        results[name] = {
            "before": before,
            "after": after,
            "peak_bytes": memory,
            "median_limit_ms": median_limit,
            "p95_limit_ms": p95_limit,
            "memory_limit_bytes": memory_limit,
            "passed": after["median_ms"] <= median_limit
            and after["p95_ms"] <= p95_limit
            and memory[1] <= memory_limit,
        }
    # Logical contents, saved view and old cursors must stay identical.
    assert baseline.ResultView.from_text(raw).text == current.ResultView.from_text(raw).text
    for paging, _ in versions:
        view = paging.ResultView.from_text(raw)
        old_cursor = baseline.ResultView.from_text(raw).cursor("ref", view.starts[900])
        assert view.position("ref", old_cursor) == view.starts[900]
    before_small = jobs["inline_delivery"][0]().content
    after_small = jobs["inline_delivery"][1]().content
    assert before_small == after_small
    assert decode_tool_result(after_small) == {"value": 42, "content": "exact"}

    def unlimited(value: Any) -> bool:
        return True

    page_before = baseline.read_page(baseline.ResultView.from_text(raw), "ref", unlimited)
    page_after = current.read_page(current.ResultView.from_text(raw), "ref", unlimited)
    assert page_before.items() <= page_after.items()
    return {
        "tasks": results,
        "all_passed": all(row["passed"] for row in results.values()),
        "before_after_page_meta": [
            {k: v for k, v in page.items() if k != "content"} for page in (page_before, page_after)
        ],
        "same_content_metadata_char_overhead": len(render_tool_result(page_after))
        - len(render_tool_result(page_before)),
        "note": "Local microbenchmarks, not LLM capability or universal latency guarantees.",
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("before", "after", "benchmark"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--label", default="isolated")
    args = parser.parse_args()
    output = args.output.resolve()
    if not args.label.replace("-", "").isalnum():
        raise ValueError("Verification label must be alphanumeric with optional hyphens")
    if args.phase == "benchmark":
        report = paired_benchmark(output)
        report["source_hashes"] = hashes()
        report["completed_at"] = datetime.now(UTC).isoformat()
        save(output / f"benchmark-{args.label}.json", report)
        print(
            json.dumps(
                {
                    name: {
                        "before_ms": row["before"]["median_ms"],
                        "after_ms": row["after"]["median_ms"],
                        "before_p95": row["before"]["p95_ms"],
                        "after_p95": row["after"]["p95_ms"],
                        "passed": row["passed"],
                    }
                    for name, row in report["tasks"].items()
                }
            )
        )
        if not report["all_passed"]:
            raise SystemExit(1)
        return
    if args.phase == "before":
        output.mkdir(parents=True, exist_ok=False)
        (output / "before-src").mkdir()
        for name in FILES:
            (output / "before-src" / Path(name).name).write_bytes((ROOT / name).read_bytes())
        save(
            output / "plan.json",
            {
                "started_at": datetime.now(UTC).isoformat(),
                "source_hashes": hashes(),
                "model_calls": 0,
                "external_requests": 0,
                "python": sys.version,
                "timing_gate": "31 alternating paired samples; median <= max(1.15x,+0.20ms); "
                "p95 <= max(1.25x,+0.50ms); peak <= max(1.05x,+8192 bytes).",
            },
        )
        report = await functional(output / "before")
        print(
            json.dumps(
                {"phase": "before", "cases": report["cases"], "store_io": report["store_io"]}
            )
        )
        return
    before = json.loads((output / "before/measured-report.json").read_text(encoding="utf-8"))
    after = await functional(output / f"after-{args.label}")
    comparisons: list[dict[str, Any]] = []
    for old, new, old_io, new_io in zip(
        before["cases"], after["cases"], before["store_io"], after["store_io"], strict=True
    ):
        row = {
            "case": old["case"],
            "before_read_pages": old["read_pages"],
            "after_read_pages": new["read_pages"],
            "before_search_pages": old["search_pages"],
            "after_search_pages": new["search_pages"],
            "before_io": old_io,
            "after_io": new_io,
            "same_saved_bytes": old["source_sha256"] == new["source_sha256"],
            "passed": old["source_sha256"] == new["source_sha256"]
            and new["read_pages"] <= old["read_pages"]
            and new["search_pages"] <= old["search_pages"]
            and new_io["save_calls"] <= old_io["save_calls"]
            and new_io["read_calls"] <= old_io["read_calls"]
            and new_io["read_bytes"] <= old_io["read_bytes"],
        }
        comparisons.append(row)
    benchmark = paired_benchmark(output)
    report = {
        "completed_at": datetime.now(UTC).isoformat(),
        "source_hashes": hashes(),
        "functional_comparison": comparisons,
        "benchmark": benchmark,
        "passed": all(row["passed"] for row in comparisons) and benchmark["all_passed"],
    }
    save(output / f"comparison-{args.label}.json", report)
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "functional_comparison": comparisons,
                "timing": {
                    name: {
                        "before_median_ms": r["before"]["median_ms"],
                        "after_median_ms": r["after"]["median_ms"],
                        "passed": r["passed"],
                    }
                    for name, r in benchmark["tasks"].items()
                },
            }
        )
    )
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
