"""Offline prompt inspection. Use a dummy task, accept traffic on loopback, never forward."""

import concurrent.futures
import json
import re
from http.server import BaseHTTPRequestHandler

import bench


def inspect(d):
    def serial(x):
        return json.dumps(x, ensure_ascii=False, separators=(",", ":"))

    def content(x):
        if isinstance(x, str):
            return x
        if isinstance(x, list):
            return "\n".join(content(a) for a in x)
        if isinstance(x, dict):
            return content(x.get("text", x.get("content", "")))
        return ""

    msgs = d.get("messages") or d.get("input", [])
    system = d.get("instructions", "") or ""
    user = ""
    for m in msgs:
        if m.get("role") in ("system", "developer"):
            system += content(m)
        if m.get("role") == "user":
            user += content(m)
    tool = d.get("tools", [])
    names = [t.get("name") or t.get("function", {}).get("name") for t in tool]
    headings = []
    for m in re.finditer(r"(?m)^(?:#{1,4} +[^\n]{1,100}|<[a-zA-Z_-]+>)\s*$", system):
        headings.append((m.start(), m.group(0).strip()))
    sections = []
    for i, (pos, title) in enumerate(headings):
        end = headings[i + 1][0] if i + 1 < len(headings) else len(system)
        sections.append([title, end - pos])
    return {
        "system_chars": len(system),
        "tool_schema_chars": len(serial(tool)),
        "names": names,
        "user_chars": len(user),
        "prompt_present": PROMPT in user,
        "sections": sections,
        "roles": [m.get("role") for m in msgs],
    }


class Offline(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        s = self.server
        if self.headers.get("Authorization") != "Bearer " + s.token:
            self.send_error(401)
            return
        if self.path.split("?")[0].removeprefix("/v1") not in ("/responses", "/chat/completions"):
            self.send_error(404)
            return
        d = json.loads(self.rfile.read(int(self.headers["Content-length"])))
        if not s.calls and d.get("model") == bench.MODEL and d.get("tools"):
            s.calls.append(inspect(d))
        self.send_error(400, "End of offline inspection")

    def do_GET(self):
        self.send_error(404)


PROMPT = bench.PREFIX + "What is the sum of the counts in the attached spreadsheet?"


def check(a):
    r = bench.launch(a, dict(task="inspect", prompt=PROMPT, body="A1=Count\nA2=3\n"))
    if not r["calls"]:
        raise RuntimeError((a, r.get("problem")))
    rec = r["calls"][0]
    assert rec["prompt_present"] and len(rec["names"]) == 1
    print(a, rec, flush=True)
    return a, rec


if __name__ == "__main__":
    bench.Relay = Offline
    bench.KEY = None
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        report = dict(pool.map(check, bench.AGENTS))
    bench.dump(bench.BASE / "prompt-sizes.json", {"user_chars": len(PROMPT), "agents": report})
