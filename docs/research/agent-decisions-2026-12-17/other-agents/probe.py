"""Run the pinned result-handling probes from the my-agent project environment."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import runpy
import subprocess
import sys
import tempfile
import textwrap
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CACHE = ROOT / "workspace/agent-evidence-20261217"
PINS = json.loads((HERE / "pins.json").read_text(encoding="utf8"))


def verify():
    for name, sha in PINS["files"].items():
        p = CACHE / name
        if not p.exists():
            k, rel = name.split("/", 1)
            url = f"https://raw.githubusercontent.com/{PINS['repos'][k]}/{rel}"
            with urllib.request.urlopen(url, timeout=25) as res:
                data = res.read()
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(name)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        if hashlib.sha256(p.read_bytes()).hexdigest() != sha:
            raise ValueError(name)


def lines(name, first, last):
    return (
        "\n".join((CACHE / name).read_text(encoding="utf8").splitlines()[first - 1 : last]) + "\n"
    )


def smol():
    import requests

    source = "m/src/smolagents/default_tools.py"
    ns = {"Tool": object}
    exec(lines(source, 162, 248) + lines(source, 491, 546), ns)
    visit = ns["VisitWebpageTool"]()
    url = "https://example.org/data"

    def response(code, body):
        r = requests.Response()
        r.url = url
        r.status_code = code
        r.reason = "Bad Request" if code == 400 else "OK"
        r._content = body.encode()
        r.encoding = "utf-8"
        return r

    def read(code, body):
        with patch.object(requests, "get", return_value=response(code, body)):
            return visit.forward(url)

    errors = [read(400, s) for s in ['{"error":"ERR_MISSING"}', '{"error":"ERR_EXPIRED"}']]
    assert errors[0] == errors[1] and "ERR_" not in errors[0]
    a = read(200, "x" * 40100 + "FINAL-CLAUSE-71")
    b = read(200, "x" * 40100 + "FINAL-CLAUSE-72")
    assert a == b and "FINAL-CLAUSE" not in a and "truncated" in a
    assert "FINAL-CLAUSE-71" in read(200, "x" * 100 + "FINAL-CLAUSE-71")
    with patch.dict(os.environ, {"SERPAPI_API_KEY": "unused"}):
        search = ns["GoogleSearchTool"]()

    def query(obj):
        with patch.object(requests, "get", return_value=response(200, json.dumps(obj))):
            try:
                return search.forward("spring")
            except Exception as exc:
                return str(exc)

    outputs = [query(x) for x in [{"error": "quota exhausted"}, {"error": "invalid field"}, {}]]
    assert len(set(outputs)) == 1 and "No results" in outputs[0]
    return {
        "S1": errors,
        "S2": {
            "limit": visit.max_output_length,
            "different_tail_same_output": a == b,
            "last_chars": a[-78:],
        },
        "S3": {"http_200_no_organic_key": outputs},
    }


def aider():
    edit = "a/aider/coders/editblock_coder.py"
    base = "a/aider/coders/base_coder.py"
    ns = {"os": os, "Path": Path}
    exec(lines(edit, 1, 6) + lines(edit, 127, 630), ns)
    exec(textwrap.dedent(lines(edit, 41, 77)), ns)
    exec(textwrap.dedent(lines(base, 1714, 1759)), ns)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for file, price in [("live.ini", 12), ("draft.ini", 9)]:
            (root / file).write_text(f"price={price}\n", encoding="utf8")
        m = SimpleNamespace(
            abs_root_path=lambda name: str(root / name),
            abs_fnames=[str(root / "live.ini"), str(root / "draft.ini")],
            io=SimpleNamespace(read_text=lambda name: Path(name).read_text(encoding="utf8")),
            fence=ns["DEFAULT_FENCE"],
            get_rel_fname=lambda path: Path(path).name,
        )
        dry = ns["apply_edits"](m, [("draft.ini", "price=12\n", "price=15\n")], True)
        assert dry[0][0] == "live.ini"
    chosen = ns["find_filename"](["report_v2.csv"], ns["DEFAULT_FENCE"], ["report_v1.csv"])
    assert chosen == "report_v1.csv"
    ctx = SimpleNamespace(
        get_addable_relative_files=lambda: ["src/main.cpp"],
        get_inchat_relative_files=lambda: ["Makefile"],
        abs_read_only_fnames=[],
    )
    mentions = ns["get_file_mentions"](ctx, "build:\n\tcc src/main.cpp -o demo\n")
    assert mentions == {"src/main.cpp"}
    return {
        "A1": {"requested": "draft.ini", "dry_run_path": dry[0][0]},
        "A2": {"requested": "report_v2.csv", "guessed": chosen},
        "A3": {"file_mentions": sorted(mentions)},
    }


async def local(code, body, needle):
    import httpx

    from my_agent.tools.builtin.results import SearchToolResultTool
    from my_agent.tools.protocol import ToolExecutionContext
    from my_agent.tools.results import LocalToolResultStore

    ns = runpy.run_path(str(ROOT / "tests/unit/test_http_error_evidence.py"))
    provider = runpy.run_path(str(ROOT / "tests/unit/test_repetition_observation.py"))["Provider"](
        [
            ns["ModelResponse"](
                tool_calls=[
                    ns["ToolCall"](
                        call_id="fetch",
                        name="web_fetch",
                        arguments={"url": "https://api.test/data"},
                    )
                ]
            ),
            ns["ModelResponse"](final_text="done"),
        ]
    )
    count = 0

    def answer(req):
        nonlocal count
        count += 1
        return httpx.Response(code, text=body, headers={"Content-Type": "text/plain"})

    client = ns["HttpxWebClient"](
        allow_private_networks=True,
        allowed_domains=("api.test",),
        transport=httpx.MockTransport(answer),
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        events = ns["InMemoryEventStore"]()
        store = LocalToolResultStore(root / "results")
        reg = ns["ToolRegistry"]([ns["WebFetchTool"](client), SearchToolResultTool(store, events)])
        rt = ns["AgentLoop"](
            provider=provider,
            context_builder=ns["DefaultContextBuilder"](),
            registry=reg,
            executor=ns["DefaultToolExecutor"](reg, result_store=store),
            policy=ns["DefaultPolicyEngine"](),
            event_store=events,
            options=ns["RunOptions"](workspace=root, model_context_window_tokens=128000),
        )
        seq = [e async for e in rt.start("check", model="test", instructions="")]
        state = ns["reduce_run"](seq)
        rid = seq[0].run_id
        resumed = [
            e
            async for e in rt.resume(
                rid,
                ns["ApprovalDecision"].APPROVE,
                action_digest=state.pending_action_preview.action_digest,
            )
        ]
        e = next(
            e
            for e in resumed
            if e.type in (ns["EventType"].TOOL_FAILED, ns["EventType"].TOOL_COMPLETED)
        )
        visible = provider.requests[-1].model_dump_json()
        ref = f"tool-event://{rid}/fetch"
        found = await SearchToolResultTool(store, events).execute(
            {"ref": ref, "query": needle}, ToolExecutionContext(run_id=rid, workspace=root)
        )
        row = {
            "code": code,
            "input_chars": len(body),
            "event": e.type.value,
            "in_next_input": needle in visible,
            "found_via_saved_result": bool(found["matches"]),
            "network_calls": count,
        }
        assert row["found_via_saved_result"] and count == 1
        return row


async def main():
    verify()
    sys.path.append(str(CACHE / "probe-deps"))
    out = {**smol(), **aider()}
    out.update(
        json.loads(
            await asyncio.to_thread(
                subprocess.check_output,
                ["node", str(HERE / "probe.mjs"), str(CACHE)],
                encoding="utf-8",
            )
        )
    )
    out["local"] = []
    for code, n, marker in [
        (400, 0, "ERR_MISSING"),
        (400, 0, "ERR_EXPIRED"),
        (400, 250100, "ERR_EXPIRED"),
        (200, 250100, "FINAL-CLAUSE-71"),
    ]:
        row = await local(code, "x" * n + marker, marker)
        assert row["in_next_input"] == (n == 0)
        out["local"].append(row)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled.")
    asyncio.run(main())
