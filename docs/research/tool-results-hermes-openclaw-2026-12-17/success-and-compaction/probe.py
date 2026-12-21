"""Run selected upstream functions on synthetic, credential-free inputs."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3] / "workspace/tool-audit-20261217/fresh"
PINS = json.loads((HERE / "pins.json").read_text("utf8"))


def verify():
    for name, sha in PINS["files"].items():
        repo, path = name.split("/", 1)
        local = ROOT / name
        if not local.exists():
            url = "https://raw.githubusercontent.com/" + PINS["repos"][repo] + "/" + path
            with urllib.request.urlopen(url, timeout=45) as res:
                data = res.read()
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(name)
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
        if hashlib.sha256(local.read_bytes()).hexdigest() != sha:
            raise ValueError(name)


def hermes():
    ns = dict(json=json, re=re, logger=logging.getLogger(), redact_exact_values=lambda v: v)
    ns["_cc"] = lambda: SimpleNamespace(**ns)

    def load(path, *ranges):
        from textwrap import dedent

        source = (ROOT / "h" / (path + ".py")).read_text("utf8").splitlines()
        for start, end in ranges:
            part = dedent("\n".join(source[start - 1 : end]))
            exec(compile("\n" * (start - 1) + part, path, "exec"), ns)

    load("tools/todo_tool", (6, 231))
    load("tools/results", (221, 245), (590, 598))
    load("agent/context_compressor_tail", (17, 17), (41, 46), (122, 128), (221, 226))
    load("agent/context_compressor_prune", (34, 57), (104, 104), (113, 129))
    load(
        "agent/context_compressor",
        (760, 784),
        (1067, 1087),
        (1526, 1590),
        (1593, 1600),
        (1667, 1700),
        (1703, 1897),
        (3013, 3035),
    )
    load("tools/mcp/models", (146, 146), (158, 162))
    load("utils/text", (24, 24), (74, 83))
    load("tools/mcp/schema", (487, 494), (513, 519))
    load("tools/mcp/handlers", (564, 605), (608, 700))

    def demote(name, args, body):
        call = {"id": "c", "function": {"name": name, "arguments": json.dumps(args)}}
        original = {"role": "tool", "tool_call_id": "c", "content": body}
        rows = [{"role": "assistant", "tool_calls": [call]}, original]
        assert len(body) > 8000
        with patch.dict(sys.modules, {"tools.results": SimpleNamespace(**ns)}):
            changed = ns["_demote_tool_result_at"](rows, 1, ns["_tool_calls_by_id"](rows), 8000)
        assert changed and original["content"] == body
        return rows[1]["content"]

    store = ns["TodoStore"]()
    items = [
        {"id": str(i), "content": f"Check the release checklist for service {i} in staging."}
        for i in range(100)
    ]
    store.write(items)
    before = store.snapshot()
    read = ns["todo_tool"](store=store)
    assert store.snapshot() == before and json.loads(read)["todos"] == before["todos"]
    read_stub = demote("todo_list", {}, read)
    assert read_stub == "[todo] updated task list"
    out = {
        "read_only_todos": {
            "items": len(items),
            "chars": len(read),
            "revision_before": before["revision"],
            "revision_after": store.snapshot()["revision"],
            "stub": read_stub,
        }
    }
    stubs = []
    for verdict in ("approved", "rejected"):
        body = json.dumps({"exit_code": 0, "output": "checked\n" * 1100 + "verdict=" + verdict})
        stubs.append(demote("terminal", {"command": "report --latest"}, body))
    assert stubs[0] == stubs[1] and "exit 0" in stubs[0]
    out["terminal"] = stubs

    for n in (250_000, 2_100_000):
        result = SimpleNamespace(
            isError=False,
            content=[SimpleNamespace(text="Query completed")],
            structuredContent={"rows": "x" * n, "verdict": "approved"},
        )
        rendered = json.loads(ns["_render_call_tool_result"](result, "fixture", for_model=True))
        assert ("structuredContent" in rendered) == (n < 2_000_000)
        out[f"successful_mcp_{n}"] = {
            "keys": list(rendered),
            "text": rendered["result"],
            "verdict_visible": "approved" in json.dumps(rendered),
        }
    return out


if __name__ == "__main__":
    verify()
    data = {
        "Hermes": hermes(),
        "OpenClaw": json.loads(
            subprocess.check_output(["node", str(HERE / "probe.mjs"), str(ROOT / "o")])
        ),
    }
    print(json.dumps(data, ensure_ascii=False, indent=2))
