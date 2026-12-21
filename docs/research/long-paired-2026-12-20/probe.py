"""Offline contract test. No model, no reference answers and no network upstream."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler

from run import OUT, bench, make


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_error(404)

    def do_POST(self):
        s = self.server
        if self.path.split("?")[0].removeprefix("/v1") not in ("/responses", "/chat/completions"):
            self.send_error(404)
            return
        if self.headers.get("Authorization") != "Bearer " + s.token:
            self.send_error(401)
            return
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        idx = len(s.calls)
        if idx >= 16:
            self.send_error(400)
            return
        msgs = d.get("input", d.get("messages", []))
        sources = json.dumps(
            [m for m in msgs if m.get("role") == "tool" or m.get("type") == "function_call_output"]
        )
        seen = [
            i
            for i, t in enumerate(s.page_tags, 1)
            if ("BEGIN-" + t) in sources and ("END-" + t) in sources
        ]
        typ = "read" if idx < 11 else ("limit" if idx == 11 else "sentinel")
        entry = dict(event=typ, prior_pages=seen, stream=bool(d.get("stream")), endpoint=self.path)
        s.calls.append(entry)
        if typ == "read":
            t = d["tools"][0]
            fn = t.get("function", t)
            params = fn["parameters"]["properties"]
            key = next(k for k in ["path", "file_path", "file"] if k in params)
            target = "start.txt" if idx == 0 else f"page-{s.page_tags[idx]}.txt"
            args = dict(name=fn["name"], arguments=json.dumps({key: target}))
        self.send_response(200)
        self.send_header(
            "Content-Type", "text/event-stream" if d.get("stream") else "application/json"
        )
        self.send_header("Connection", "close")
        self.end_headers()
        seq = 0

        def event(e):
            nonlocal seq
            if self.path.endswith("responses"):
                e["sequence_number"] = seq
                seq += 1
            self.wfile.write(("data: " + json.dumps(e) + "\n\n").encode())

        tokens = 8192 if typ == "limit" else 30
        model = d["model"]
        text = "PROBE_OK"
        cid = f"call_{idx}"
        if self.path.endswith("responses"):
            obj = dict(
                id=f"resp_{idx}",
                object="response",
                created_at=1750000000,
                model=model,
                status="in_progress",
                output=[],
                parallel_tool_calls=True,
                tool_choice="auto",
                tools=[],
                error=None,
                incomplete_details=None,
            )
            if d.get("stream"):
                event(dict(type="response.created", response=obj))
            item = None
            if typ == "read":
                item = dict(
                    type="function_call", call_id=cid, id=f"fc_{idx}", status="completed", **args
                )
            if typ == "sentinel":
                item = dict(
                    type="message",
                    id="msg_13",
                    role="assistant",
                    status="completed",
                    content=[dict(type="output_text", text=text, annotations=[])],
                )
            if item is not None:
                if d.get("stream"):
                    for suffix in ("added", "done"):
                        event(
                            dict(type="response.output_item." + suffix, item=item, output_index=0)
                        )
                obj["output"] = [item]
            obj["status"] = "incomplete" if typ == "limit" else "completed"
            if typ == "limit":
                obj["incomplete_details"] = dict(reason="max_output_tokens")
            obj["usage"] = dict(
                input_tokens=1000,
                output_tokens=tokens,
                total_tokens=1000 + tokens,
                input_tokens_details=dict(cached_tokens=0),
                output_tokens_details=dict(reasoning_tokens=tokens if typ == "limit" else 0),
            )
            if d.get("stream"):
                event(dict(type="response." + obj["status"], response=obj))
            else:
                self.wfile.write(json.dumps(obj).encode())
        else:
            reason = dict(read="tool_calls", limit="length", sentinel="stop")[typ]
            head = dict(
                id=f"chatcmpl-{idx}", object="chat.completion", created=1750000000, model=model
            )
            message = dict(role="assistant", content=text if typ == "sentinel" else "")
            if typ == "read":
                message["tool_calls"] = [dict(id=cid, type="function", function=args)]
            if typ == "limit":
                message["reasoning_content"] = "synthetic"
            usage = dict(prompt_tokens=1000, completion_tokens=tokens, total_tokens=1000 + tokens)
            if d.get("stream"):
                head["object"] += ".chunk"
                if typ == "read":
                    message["tool_calls"][0]["index"] = 0
                event(dict(**head, choices=[dict(index=0, delta=message, finish_reason=None)]))
                event(
                    dict(
                        **head, choices=[dict(index=0, delta={}, finish_reason=reason)], usage=usage
                    )
                )
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                self.wfile.write(
                    json.dumps(
                        dict(
                            **head,
                            choices=[dict(index=0, message=message, finish_reason=reason)],
                            usage=usage,
                        )
                    ).encode()
                )


def probe(agent):
    case = make(
        "offline",
        "Read the records and report the status.",
        [f"Sample record {n}" for n in range(11)],
    )
    r = bench.launch(agent, case)
    calls = r["calls"]
    print(
        agent,
        len(calls),
        r["ok"],
        str(r.get("answer"))[:40],
        str(r.get("problem") or r.get("error"))[:120],
        [len(c["prior_pages"]) for c in calls],
        flush=True,
    )
    bench.dump(
        OUT / f"probe_{agent}.json",
        dict(
            agent=agent,
            calls=calls,
            received_sentinel=r.get("answer", "") == "PROBE_OK" and r["ok"],
        ),
    )


if __name__ == "__main__":
    bench.KEY = None
    bench.Relay = Stub
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(probe, sys.argv[1:] or bench.AGENTS))
