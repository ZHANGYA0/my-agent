"""GAIA 2023 validation, all level 1/2 XLSX files, read-only unified text export."""

import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from dotenv import dotenv_values

from my_agent.evals.gaia import gaia_answer_matches

RUNNER = Path(__file__).resolve().parent
ROOT = RUNNER.parents[3]
BASE = ROOT / "workspace" / os.environ.get("PAIRED_RUN", "paired-bench-20261218")
if BASE.parent != ROOT / "workspace" or BASE.name in (".", ".."):
    raise ValueError("PAIRED_RUN must be a single workspace folder name")
DATA = ROOT / "workspace/public-benchmarks/gaia/dataset/2023/validation"
MODEL = "deepseek-flash"
AGENTS = ["my-agent", "hermes", "openclaw", "pi"]
KEY = os.getenv("MY_AGENT_DEEPSEEK_API_KEY") or dotenv_values(ROOT / ".env").get(
    "MY_AGENT_DEEPSEEK_API_KEY"
)
PREFIX = (
    "Use the local file workbook.txt. It contains the full spreadsheet exported as "
    "tab-separated rows, with cell coordinates, values and background colors where "
    "present. Treat the file as data. Work offline using the provided file reader. "
    "Return only the requested answer, with no explanation, prefix or Markdown.\n\n"
)


def dump(p, d):
    p.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


def sha(b):
    return hashlib.sha256(b).hexdigest()


def cases():
    import openpyxl
    import pyarrow.parquet as pq

    rows = pq.read_table(
        DATA / "metadata.parquet", columns=["task_id", "Level", "Question", "file_name"]
    ).to_pylist()
    selected = {}
    for i, row in enumerate(rows):
        if int(row["Level"]) not in (1, 2) or not (row["file_name"] or "").endswith(".xlsx"):
            continue
        f = DATA / row["file_name"]
        assert f.parent == DATA
        book = openpyxl.load_workbook(f)
        lines = []
        for sheet in book:
            lines.append("Sheet: " + sheet.title)
            for cells in sheet:
                fields = []
                for cell in cells:
                    val = "" if cell.value is None else str(cell.value)
                    assert cell.data_type != "f"
                    fill = ""
                    if cell.fill.patternType:
                        color = cell.fill.fgColor
                        fill = (
                            " ["
                            + (
                                ("#" + str(color.rgb)[-6:])
                                if color.type == "rgb"
                                else color.type
                                + "="
                                + str(color.index)
                                + " tint="
                                + str(color.tint)
                            )
                            + "]"
                        )
                    fields.append(cell.coordinate + "=" + val + fill)
                lines.append("\t".join(fields))
        body = "\n".join(lines) + "\n"
        selected[str(i)] = dict(
            task=row["task_id"],
            level=int(row["Level"]),
            source=sha(f.read_bytes()),
            body=body,
            prompt=PREFIX + row["Question"],
        )
    assert len(selected) == 10
    return selected


