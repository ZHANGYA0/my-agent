"""Pinned source probes. Run with the workspace Python and Node 22.19+."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import runpy
import subprocess
import sys
import tempfile
import types
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CACHE = ROOT / "workspace/decision-audit-20261217/src"
PINS = json.loads((HERE / "pins.json").read_text("utf8"))


def verify(name):
    path = CACHE / name
    owner, rest = name.split("/", 1)
    if not path.exists():
        url = "https://raw.githubusercontent.com/" + PINS["repos"][owner] + "/" + rest
        data = urllib.request.urlopen(url, timeout=40).read()
        if hashlib.sha256(data).hexdigest() != PINS["files"][name]:
            raise ValueError(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != PINS["files"][name]:
        raise ValueError(name)


def hermes():
    # No upstream app imports or agent startup. Only pure primitives used in this probe.
    module = types.ModuleType("hermes_pinned_primitives")
    sys.modules[module.__name__] = module
    ns = vars(module)

    def extract(name, spans=(), funcs=()):
        path = CACHE / "ha" / name
        tree = ast.parse(path.read_text("utf8"))
        tree.body = [
            n
            for n in tree.body
            if getattr(n, "name", "") in funcs or any(a <= n.lineno <= b for a, b in spans)
        ]
        exec(compile(tree, str(path), "exec"), ns)

    extract("agent/tool_guardrails.py", [(13, 19)])
    extract("agent/compression_marker.py", [(1, 1000)])
    extract("utils/files.py", funcs=["safe_json_loads"])
    extract("tools/results.py", [(1125, 1236)])
    extract("agent/tool_guardrails.py", [(29, 999)])
    extract(
        "agent/display.py", [(1033, 1033)], ["_detect_tool_failure", "_tail_trunc", "_trim_error"]
    )
    extract(
        "agent/context_compressor.py",
        [(784, 784)],
        [
            "_sum_search_files",
            "_sum_clarify",
            "_sum_skill_manage",
            "_str_arg",
            "_json_dict",
            "_result_failure_suffix",
            "_payload_failure_suffix",
            "_failure_suffix",
        ],
    )
    # Only human-readable labels are stubbed. The boolean is computed by the upstream classifier.
    ns["t"] = lambda key, **kw: key
    out = {}
    C = module.ToolCallGuardrailController

    def verdict(name, raw):
        return module._detect_tool_failure(name, raw)[0]

    ctl = C()
    warnings = []
    for i in range(3):
        args = {"command": f"grep ERROR app{i}.log"}
        raw = json.dumps({"exit_code": 1, "output": ""})
        failed = verdict("terminal", raw)
        warnings.append(ctl.after_call("terminal", args, raw, failed=failed).code)
    assert warnings == ["allow", "allow", "same_tool_failure_warning"]
    out["H1"] = {
        "three_distinct_no_match_probes": warnings,
        "matching_grep_failure_flag": verdict("terminal", '{"exit_code":0}'),
    }
    assert not out["H1"]["matching_grep_failure_flag"]

    # Both tools are synthetic. No real queue or process is touched.
    def series(tool, args, results):
        ctl = C()
        for r in results:
            assert ctl.before_call(tool, args).allows_execution
            raw = json.dumps(r)
            ctl.after_call(tool, args, raw, failed=verdict(tool, raw))
        v = ctl.before_call(tool, args)
        return [v.action, v.code, v.allows_execution]

    failures = [{"exit_code": 1, "output": f"failing tests: {5 - i}"} for i in range(5)]
    out["H2"] = {
        "shrinking_failure_count": series("terminal", {"command": "pytest"}, failures),
        "same_failure": series("terminal", {"command": "pytest"}, [failures[0]] * 5),
    }
    assert (
        out["H2"]["shrinking_failure_count"]
        == out["H2"]["same_failure"]
        == ["steer", "repeated_exact_failure_steer", False]
    )
    items = [{"success": True, "job_id": n} for n in range(5)]
    out["H3"] = {
        "only_job_id_changes": series("claim_next", {}, items),
        "also_progress_changes": series(
            "claim_next", {}, [dict(x, done=i) for i, x in enumerate(items)]
        ),
        "identical_success": series("claim_next", {}, [items[0]] * 5),
    }
    assert (
        out["H3"]["only_job_id_changes"]
        == out["H3"]["identical_success"]
        == ["steer", "repeated_successful_call_steer", False]
    )
    assert out["H3"]["also_progress_changes"][2]
    out["H4"] = {
        s: verdict("lookup", s)
        for s in [
            "Error budget remaining: 99%",
            "Remaining error budget: 99%",
            '{"status":"failed","job_id":7}',
            '{"result":{"status":"failed","job_id":7}}',
            '{"success":false,"error":"Bad request"}',
        ]
    }
    assert list(out["H4"].values()) == [True, False, True, False, True]

    def stub(fn, name, args, data):
        text = json.dumps(data)
        return fn(name, args, text, len(text), 1)

    def search(path):
        return stub(
            module._sum_search_files,
            "search_files",
            {"pattern": "RULE"},
            {"total_count": 1, "matches": [{"path": path, "text": "RULE " + "x" * 300}]},
        )

    out["H5"] = [search("active.conf"), search("archive.conf")]
    assert out["H5"][0] == out["H5"][1]

    def clarify(answer):
        return stub(
            module._sum_clarify,
            "clarify",
            {},
            {"responses": [{"status": "answered", "user_response": answer}]},
        )

    prefix = "Background. " * 30
    out["H6"] = [clarify(prefix + "KEEP"), clarify(prefix + "DROP"), clarify("KEEP" + prefix)]
    assert out["H6"][0] == out["H6"][1] and "KEEP" in out["H6"][2]
    out["H7"] = stub(
        module._sum_skill_manage,
        "skill_manage",
        {"operations": [{"action": "create", "name": "demo"}]},
        {"success": False, "error": "content is required for create" + "x" * 300},
    )
    assert "demo" in out["H7"] and "content is required" in out["H7"]

    def snapshots(with_click):
        ctl = C(module.ToolCallGuardrailConfig(hard_stop_enabled=True))
        for i in range(5):
            assert ctl.before_call("browser_snapshot", {}).allows_execution
            ctl.after_call("browser_snapshot", {}, '{"text":"Loading"}', failed=False)
            if with_click:
                ctl.after_call("browser_click", {"ref": str(i)}, '{"success":true}', failed=False)
        return ctl.before_call("browser_snapshot", {}).code

    out["H8"] = {"after_click": snapshots(True), "no_click": snapshots(False)}
    assert out["H8"] == {"after_click": "allow", "no_click": "idempotent_no_progress_steer"}
    # Same contract as O1/M1, plain strings change at each call.
    ctl = C()
    for n in range(1, 21):
        assert ctl.before_call("read_next", {}).allows_execution
        ctl.after_call("read_next", {}, f"item-{n}", failed=False)
        ctl.observe_call("read_next", {}, f"item-{n}", tool_call_id=str(n))
    out["H9"] = {"changing_text_accepted": 20}
    return out


async def local_control():
    fixture = runpy.run_path(str(ROOT / "tests/unit/test_repetition_observation.py"))

    class ReadNext(fixture["EchoTool"]):
        count = 0

        @property
        def spec(self):
            return super().spec.model_copy(
                update={
                    "name": "read_next",
                    "description": "Read the next item in a local stream.",
                    "input_schema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                }
            )

        async def execute(self, arguments, context):
            self.count += 1
            return f"item-{self.count}"

    async def trial(limit):
        tool = ReadNext()
        calls = [
            fixture["ModelResponse"](
                tool_calls=[fixture["ToolCall"](call_id=f"n{i}", name="read_next", arguments={})]
            )
            for i in range(7)
        ]
        provider = fixture["Provider"]([*calls, fixture["ModelResponse"](final_text="done")])
        with tempfile.TemporaryDirectory() as temp:
            store = fixture["InMemoryEventStore"]()
            registry = fixture["ToolRegistry"]([tool])
            runtime = fixture["AgentLoop"](
                provider=provider,
                context_builder=fixture["DefaultContextBuilder"](),
                registry=registry,
                executor=fixture["DefaultToolExecutor"](registry),
                policy=fixture["DefaultPolicyEngine"](),
                event_store=store,
                options=fixture["RunOptions"](workspace=Path(temp), **limit),
            )
            service = fixture["AgentService"](runtime, store)
            view = await service.start("Read 7 items", model="test", instructions="safe")
            flags = [
                e.payload["observations"][0]["outputs_equal"]
                for e in view.events
                if e.type == fixture["EventType"].RUNTIME_REPETITION_HINT
            ]
            return dict(executed=tool.count, equal=flags, reason=view.state.handoff_reason)

    a = await trial({})
    b = await trial({"repeat_hint_threshold": 8})
    assert a["executed"] == 6 and a["equal"] == [False, False] and b["executed"] == 7
    return {"M1": {"default": a, "threshold_8": b}}


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O")
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(verify, PINS["files"]))
    results = hermes()
    results.update(
        json.loads(
            subprocess.check_output(["node", str(HERE / "probe.mjs"), str(CACHE)], encoding="utf8")
        )
    )
    results.update(asyncio.run(local_control()))
    print(json.dumps(results, ensure_ascii=False, indent=2))
