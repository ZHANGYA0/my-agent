# ruff: noqa: E501
"""在现有 Sandbox 中用 Node + Chrome DevTools Protocol 执行有界浏览器步骤。"""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.external_protocol import (
    BrowserInteractionResult,
    BrowserInteractionStep,
)
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext


class SandboxedChromiumInteraction:
    def __init__(
        self,
        sandbox: SandboxBackend,
        browser_executable: str,
        automation_runtime: str,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
    ) -> None:
        self._sandbox = sandbox
        self._browser_executable = browser_executable
        self._automation_runtime = automation_runtime
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains

    async def interact(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
    ) -> BrowserInteractionResult:
        await validate_network_target(
            url,
            allow_private_networks=self._allow_private_networks,
            allowed_domains=self._allowed_domains,
        )
        profile = context.workspace / ".my-agent" / "browser-actions" / str(uuid4())
        download_step = next((step for step in steps if step.action == "download"), None)
        destination: Path | None = None
        if download_step is not None:
            assert download_step.destination is not None
            destination = (context.workspace / download_step.destination).resolve()
            if not destination.is_relative_to(context.workspace.resolve()):
                raise PermissionError("Browser download destination escapes workspace.")
            if destination.exists():
                raise FileExistsError("Browser download destination already exists.")
            destination.parent.mkdir(parents=True, exist_ok=True)
        configuration = {
            "browser": self._browser_executable,
            "profile": self._sandbox.workspace_path(profile),
            "url": url,
            "steps": [step.model_dump(mode="json") for step in steps],
            "allowedDomains": list(self._allowed_domains),
            "allowPrivate": self._allow_private_networks,
            "resolverRule": self._host_resolver_rule(),
            "maxChars": max_bytes,
            "downloadDirectory": (
                self._sandbox.workspace_path(destination.parent)
                if destination is not None
                else None
            ),
            "downloadDestination": (
                self._sandbox.workspace_path(destination) if destination is not None else None
            ),
        }
        encoded = base64.b64encode(
            json.dumps(configuration, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        script = f"{_NODE_SCRIPT}\nawait main(JSON.parse(Buffer.from('{encoded}', 'base64')));\n"
        profile.mkdir(parents=True, exist_ok=False)
        try:
            result = await self._sandbox.execute(
                CommandRequest(
                    executable=self._automation_runtime,
                    arguments=["--input-type=module", "-"],
                    cwd=context.workspace,
                    stdin=script,
                    workspace_access="write",
                    timeout_seconds=timeout_seconds,
                )
            )
            if result.timed_out:
                raise TimeoutError("Browser interaction exceeded its timeout.")
            if result.exit_code != 0:
                raise RuntimeError(f"Browser interaction exited with code {result.exit_code}.")
            payload: object = json.loads(result.stdout)
            if not isinstance(payload, dict):
                raise ValueError("Browser interaction returned an invalid result.")
            typed_payload = cast(dict[str, Any], payload)
            sensitive_values = [
                step.value for step in steps if step.sensitive_value and step.value is not None
            ]
            for field in ("url", "title", "html"):
                field_value = typed_payload.get(field)
                if isinstance(field_value, str):
                    for secret in sensitive_values:
                        field_value = field_value.replace(secret, "[REDACTED]")
                    typed_payload[field] = field_value
            if destination is not None:
                if not destination.is_file():
                    raise FileNotFoundError("Approved browser download did not create its target.")
                typed_payload["path"] = str(destination)
            return BrowserInteractionResult.model_validate(typed_payload)
        finally:
            await asyncio.to_thread(shutil.rmtree, profile, True)

    def _host_resolver_rule(self) -> str:
        if "*" in self._allowed_domains:
            return "EXCLUDE *"
        exclusions = ", ".join(
            f"EXCLUDE {domain}" for domain in self._allowed_domains if domain != "*"
        )
        return f"MAP * ~NOTFOUND{', ' + exclusions if exclusions else ''}"


_NODE_SCRIPT = r"""
import { spawn } from 'node:child_process';
import { mkdir, readFile, readdir, rename, rm } from 'node:fs/promises';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class CdpClient {
  constructor(url, onEvent) {
    this.url = url;
    this.onEvent = onEvent;
    this.nextId = 1;
    this.pending = new Map();
  }
  async connect() {
    await new Promise((resolve, reject) => {
      this.ws = new WebSocket(this.url);
      this.ws.onopen = resolve;
      this.ws.onerror = () => reject(new Error('CDP websocket connection failed'));
      this.ws.onmessage = async (event) => {
        const message = JSON.parse(String(event.data));
        if (message.id) {
          const pending = this.pending.get(message.id);
          if (!pending) return;
          this.pending.delete(message.id);
          if (message.error) pending.reject(new Error(message.error.message));
          else pending.resolve(message.result ?? {});
          return;
        }
        if (this.onEvent) await this.onEvent(message, this);
      };
    });
  }
  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  close() { if (this.ws) this.ws.close(); }
}

function domainAllowed(host, allowed) {
  const normalized = host.toLowerCase();
  return allowed.some((entry) => {
    const rule = entry.toLowerCase();
    return rule === '*' || normalized === rule || (rule.startsWith('*.') && normalized.endsWith(rule.slice(1)));
  });
}

function urlAllowed(raw, config) {
  const parsed = new URL(raw);
  if (['about:', 'data:', 'blob:'].includes(parsed.protocol)) return true;
  if (!['http:', 'https:'].includes(parsed.protocol)) return false;
  return domainAllowed(parsed.hostname, config.allowedDomains);
}

async function evaluate(page, expression) {
  const result = await page.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (result.exceptionDetails) throw new Error('Browser page script failed');
  return result.result?.value;
}

async function waitForDownload(directory, before, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const current = await readdir(directory);
    const found = current.find((name) => !before.has(name) && !name.endsWith('.crdownload'));
    if (found) return found;
    await sleep(100);
  }
  throw new Error('Browser download timed out');
}

async function main(config) {
  await mkdir(config.profile, { recursive: true });
  const chrome = spawn(config.browser, [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-component-update', '--disable-sync',
    '--metrics-recording-only', '--remote-debugging-port=0',
    `--host-resolver-rules=${config.resolverRule}`,
    `--user-data-dir=${config.profile}`, 'about:blank'
  ], { stdio: 'ignore' });
  let page;
  let browser;
  try {
    let active;
    for (let attempt = 0; attempt < 100; attempt++) {
      try { active = await readFile(`${config.profile}/DevToolsActivePort`, 'utf8'); break; }
      catch { await sleep(100); }
    }
    if (!active) throw new Error('Chrome DevTools endpoint was not created');
    const [port, browserPath] = active.trim().split(/\r?\n/);
    browser = new CdpClient(`ws://127.0.0.1:${port}${browserPath}`);
    await browser.connect();
    const targets = await fetch(`http://127.0.0.1:${port}/json/list`).then((response) => response.json());
    const target = targets.find((item) => item.type === 'page');
    if (!target) throw new Error('Chrome page target was not found');
    page = new CdpClient(target.webSocketDebuggerUrl, async (message, client) => {
      if (message.method !== 'Fetch.requestPaused') return;
      const requestUrl = message.params.request.url;
      if (urlAllowed(requestUrl, config)) {
        await client.send('Fetch.continueRequest', { requestId: message.params.requestId });
      } else {
        await client.send('Fetch.failRequest', { requestId: message.params.requestId, errorReason: 'BlockedByClient' });
      }
    });
    await page.connect();
    await page.send('Page.enable');
    await page.send('Runtime.enable');
    await page.send('Fetch.enable', { patterns: [{ urlPattern: '*' }] });
    await page.send('Page.navigate', { url: config.url });
    await sleep(800);
    for (const step of config.steps) {
      if (step.action === 'wait') { await sleep(step.wait_ms); continue; }
      const selector = JSON.stringify(step.selector);
      if (step.action === 'fill') {
        const value = JSON.stringify(step.value ?? '');
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error('selector'); el.focus(); el.value=${value}; el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true})); return true; })()`);
      } else if (step.action === 'click') {
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error('selector'); el.click(); return true; })()`);
      } else if (step.action === 'submit') {
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error('selector'); const form=el.tagName==='FORM'?el:el.closest('form'); if(form) form.requestSubmit(); else el.click(); return true; })()`);
      } else if (step.action === 'download') {
        await mkdir(config.downloadDirectory, { recursive: true });
        const before = new Set(await readdir(config.downloadDirectory));
        await browser.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: config.downloadDirectory, eventsEnabled: true });
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error('selector'); el.click(); return true; })()`);
        const downloaded = await waitForDownload(config.downloadDirectory, before, 15000);
        const source = `${config.downloadDirectory}/${downloaded}`;
        if (source !== config.downloadDestination) await rename(source, config.downloadDestination);
      }
      await sleep(step.wait_ms);
    }
    const finalUrl = await evaluate(page, 'location.href');
    const title = await evaluate(page, 'document.title');
    const html = await evaluate(page, 'document.documentElement.outerHTML');
    const visible = String(html).slice(0, config.maxChars);
    process.stdout.write(JSON.stringify({ url: finalUrl, title, html: visible, truncated: String(html).length > visible.length }));
  } finally {
    if (page) page.close();
    if (browser) browser.close();
    chrome.kill('SIGKILL');
    await rm(config.profile, { recursive: true, force: true }).catch(() => {});
  }
}
"""