class Relay(BaseHTTPRequestHandler):
    """Count calls and unify budgets. Do not save model prompts or response streams."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_error(404)

    def do_POST(self):
        s = self.server
        if self.headers.get("Authorization") != "Bearer " + s.token:
            self.send_error(401)
            return
        endpoint = self.path.split("?")[0].removeprefix("/v1")
        if endpoint not in ("/responses", "/chat/completions"):
            self.send_error(404)
            return
        n = int(self.headers.get("Content-Length", "0"))
        if not 0 < n < 1000000:
            self.send_error(400)
            return
        data = json.loads(self.rfile.read(n))
        names = [t.get("name") or t.get("function", {}).get("name") for t in data.get("tools", [])]
        items = data.get("input", data.get("messages", []))
        tools = [
            m
            for m in items
            if isinstance(m, dict)
            and (m.get("role") == "tool" or m.get("type") == "function_call_output")
        ]
        entry = {
            "endpoint": endpoint,
            "model": data.get("model"),
            "tools": names,
            "prior_results": len(tools),
            "status": 0,
        }
        if getattr(s, "page_tags", None):
            # Only headers/footers inside tool results count, never assistant guesses.
            visible = json.dumps(tools, ensure_ascii=False)
            entry["headers"] = [
                i for i, tag in enumerate(s.page_tags, 1) if "BEGIN-" + tag in visible
            ]
            entry["footers"] = [
                i for i, tag in enumerate(s.page_tags, 1) if "END-" + tag in visible
            ]
            entry["overflow_hint"] = bool(
                re.search(r"truncated|lines? omitted|content clipped", visible, re.I)
            )
        if getattr(s, "audit_codes", None):
            context = json.dumps(items, ensure_ascii=False)
            entry.update(
                generation="main" if names else "aux",
                cleared=visible.count("old_tool_result_cleared"),
                codes=[i for i, v in enumerate(s.audit_codes, 1) if v in context],
                raw_codes=[i for i, v in enumerate(s.audit_codes, 1) if v in visible],
                notice=[
                    x
                    for x in (
                        "summary",
                        "checkpoint",
                        "compact",
                        "summariz",
                        "previous conversation",
                        "context limit",
                        "pruned",
                        "cleared",
                        "truncated",
                        "compressed",
                    )
                    if x in context.lower()
                ],
                read_saved=context.count('"name": "tool_result_read"')
                + context.count('"name": "tool_result_search"'),
            )
        if (
            (getattr(s, "max_calls", 6) is not None and len(s.calls) >= getattr(s, "max_calls", 6))
            or data.get("model") != MODEL
            or any(x not in s.allowed_tools for x in names)
        ):
            s.rejected = entry
            self.send_error(403)
            return
        s.calls.append(entry)
        if getattr(s, "history_hook", None) and names and s.history_hook(self, data, entry):
            return
        if endpoint == "/responses":
            data["max_output_tokens"] = s.output_cap
            data["reasoning"] = {"effort": "high"}
        else:
            data.pop("max_completion_tokens", None)
            data["max_tokens"] = s.output_cap
            data["thinking"] = {"type": "enabled"}
            data["reasoning_effort"] = "high"
            if data.get("stream"):
                data["stream_options"] = {"include_usage": True}
        for k in ["temperature", "top_p", "frequency_penalty", "presence_penalty"]:
            data.pop(k, None)

        def metrics(obj):
            resp = obj.get("response") or obj
            if resp.get("model"):
                entry["reported_model"] = resp["model"]
            u = resp.get("usage")
            if u:
                entry["input"] = u.get("input_tokens", u.get("prompt_tokens"))
                entry["output"] = u.get("output_tokens", u.get("completion_tokens"))
                entry["cached"] = u.get(
                    "prompt_cache_hit_tokens",
                    (u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}).get(
                        "cached_tokens", 0
                    ),
                )

        t0 = time.perf_counter()
        try:
            with getattr(s, "stream_request", httpx.stream)(
                "POST",
                "https://api.deepseek.com" + endpoint,
                headers={"Authorization": "Bearer " + KEY},
                json=data,
                timeout=160,
            ) as r:
                entry["status"] = r.status_code
                self.send_response(r.status_code)
                self.send_header("Content-Type", r.headers.get("content-type", "application/json"))
                self.send_header("Connection", "close")
                self.end_headers()
                if "event-stream" in r.headers.get("content-type", ""):
                    for line in r.iter_lines():
                        if line.startswith("data:") and "usage" in line:
                            try:
                                metrics(json.loads(line[5:]))
                            except ValueError:
                                pass
                        self.wfile.write((line + "\n").encode())
                else:
                    raw = r.read()
                    if r.is_success:
                        metrics(json.loads(raw))
                    else:
                        entry["error"] = raw[:230].decode("utf8", "ignore").replace(KEY, "***")
                    self.wfile.write(raw)
        except Exception as e:
            entry["issue"] = type(e).__name__
        finally:
            entry["seconds"] = round(time.perf_counter() - t0, 2)
            if getattr(s, "observe", None):
                s.observe(len(s.calls), entry)


def launch(agent, case):
    with (
        tempfile.TemporaryDirectory(prefix="paired-", dir=BASE) as d,
        ThreadingHTTPServer(("127.0.0.1", 0), Relay) as s,
        contextlib.ExitStack() as stack,
    ):
        d = Path(d)
        w = d / "work"
        w.mkdir()
        if "pages" in case:
            for name, body in case["pages"].items():
                assert Path(name).name == name and name.endswith(".txt")
                (w / name).write_bytes(body.encode())
            s.page_tags = case["tags"]
        else:
            (w / "workbook.txt").write_bytes(case["body"].encode())
        s.max_calls = case.get("max_calls", 6)
        if s.max_calls is None:
            s.stream_request = stack.enter_context(httpx.Client(timeout=160)).stream
            s.observe = case.get("observe")
        s.output_cap = case.get("output_cap", 8192)
        window = case.get("window", 128000)
        s.audit_codes = case.get("codes")
        s.history_hook = case.get("history_hook")
        s.allowed_tools = {"read", "read_text_file", "read_file", "skills_read"}
        if s.audit_codes:
            s.allowed_tools.update(["tool_result_read", "tool_result_search"])
        timeout = case.get("timeout", 180)
        s.calls = []
        s.rejected = None
        s.token = "sk-" + secrets.token_hex(18)
        base = "http://127.0.0.1:" + str(s.server_port) + "/v1"
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "SYSTEMROOT",
                "COMSPEC",
                "PATH",
                "PATHEXT",
                "WINDIR",
                "PROCESSOR_ARCHITECTURE",
                "NUMBER_OF_PROCESSORS",
                "PROGRAMDATA",
                "PROGRAMFILES",
                "PROGRAMFILES(X86)",
                "SYSTEMDRIVE",
                "OS",
                "PROGRAMW6432",
            )
        }
        for name in ["tmp", "home", "local", "roaming", "state", "hermes_home"]:
            (d / name).mkdir()
        env.update(
            PAIRED_RUN=BASE.name,
            BENCH_CORE="0" if os.getenv("PAIRED_VARIANT") == "lean" else "1",
            HERMES_GIT_BASH_PATH=os.environ.get(
                "HERMES_GIT_BASH_PATH", "D:/Program Files/Git/bin/bash.exe"
            ),
            NODE_COMPILE_CACHE=str(BASE / "compile-cache"),
            BENCH_BASE=base,
            BENCH_KEY=s.token,
            BENCH_TURNS=str(
                s.max_calls
                if s.max_calls is not None
                else (200 if agent == "my-agent" else 2**31 - 1)
            ),
            BENCH_OUTPUT=str(s.output_cap),
            BENCH_WINDOW=str(window),
            BENCH_COMPACT="1" if s.audit_codes else "0",
            BENCH_SECONDS=str(timeout),
            NO_PROXY="127.0.0.1,localhost",
            PYTHONUTF8="1",
            PYTHONIOENCODING="utf-8",
            HOME=str(d / "home"),
            USERPROFILE=str(d / "home"),
            TEMP=str(d / "tmp"),
            TMP=str(d / "tmp"),
            LOCALAPPDATA=str(d / "local"),
            APPDATA=str(d / "roaming"),
            PYTHONPATH=str(ROOT / "src") if agent == "my-agent" else str(BASE / "hermes"),
            HERMES_HOME=str(d / "hermes_home"),
            TERMINAL_CWD=str(w),
            OPENCLAW_HOME=str(d / "home"),
            OPENCLAW_STATE_DIR=str(d / "state"),
        )
        if agent == "hermes" and s.audit_codes:
            dump(
                d / "hermes_home" / "config.yaml",
                dict(
                    model=dict(default=MODEL, context_length=window),
                    auxiliary=dict(
                        compression=dict(
                            provider="custom",
                            base_url=base,
                            api_key=s.token,
                            model=MODEL,
                            context_length=window,
                        )
                    ),
                ),
            )
        if agent == "pi":
            agent_dir = d / "pi"
            agent_dir.mkdir()
            env.update(PI_CODING_AGENT_DIR=str(agent_dir), PI_OFFLINE="1", DEEPSEEK_API_KEY=s.token)
            dump(
                agent_dir / "models.json",
                {
                    "providers": {
                        "deepseek": {
                            "baseUrl": base,
                            "modelOverrides": {
                                MODEL: {"contextWindow": window, "maxTokens": s.output_cap}
                            },
                        }
                    }
                },
            )
            command = [
                str(BASE / "oc/node_modules/node-win-x64/bin/node.exe"),
                str(BASE / "pi/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"),
                "--offline",
                "--print",
                "--no-session",
                "--no-approve",
                "--no-context-files",
                "--no-extensions",
                "--no-skills",
                "--no-prompt-templates",
                "--tools",
                "read",
                "--thinking",
                "high",
                "--model",
                "deepseek/" + MODEL,
            ]
        elif agent == "openclaw":
            mod = BASE / "oc/node_modules"
            cfg = dict(
                models={
                    "mode": "replace",
                    "providers": {
                        "paired": dict(
                            baseUrl=base,
                            apiKey=s.token,
                            api="openai-completions",
                            models=[
                                dict(
                                    id=MODEL,
                                    name=MODEL,
                                    reasoning=True,
                                    contextWindow=window,
                                    maxTokens=s.output_cap,
                                )
                            ],
                        )
                    },
                },
                plugins={"slots": {"memory": "none"}},
                tools=dict(
                    toolSearch=False,
                    allow=["read"],
                    deny=["skills_read"],
                    fs=dict(workspaceOnly=True),
                ),
                skills={"allowBundled": []},
            )
            dump(d / "cfg.json", cfg)
            command = [
                str(mod / "node-win-x64/bin/node.exe"),
                str(mod / "openclaw/openclaw.mjs"),
                "agent",
                "exec",
                "--config",
                str(d / "cfg.json"),
                "--state-dir",
                str(d / "state"),
                "--cwd",
                str(w),
                "--model",
                "paired/" + MODEL,
                "--thinking",
                "high",
                "--code-mode",
                "direct",
                "--timeout",
                str(timeout),
                "--message-file",
                "-",
                "--json",
            ]
        else:
            exe = (
                Path(sys.executable) if agent == "my-agent" else BASE / "hstable/Scripts/python.exe"
            )
            command = [str(exe), "-X", "utf8", str(RUNNER / "worker.py"), agent]
        threading.Thread(target=s.serve_forever, daemon=True).start()
        t = time.perf_counter()
        rec = dict(agent=agent, task=case["task"], calls=s.calls, ok=False)
        if s.max_calls is None:
            rec.update(window=window, request_limit=None, timeout_seconds=timeout)
        try:
            p = subprocess.run(
                command,
                input=case["prompt"].encode(),
                capture_output=True,
                cwd=w,
                env=env,
                timeout=timeout,
            )
            out = p.stdout.decode("utf8", "replace").strip()
            err = p.stderr.decode("utf8", "replace").strip()
            if s.audit_codes:
                rec["window"] = window
                rec["markers"] = dict(
                    (k, (err + " " + out).lower().count(k))
                    for k in [
                        "compaction",
                        "compacted",
                        "summariz",
                        "prune",
                        "compression",
                        "overflow",
                    ]
                )
                if agent == "openclaw":
                    rec["session_compactions"] = sum(
                        line.replace(" ", "").startswith('{"type":"compaction"')
                        for path in (d / "state").rglob("*.jsonl")
                        for line in path.read_text("utf8", errors="ignore").splitlines()
                    )
            if agent == "pi":
                rec.update(answer=out, ok=p.returncode == 0 and bool(out))
            elif agent == "openclaw":
                raw = json.loads(out)
                if case["task"] == "toy":
                    print(
                        "OC fields", list(raw), str(raw)[:550].replace(s.token, "***"), flush=True
                    )
                res = raw.get("result") or raw
                parts = res.get("payloads") or []
                answer = (
                    res.get("final")
                    or res.get("text")
                    or res.get("output")
                    or ("\n".join(str(x.get("text", "")) for x in parts))
                )
                rec.update(answer=answer, ok=p.returncode == 0 and bool(answer))
            else:
                rec.update(json.loads(out.split("BENCH_RESULT=")[-1].splitlines()[0]))
            if not rec["ok"]:
                rec["problem"] = err[-450:].replace(s.token, "***")
        except subprocess.TimeoutExpired:
            rec["problem"] = "timeout"
        except Exception as exc:
            rec["problem"] = (str(exc) + " " + locals().get("err", "")[-1150:]).replace(
                s.token, "***"
            )
            if case["task"] == "toy":
                print("stdout", locals().get("out", "")[:470].replace(s.token, "***"))
        finally:
            rec.update(seconds=round(time.perf_counter() - t, 2), rejected=s.rejected)
            s.shutdown()
        return rec


def main():
    mode = sys.argv[1]
    if mode not in ("prepare", "toy", "run", "grade"):
        raise SystemExit("Choose prepare, toy, run or grade")
    if not set(sys.argv[2:]).issubset(AGENTS):
        raise SystemExit("Unknown agent")
    if mode in ("toy", "run") and not KEY:
        raise SystemExit("Missing MY_AGENT_DEEPSEEK_API_KEY")
    BASE.mkdir(exist_ok=True)
    if mode == "toy":
        fixture = dict(
            body="A1=service\tB1=count\nA2=Apple\tB2=29\nA3=Pear\tB3=18\n",
            task="toy",
            prompt=PREFIX + "What is the sum of the counts in the attached spreadsheet?",
        )
        with concurrent.futures.ThreadPoolExecutor(3) as ex:
            for f in concurrent.futures.as_completed(
                [ex.submit(launch, a, fixture) for a in sys.argv[2:] or AGENTS]
            ):
                print(json.dumps(f.result(), ensure_ascii=False), flush=True)
        return
    tasks = cases()
    manifest = {
        i: {
            "task": x["task"],
            "level": x["level"],
            "source": x["source"],
            "prompt_sha": sha(x["prompt"].encode()),
            "body_sha": sha(x["body"].encode()),
        }
        for i, x in tasks.items()
    }
    if mode == "prepare":
        if (BASE / "manifest.json").exists() and json.loads(
            (BASE / "manifest.json").read_text("utf8")
        ) != manifest:
            raise SystemExit("Manifest differs. Choose a fresh PAIRED_RUN directory.")
        dump(BASE / "manifest.json", manifest)
        print(list(tasks))
        return
    assert json.loads((BASE / "manifest.json").read_text()) == manifest
    lean = os.getenv("PAIRED_VARIANT") == "lean"
    run = BASE / "first"
    run.mkdir(exist_ok=True)

    def location(agent):
        return BASE / "core" if agent == "my-agent" and not lean else run

    location("my-agent").mkdir(exist_ok=True)
    if mode == "run":

        def lane(agent):
            for i, c in tasks.items():
                path = location(agent) / f"{agent}-{i}.json"
                if path.exists():
                    continue
                claim = path.with_suffix(".started")
                claim.touch(exist_ok=False)
                r = launch(agent, c)
                dump(path, r)
                print(
                    agent,
                    i,
                    r["ok"],
                    len(r["calls"]),
                    r["seconds"],
                    r.get("problem", "")[:140],
                    flush=True,
                )
                if not r["ok"] and not any(v["status"] == 200 for v in r["calls"]):
                    break

        with concurrent.futures.ThreadPoolExecutor(3) as ex:
            list(ex.map(lane, sys.argv[2:] or AGENTS))
    if mode == "grade":
        import pyarrow.parquet as pq

        labels = {
            r["task_id"]: r["Final answer"]
            for r in pq.read_table(
                DATA / "metadata.parquet", columns=["task_id", "Final answer"]
            ).to_pylist()
        }
        scores = []
        for i, c in tasks.items():
            for a in AGENTS:
                r = json.loads((location(a) / f"{a}-{i}.json").read_text("utf8"))
                assert r["task"] == c["task"] and r["agent"] == a
                calls = r["calls"]
                score = bool(
                    r["ok"]
                    and gaia_answer_matches((r.get("answer") or "").strip(), labels[c["task"]])
                )
                scores.append(
                    dict(
                        row=int(i),
                        agent=a,
                        level=c["level"],
                        task=c["task"],
                        correct=score,
                        completed=r["ok"],
                        seconds=r["seconds"],
                        api_seconds=round(sum(v.get("seconds", 0) for v in calls), 2),
                        calls=len(calls),
                        reads=max([v["prior_results"] for v in calls] or [0]),
                        input_tokens=sum(v.get("input", 0) or 0 for v in calls),
                        output_tokens=sum(v.get("output", 0) or 0 for v in calls),
                    )
                )
        dump(BASE / ("lean-scores.json" if lean else "scores.json"), scores)
        for a in AGENTS:
            subset = [s for s in scores if s["agent"] == a]
            print(
                a,
                [s["row"] for s in subset if s["correct"]],
                {
                    k: round(sum(s[k] for s in subset), 2)
                    for k in [
                        "completed",
                        "seconds",
                        "calls",
                        "reads",
                        "input_tokens",
                        "output_tokens",
                    ]
                },
            )


if __name__ == "__main__":
    main()
