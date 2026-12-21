"""Reproduce the pinned probes without credentials. Run with the project interpreter."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import logging
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from urllib.parse import urlparse

import httpx

HERE = Path(__file__).resolve().parent
CACHE = HERE.parents[2] / "workspace/tool-audit-20261217/src"
PINS = json.loads((HERE / "pins.json").read_text("utf8"))


def verify():
    for name, expected in PINS["files"].items():
        k, rel = name.split("/", 1)
        file = CACHE / name
        if not file.is_file():
            with urllib.request.urlopen(
                "https://raw.githubusercontent.com/" + PINS["repos"][k] + "/" + rel, timeout=30
            ) as res:
                data = res.read()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError(name)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        if hashlib.sha256(file.read_bytes()).hexdigest() != expected:
            raise ValueError(name)


def hermes(folder):
    logger = logging.Logger("silent", logging.CRITICAL)
    ns = dict(
        logger=logger,
        re=re,
        json=json,
        httpx=httpx,
        urlparse=urlparse,
        hashlib=hashlib,
        BaseWebSearchProvider=object,
        provider_env=lambda key: "https://fixture.invalid",
        redact_exact_values=lambda value: value,
    )

    def extract(file, names="", spans=()):
        path = CACHE / "h" / file
        tree = ast.parse(path.read_text("utf8"))
        tree.body = [
            n
            for n in tree.body
            if getattr(n, "name", "") in names.split() or any(a <= n.lineno <= b for a, b in spans)
        ]
        exec(compile(tree, str(path), "exec"), ns)

    extract("plugins/web/_common.py", "http_get_json search_fail")
    extract("plugins/web/searxng/provider.py", "SearXNGWebSearchProvider")
    extract("plugins/web/brave_free/provider.py", "BraveFreeWebSearchProvider", [(17, 17)])
    out = {}
    errors = ['{"reason":"invalid_region"}', '{"reason":"missing_query"}']
    for provider in ["SearXNGWebSearchProvider", "BraveFreeWebSearchProvider"]:
        obj = ns[provider]()
        answers = []
        for detail in errors:
            resp = httpx.Response(
                400, text=detail, request=httpx.Request("GET", "https://fixture.invalid")
            )
            with patch.object(httpx, "get", return_value=resp):
                answers.append(obj.search("rain"))
        assert answers[0] == answers[1] and "400" in answers[0]["error"]
        out[provider] = answers
    extract(
        "tools/registry.py", "_bound_error_text _bound_json_error_result tool_error", [(50, 53)]
    )
    extract(
        "tools/results.py", "truncation_notice head_tail_split truncate_head_tail", [(221, 221)]
    )
    extract(
        "tools/mcp/schema.py", "_truncate_mcp_text_result _strip_reserved_meta_keys", [(487, 487)]
    )
    extract("tools/mcp/models.py", "mcp_field _sanitize_error", [(146, 153)])
    extract("utils/text.py", "strip_unicode_tags", [(24, 24)])
    extract(
        "tools/mcp/handlers.py",
        "_error_result_text _render_content_blocks "
        "_capped_structured_content _render_call_tool_result",
    )

    def render(text, err=False, structured=None):
        obj = NS(content=[NS(text=text)], isError=err, structuredContent=structured)
        return json.loads(ns["_render_call_tool_result"](obj, "fixture", for_model=True))

    with patch.dict(sys.modules, {"utils.text": NS(strip_unicode_tags=ns["strip_unicode_tags"])}):
        pair = [render("Invalid input", True, {"reason": d}) for d in errors]
        assert pair[0] == pair[1] and pair[0] == {"error": "Invalid input"}
        out["mcp_error_structured"] = pair
        long_errors = [render("x" * 9100 + d, True) for d in errors]
        assert long_errors[0] == long_errors[1] and "truncated" in long_errors[0]["error"]
        assert render(errors[0], True) != render(errors[1], True)
        out["mcp_error_long"] = {
            "same": True,
            "length": len(long_errors[0]["error"]),
            "ending": long_errors[0]["error"][-17:],
            "short_distinguishable": True,
        }
    generic = [
        ns["_bound_json_error_result"](json.dumps({"error": "x" * 9100 + d})) for d in errors
    ]
    assert generic[0] == generic[1]
    out["top_level_json_error_same"] = True
    evidence = "EXACT-CLAUSE-61"

    def text_at(pos, size):
        return "x" * pos + evidence + "y" * (size - pos - len(evidence))

    for size in (250000, 2100000):
        x = text_at(850000 if size > 2000000 else size // 2, size)
        got = render(x)["result"]
        assert (evidence in got) == (size == 250000)
        out["mcp_" + str(size)] = {"in_handler_result": evidence in got, "cut": "TRUNCATED" in got}
    extract("tools/web_tools_truncate.py", "_store_full_text _truncate_with_footer", [(19, 22)])
    extract("tools/web_result_cache.py", "_host_slug extract_cache_put _content_sha")
    ns.update(
        _cacheable=lambda u: True,
        _entry_file_path=lambda *a: folder / "ttl.txt",
        _index_lock=__import__("threading").Lock(),
        _load_index=lambda: {},
        _save_index=lambda i: None,
        _url_digest=lambda *a: "fixture",
        time=__import__("time"),
    )
    modules = {
        "hermes_constants": NS(get_hermes_dir=lambda *a: folder),
        "tools.web_result_cache": NS(_host_slug=ns["_host_slug"]),
        "tools.web_tools_truncate": NS(MAX_STORED_TEXT_CHARS=ns["MAX_STORED_TEXT_CHARS"]),
        "terminal_backends.credential_files": NS(to_agent_visible_cache_path=lambda p: p),
        "utils.spill_safety": NS(
            write_text_exclusive=lambda p, v, **kw: p.write_text(v, encoding="utf8")
        ),
    }
    with patch.dict(sys.modules, modules):
        for pos, size in [(2050000, 2100000), (125000, 250000)]:
            url = f"https://fixture.invalid/{size}"
            page = text_at(pos, size)
            visible, cut = ns["_truncate_with_footer"](page, url, ns["DEFAULT_EXTRACT_CHAR_LIMIT"])
            file = Path(visible.split("Full text saved to: ")[1].splitlines()[0])
            saved = file.read_text("utf8")
            cached = ns["extract_cache_put"](url, page)
            assert cut and evidence not in visible
            assert (evidence in saved) == cached == (size == 250000)
            out["extract_" + str(size)] = {
                "inline": evidence in visible,
                "paging_file": evidence in saved,
                "file_has_truncation_note": "stored copy truncated" in saved,
                "ttl_cache_put": cached,
                "footer_calls_file_complete": "file is the complete page" in visible,
            }
    return out


async def local():
    from uuid import uuid4

    from my_agent.tools.adapters.httpx_web import HttpxWebClient
    from my_agent.tools.adapters.searxng_search import SearxngSearchClient
    from my_agent.tools.builtin.web import WebFetchTool
    from my_agent.tools.failures import PublicHttpToolError
    from my_agent.tools.protocol import ToolExecutionContext

    s = []
    web = []
    with tempfile.TemporaryDirectory() as td:
        for text in ["invalid_region", "missing_query"]:

            def reply(request, reason=text):
                return httpx.Response(400, json={"reason": reason})

            args = dict(
                allow_private_networks=True,
                allowed_domains=("api.test",),
                transport=httpx.MockTransport(reply),
            )
            try:
                await SearxngSearchClient("https://api.test/search", **args).search(
                    "rain", max_results=1, language=None, timeout_seconds=2
                )
            except RuntimeError as exc:
                s.append(str(exc))
            try:
                await WebFetchTool(HttpxWebClient(**args)).execute(
                    {"url": "https://api.test/search"},
                    ToolExecutionContext(run_id=uuid4(), workspace=Path(td)),
                )
            except PublicHttpToolError as exc:
                web.append(exc.source_response.excerpt)
    assert len(s) == len(web) == 2 and s[0] == s[1] and web[0] != web[1]
    return dict(searxng=s, web_fetch=web)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Do not disable assertions")
    verify()
    with tempfile.TemporaryDirectory() as tmp:
        result = {"hermes": hermes(Path(tmp))}
    result["my_agent"] = asyncio.run(local())
    result["openclaw"] = json.loads(
        subprocess.check_output(
            ["node", str(HERE / "check.mjs"), str(CACHE / "o")], encoding="utf8"
        )
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
