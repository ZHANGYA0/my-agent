"""Offline evidence diagnostic. No model calls, no changes to the primary scores."""

import asyncio
import csv
import json
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from batch import HERE, OUT, prior, sha, suite

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.instructions import InstructionAssembler
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelProviderCapabilities, ModelResponse, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class Reader:
    """Scripted decisions for this dataset only. No page map or answers supplied."""

    name = "local-probe"
    capabilities = ModelProviderCapabilities(tool_calling=True, reasoning_effort=True)

    def __init__(self, mode):
        self.mode = mode
        self.targets = []
        self.recovered = []
        self.requests = 0
        self.masked = 0

    async def generate(self, request):
        self.requests += 1
        results = [x for x in request.items if x.kind == "tool_result"]
        assert not any(x.is_error for x in results)
        if self.targets:
            # Concurrent reads may finish out of order. Check the call and
            # the page label independently, then assemble in the requested order.
            by_call = {x.call_id: x for x in results}
            for page in self.targets:
                x = by_call[f"verify{page}"]
                body = x.content
                match = re.search(
                    r"Page (\d+) of \d+\r?\n(?:2: )?Revision ID: ([A-F0-9]{10})", body
                )
                assert match and int(match[1]) == page, x.call_id
                self.recovered.append((int(match[1]), match[2]))
            return ModelResponse(final_text="Probe finished")
        latest = results[-1].content if results else ""
        if "Audit pages in required order:" not in latest:
            path = (
                re.search(r"Next file: (page-[a-f0-9]+\.txt)\s*$", latest)[1]
                if results
                else "start.txt"
            )
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id=f"r{self.requests}", name="read_text_file", arguments={"path": path}
                    )
                ]
            )

        # The initial pass has exactly one read per file in page order.
        self.targets = [
            int(s)
            for s in re.search(r"Audit pages in required order: ([0-9, ]+)", latest)[1].split(",")
        ]
        paths = {x.call_id: x.arguments["path"] for x in request.items if x.kind == "tool_call"}
        calls = []
        for page in self.targets:
            source = results[page - 1]
            path = paths[source.call_id]
            cleared = "old_tool_result_cleared" in source.content
            if cleared:
                self.masked += 1
                meta = decode_tool_result(source.content)
                assert meta["source"]["path"] == path and meta["recoverable"]
            if self.mode == "saved" and cleared:
                name = "tool_result_read"
                args = {"ref": meta["result_ref"], "start_line": 1, "limit": 2}
            else:
                name = "read_text_file"
                args = {"path": path, "start_line": 1, "line_count": 2}
            calls.append(ToolCall(call_id=f"verify{page}", name=name, arguments=args))
        return ModelResponse(tool_calls=calls)


async def probe(case, mode):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, text in case["pages"].items():
            (root / name).write_bytes(text.encode())
        provider = Reader(mode)
        store = InMemoryEventStore()
        saved = LocalToolResultStore(root / "saved")
        reg = ToolRegistry(
            [
                ReadTextFileTool(),
                ReadToolResultTool(saved, store),
                SearchToolResultTool(saved, store),
            ]
        )
        rt = AgentLoop(
            provider=provider,
            instruction_assembler=InstructionAssembler(skills_enabled=False),
            context_builder=DefaultContextBuilder(),
            registry=reg,
            executor=DefaultToolExecutor(reg, result_store=saved),
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(
                workspace=root,
                max_turns=200,
                max_output_tokens_per_call=8192,
                reasoning_effort="high",
                model_context_window_tokens=64000,
            ),
        )
        result = await AgentService(rt, store).start(
            case["prompt"], model="deepseek-flash", instructions=""
        )
        assert result.state.status.value == "completed", result.state.error
        assert provider.requests == len(case["pages"]) + 2
        assert provider.recovered == [(j, case["codes"][j - 1]) for j in case["pick"]]
        return {"masked_targets": provider.masked, "verified": len(provider.recovered)}


def spans(calls, key, page):
    out = []
    for n, call in enumerate(calls, 1):
        if page in call[key]:
            if out and out[-1][1] == n - 1:
                out[-1][1] = n
            else:
                out.append([n, n])
    return out


async def main():
    manifest = json.loads((HERE / "manifest.json").read_text("utf8"))
    with (HERE / "per-task.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = {r["case"]: r for r in csv.DictReader(f) if r["agent"] == "my-agent"}
    assert len(rows) == 50
    groups = Counter()
    bad = set()
    for key, r in rows.items():
        path = OUT / f"my-agent-{key}.json"
        assert sha(path.read_bytes()) == r["record_sha256"]
        x = json.loads(path.read_text("utf8"))
        hit = any(c["read_saved"] for c in x["calls"])
        assert hit == bool(int(r["native_saved_calls"]))
        outcome = (
            "no_submission"
            if r["completed"] == "0"
            else ("ids_ok" if r["all_ids"] == "1" else "ids_error")
        )
        groups[f"{'saved' if hit else 'no_saved'}_{outcome}"] += 1
        if r["public"] == "1" and outcome == "ids_error":
            bad.add(key)
    assert bad == {"S50", "S55", "S197"}
    details = {}
    prior.LONG_ROWS = (50, 55, 197, 309)
    for i, row in prior.records():
        key = f"S{i}"
        case = suite.make(i, row, 64000, hard_only=False)
        meta = manifest[key]
        assert sha(case["prompt"].encode()) == meta["prompt"]
        assert [sha(p.encode()) for p in case["pages"].values()] == meta["pages"]
        record = json.loads((OUT / f"my-agent-{key}.json").read_text("utf8"))
        assert record["task"] == meta["task"] and not record["context_events"]
        cc = record["calls"]
        assert all(c["generation"] == "main" and not c["read_saved"] for c in cc)
        audit = next(j for j, c in enumerate(cc, 1) if len(meta["pages"]) in c["footers"])
        option, *submitted = record["answer"].split()
        assert option == row["answer"] and len(submitted) == 3
        answer_pages = []
        for value in submitted:
            hits = [
                p
                for p, body in enumerate(case["pages"].values(), 1)
                if value.lower() in body.lower()
            ]
            assert len(hits) <= 1
            answer_pages.append(hits[0] if hits else None)
        details[key] = dict(
            audit=audit,
            final=len(cc),
            requested=case["pick"],
            submitted_source=answer_pages,
            extra_tokens=sum(c["input"] + c["output"] for c in cc[audit:]),
            audit_footer=spans(cc, "footers", len(meta["pages"])),
            target_spans={
                j: {k: spans(cc, k, j) for k in ("raw_codes", "codes")} for j in case["pick"]
            },
            offline={mode: await probe(case, mode) for mode in ("file", "saved")},
        )
        print(key, answer_pages, details[key]["offline"])
    assert len(details) == 4
    (HERE / "audit-diagnosis.json").write_text(
        json.dumps(dict(groups=groups, cases=details), indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    asyncio.run(main())
