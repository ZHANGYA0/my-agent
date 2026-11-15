# ruff: noqa: E501
"""在现有 Sandbox 中用 Node + Chrome DevTools Protocol 执行有界浏览器步骤。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import shutil
from pathlib import Path
from time import monotonic
from typing import Any, cast
from uuid import uuid4

from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.adapters.media_recovery import (
    MEDIA_AUDIT_PREFIX,
    MEDIA_RECOVERY_VERSION,
    RECOVERABLE_MEDIA_CODES,
    safe_media_state,
    target_initialization_url,
)
from my_agent.tools.external_protocol import (
    BrowserInteractionResult,
    BrowserInteractionStep,
)
from my_agent.tools.failures import (
    PublicMediaToolError,
    PublicToolError,
    ToolFailureCode,
    browser_error_evidence,
)
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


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
        session: dict[str, Any] | None = None,
    ) -> BrowserInteractionResult:
        started = monotonic()
        deadline = started + timeout_seconds
        source_hash = hashlib.sha256(await asyncio.to_thread(Path(__file__).read_bytes)).hexdigest()
        has_seek = any(step.action == "seek" for step in steps)
        current_url = url
        for attempt in range(2):
            strategy = "initial" if attempt == 0 else "fresh_player"
            remaining = deadline - monotonic()
            if has_seek:
                await self._media_audit(
                    context,
                    attempt,
                    strategy,
                    "attempt",
                    "started",
                    started,
                    source_hash=source_hash,
                    remaining_seconds=max(0, remaining),
                )
            try:
                result = await self._interact_once(
                    current_url,
                    steps,
                    timeout_seconds=max(0.001, remaining),
                    max_bytes=max_bytes,
                    context=context,
                    fresh_player=attempt == 1,
                    attempt=attempt,
                    started=started,
                    session=session,
                )
            except PublicToolError as error:
                if has_seek:
                    artifact_path: str | None = None
                    for step in steps:
                        if step.action != "screenshot" or step.destination is None:
                            continue
                        candidate = (context.workspace / step.destination).resolve()
                        if candidate.is_relative_to(
                            context.workspace.resolve()
                        ) and await asyncio.to_thread(candidate.is_file):
                            artifact_path = candidate.relative_to(
                                context.workspace.resolve()
                            ).as_posix()
                    await self._media_audit(
                        context,
                        attempt,
                        strategy,
                        "attempt",
                        "failed",
                        started,
                        error_code=error.code.value,
                        state=error.media_state if isinstance(error, PublicMediaToolError) else {},
                        artifact_status=(
                            "file_present_not_delivered"
                            if artifact_path
                            else "no_verified_delivery"
                        ),
                        artifact_path=artifact_path,
                    )
                alternate = target_initialization_url(url, steps)
                remaining = deadline - monotonic()
                if (
                    attempt
                    or error.code.value not in RECOVERABLE_MEDIA_CODES
                    or alternate is None
                    or remaining < 20
                ):
                    raise
                await self._media_audit(
                    context,
                    attempt,
                    strategy,
                    "rebuild",
                    "started",
                    started,
                    remaining_seconds=remaining,
                    reason_code=error.code.value,
                )
                current_url = alternate
            else:
                if has_seek:
                    await self._media_audit(
                        context,
                        attempt,
                        strategy,
                        "attempt",
                        "completed",
                        started,
                        artifact_path=result.path,
                        capture_verification=result.capture_verification,
                        state=(
                            result.media_observations[0].model_dump()
                            if result.media_observations
                            else {}
                        ),
                    )
                return result
        raise AssertionError("Unreachable bounded media recovery state")

    @staticmethod
    async def _media_audit(
        context: ToolExecutionContext,
        attempt: int,
        strategy: str,
        stage: str,
        outcome: str,
        started: float,
        *,
        state: object = None,
        **facts: Any,
    ) -> None:
        await context.report_progress(
            ToolProgress(
                completed=attempt,
                total=2,
                unit="browser_media_attempt",
                message=f"Media {strategy}: {stage} {outcome}",
                diagnostics={
                    "version": MEDIA_RECOVERY_VERSION,
                    "attempt": attempt + 1,
                    "strategy": strategy,
                    "stage": stage,
                    "outcome": outcome,
                    "elapsed_ms": round((monotonic() - started) * 1000, 3),
                    "state": safe_media_state(state),
                    **facts,
                },
            )
        )

    async def _interact_once(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
        fresh_player: bool = False,
        attempt: int = 0,
        started: float | None = None,
        session: dict[str, Any] | None = None,
    ) -> BrowserInteractionResult:
        if url:
            await validate_network_target(
                url,
                allow_private_networks=self._allow_private_networks,
                allowed_domains=self._allowed_domains,
            )
        profile = context.workspace / ".my-agent" / "browser-actions" / str(uuid4())
        output_step = next(
            (step for step in steps if step.action in {"download", "screenshot"}), None
        )
        destination: Path | None = None
        if output_step is not None:
            assert output_step.destination is not None
            destination = (context.workspace / output_step.destination).resolve()
            if not destination.is_relative_to(context.workspace.resolve()):
                raise PermissionError("Browser output destination escapes workspace.")
            if destination.exists():
                raise FileExistsError("Browser output destination already exists.")
            destination.parent.mkdir(parents=True, exist_ok=True)
        configuration = {
            "browser": self._browser_executable,
            "profile": self._sandbox.workspace_path(profile),
            "url": url,
            "steps": [step.model_dump(mode="json") for step in steps],
            "allowedDomains": list(self._allowed_domains),
            "allowPrivate": self._allow_private_networks,
            "resolverRule": self._host_resolver_rule(),
            "maxBytes": max_bytes,
            "mediaTimeoutMs": max(1, timeout_seconds * 1000 - 2000),
            "freshPlayer": fresh_player,
            "downloadDirectory": (
                self._sandbox.workspace_path(destination.parent)
                if destination is not None
                and output_step is not None
                and output_step.action == "download"
                else None
            ),
            "downloadDestination": (
                self._sandbox.workspace_path(destination)
                if destination is not None
                and output_step is not None
                and output_step.action == "download"
                else None
            ),
            "screenshotDestination": (
                self._sandbox.workspace_path(destination)
                if destination is not None
                and output_step is not None
                and output_step.action == "screenshot"
                else None
            ),
        }
        if session is not None:
            configuration.update(
                {
                    "port": session["port"],
                    "endpoint": session["endpoint"],
                    "targetId": session["target_id"],
                    "persistent": True,
                    "navigate": bool(url),
                }
            )
        encoded = base64.b64encode(
            json.dumps(configuration, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        script = (
            f"{_NODE_SCRIPT}\nawait main(JSON.parse(Buffer.from('{encoded}', 'base64')))"
            ".catch(error => { "
            "process.stdout.write(JSON.stringify({error_code:error.failureCode ?? "
            "(String(error.message).match(/^(?:MEDIA_[A-Z_]+|SOURCE_RESPONSE_TRUNCATED)$/)?.[0]) "
            "?? 'BROWSER_ACTION_FAILED', "
            "media_state:error.mediaState, diagnostic:describeError(error), "
            "execution:executionState})); "
            "process.exitCode=1; });\n"
        )
        sensitive_values = tuple(
            step.value for step in steps if step.sensitive_value and step.value is not None
        )
        # Node syntax/startup errors may echo the source line containing the encoded
        # configuration. Mask that representation too, not just the literal token.
        diagnostic_secrets = (*sensitive_values, encoded) if sensitive_values else ()
        if session is not None:
            diagnostic_secrets = (
                *diagnostic_secrets,
                encoded,
                session["endpoint"],
                session["page_endpoint"],
            )

        def failure_error(
            diagnostics: dict[str, object],
            *,
            code: str | None = None,
            media_state: dict[str, object] | None = None,
            truncated: bool = False,
        ) -> PublicToolError:
            error = (
                PublicMediaToolError(ToolFailureCode(code), media_state or {})
                if code in _MEDIA_ERROR_CODES
                else PublicToolError(
                    ToolFailureCode.SOURCE_RESPONSE_TRUNCATED
                    if code == "SOURCE_RESPONSE_TRUNCATED"
                    else ToolFailureCode.BROWSER_ACTION_FAILED
                )
            )
            error.source_response = browser_error_evidence(
                diagnostics,
                secret_values=diagnostic_secrets,
                truncated=truncated,
            )
            return error

        if session is None:
            profile.mkdir(parents=True, exist_ok=False)
        try:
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
            except Exception as error:
                raise failure_error(
                    {
                        "phase": "sandbox_execute",
                        "exception_type": type(error).__name__,
                        "message": str(error),
                    }
                ) from error
            # Persist bounded facts even when the process fails or a later attempt succeeds.
            for line in result.stderr.splitlines()[:256]:
                if not line.startswith(MEDIA_AUDIT_PREFIX) or len(line) > 8192:
                    continue
                try:
                    raw_record: object = json.loads(line[len(MEDIA_AUDIT_PREFIX) :])
                except ValueError:
                    continue
                if not isinstance(raw_record, dict):
                    continue
                record = cast(dict[str, Any], raw_record)
                if (
                    not isinstance(record.get("stage"), str)
                    or record.get("stage")
                    not in {
                        "seek",
                        "normal_play",
                        "target_ready",
                        "capture",
                    }
                    or not isinstance(record.get("outcome"), str)
                    or record.get("outcome") not in {"started", "completed", "failed"}
                ):
                    continue
                code = record.get("error_code")
                process_elapsed = record.get("process_elapsed_ms")
                await self._media_audit(
                    context,
                    attempt,
                    "fresh_player" if fresh_player else "initial",
                    record["stage"],
                    record["outcome"],
                    started or monotonic(),
                    state=record.get("state"),
                    error_code=code
                    if isinstance(code, str) and code in _MEDIA_ERROR_CODES
                    else None,
                    process_elapsed_ms=(
                        process_elapsed
                        if isinstance(process_elapsed, (int, float))
                        and 0 <= process_elapsed <= 600000
                        else None
                    ),
                )
            if result.timed_out or result.exit_code != 0:
                try:
                    failure = json.loads(result.stdout)
                except (ValueError, TypeError):
                    failure = {}
                code: object = (
                    cast(dict[str, object], failure).get("error_code")
                    if isinstance(failure, dict)
                    else None
                )
                failure_data = cast(dict[str, object], failure) if isinstance(failure, dict) else {}
                raw_state = failure_data.get("media_state")
                execution = failure_data.get("execution")
                if execution is None:
                    for line in reversed(result.stderr.splitlines()):
                        if line.startswith("MY_AGENT_BROWSER_PROGRESS "):
                            try:
                                execution = json.loads(line.split(" ", 1)[1])
                                break
                            except ValueError:
                                continue
                raise failure_error(
                    {
                        "phase": "browser_process",
                        "exit_code": result.exit_code,
                        "execution": execution,
                        "timed_out": result.timed_out,
                        "timeout_seconds": timeout_seconds,
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                        "capture": {
                            "truncated": result.truncated,
                            "capture_error": result.capture_error,
                            "recoverable": result.recoverable,
                        },
                    },
                    code=code if isinstance(code, str) else None,
                    media_state=cast(dict[str, object], raw_state)
                    if isinstance(raw_state, dict)
                    else None,
                    truncated=result.truncated,
                )
            try:
                payload: object = json.loads(result.stdout)
                if not isinstance(payload, dict):
                    raise ValueError("Browser interaction returned an invalid result.")
            except ValueError as error:
                raise failure_error(
                    {
                        "phase": "decode_browser_result",
                        "exception_type": type(error).__name__,
                        "message": str(error),
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    }
                ) from error
            typed_payload = cast(dict[str, Any], payload)
            for field in ("url", "title", "html"):
                field_value = typed_payload.get(field)
                if isinstance(field_value, str):
                    for secret in sensitive_values:
                        field_value = field_value.replace(secret, "[REDACTED]")
                    typed_payload[field] = field_value
            try:
                if destination is not None:
                    if not destination.is_file():
                        raise FileNotFoundError(
                            "Approved browser action did not create its target."
                        )
                    if destination.stat().st_size > 10 * 1024 * 1024:
                        destination.unlink(missing_ok=True)
                        raise ValueError("Browser output exceeds the 10 MiB limit.")
                    typed_payload["path"] = destination.relative_to(
                        context.workspace.resolve()
                    ).as_posix()
                return BrowserInteractionResult.model_validate(typed_payload)
            except Exception as error:
                raise failure_error(
                    {
                        "phase": "validate_browser_output",
                        "exception_type": type(error).__name__,
                        "message": str(error),
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    }
                ) from error
        finally:
            if session is None:
                await asyncio.to_thread(shutil.rmtree, profile, True)

    def _host_resolver_rule(self) -> str:
        if "*" in self._allowed_domains:
            return "EXCLUDE *"
        exclusions = ", ".join(
            f"EXCLUDE {domain}" for domain in self._allowed_domains if domain != "*"
        )
        return f"MAP * ~NOTFOUND{', ' + exclusions if exclusions else ''}"


_MEDIA_ERROR_CODES = frozenset(
    {
        "MEDIA_NOT_FOUND",
        "MEDIA_METADATA_TIMEOUT",
        "MEDIA_UNAVAILABLE",
        "MEDIA_PLAY_FAILED",
        "MEDIA_TIME_OUT_OF_RANGE",
        "MEDIA_SEEK_TIMEOUT",
        "MEDIA_FRAME_TIMEOUT",
        "MEDIA_POSITION_MISMATCH",
        "MEDIA_FRAME_OBSCURED",
    }
)

_NODE_SCRIPT = r"""
import { spawn } from 'node:child_process';
import { mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let executionState = {phase:'initialization',completed_steps:0,step_index:null,action:null,selector:null};
function progress(phase, step = null, index = null) {
  executionState = {phase,completed_steps:executionState.completed_steps,
    step_index:index,step_index_base:1,action:step?.action??null,selector:step?.selector??null};
  // Persist progress before blocking operations so a sandbox timeout still has a site.
  // Never include a fill value or the whole configuration in progress records.
  process.stderr.write('MY_AGENT_BROWSER_PROGRESS '+JSON.stringify(executionState)+'\n');
}
const mediaAuditStarted=performance.now();
function mediaAudit(stage,outcome,state={},error_code=null){
  process.stderr.write('MY_AGENT_MEDIA_AUDIT '+JSON.stringify({stage,outcome,state,error_code,process_elapsed_ms:performance.now()-mediaAuditStarted})+'\n');
}
function describeError(error) {
  if (!(error instanceof Error)) return {thrown_value:error};
  return {name:error.name,message:error.message,stack:error.stack,
    ...Object.fromEntries(Object.entries(error)),
    ...(error.cause === undefined ? {} : {cause:describeError(error.cause)})};
}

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
      this.ws.onerror = (event) => {
        const error = new Error(event.message ?? 'CDP websocket connection failed');
        if (event.error) error.cause=event.error;
        error.websocket={url:this.url,type:event.type};
        this.fail(error);
        reject(error);
      };
      this.ws.onclose = (event) => {
        const error = new Error('CDP websocket closed');
        error.websocket={url:this.url,code:event.code,reason:event.reason,wasClean:event.wasClean};
        this.fail(error);
      };
      this.ws.onmessage = async (event) => {
        let message;
        try {message = JSON.parse(String(event.data));}
        catch(error) {error.rawResponse=String(event.data);this.fail(error);return;}
        if (message.id) {
          const pending = this.pending.get(message.id);
          if (!pending) return;
          this.pending.delete(message.id);
          if (message.error) {
            const error = new Error(message.error.message);
            error.protocolError = message.error;
            error.protocolMethod = pending.method;
            pending.reject(error);
          }
          else pending.resolve(message.result ?? {});
          return;
        }
        if (this.onEvent) {
          try {await this.onEvent(message, this);}
          catch(error) {error.protocolEvent=message;this.fail(error);}
        }
      };
    });
  }
  send(method, params = {}) {
    if (this.failure) return Promise.reject(this.failure);
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject, method });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  fail(error) {
    this.failure=error;
    for (const pending of this.pending.values()) pending.reject(error);
    this.pending.clear();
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
  if (result.exceptionDetails) {
    const description = String(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text);
    const error = new Error(description);
    error.pageException = result.exceptionDetails;
    const code = description.match(/^(?:Error: )?(MEDIA_[A-Z_]+)(?:\n|$)/)?.[1];
    if (code) error.failureCode = code;
    throw error;
  }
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

async function handleRequestPaused(message, client, config) {
  if (message.method !== 'Fetch.requestPaused') return;
  const requestUrl = message.params.request.url;
  try {
    if (urlAllowed(requestUrl, config)) {
      await client.send('Fetch.continueRequest', { requestId: message.params.requestId });
    } else {
      await client.send('Fetch.failRequest', { requestId: message.params.requestId, errorReason: 'BlockedByClient' });
    }
  } catch (error) {
    // A page can cancel an intercepted request before Chrome processes our reply.
    // Its vanished interception is harmless; all other protocol errors stay fatal.
    if (error?.protocolError?.code === -32602
        && /^Invalid InterceptionId\.?$/.test(error.protocolError.message)
        && ['Fetch.continueRequest','Fetch.failRequest'].includes(error.protocolMethod)) return;
    throw error;
  }
}

async function main(config) {
  const mediaDeadline=performance.now()+(config.mediaTimeoutMs??88000);
  progress('browser_launch');
  await mkdir(config.profile, { recursive: true });
  const chrome = config.persistent ? null : spawn(config.browser, [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-component-update', '--disable-sync',
    '--autoplay-policy=no-user-gesture-required',
    '--metrics-recording-only', '--remote-debugging-port=0',
    `--host-resolver-rules=${config.resolverRule}`,
    `--user-data-dir=${config.profile}`, 'about:blank'
  ], { stdio: ['ignore','ignore','pipe'] });
  let launchError;
  chrome?.on('error', error => {launchError=error;});
  chrome?.stderr.on('data', chunk => process.stderr.write(chunk));
  let page;
  let browser;
  try {
    let active = config.persistent ? `${config.port}\n${new URL(config.endpoint).pathname}` : null;
    for (let attempt = 0; !active && attempt < 100; attempt++) {
      if (launchError) throw launchError;
      try { active = await readFile(`${config.profile}/DevToolsActivePort`, 'utf8'); break; }
      catch { await sleep(100); }
    }
    if (!active) throw new Error('Chrome DevTools endpoint was not created');
    progress('browser_connect');
    const [port, browserPath] = active.trim().split(/\r?\n/);
    browser = new CdpClient(`ws://127.0.0.1:${port}${browserPath}`);
    await browser.connect();
    const targets = await fetch(`http://127.0.0.1:${port}/json/list`).then((response) => response.json());
    const target = targets.find((item) => item.type === 'page' && (!config.targetId || item.id === config.targetId));
    if (!target) throw new Error('Chrome page target was not found');
    let documentStatus = null;
    let mainFrame = null;
    page = new CdpClient(target.webSocketDebuggerUrl, (message, client) => {
      if(message.method==='Network.responseReceived' && message.params.type==='Document'
         && message.params.frameId===mainFrame) documentStatus=message.params.response.status;
      return handleRequestPaused(message, client, config);
    });
    await page.connect();
    await page.send('Page.enable');
    await page.send('Runtime.enable');
    mainFrame=(await page.send('Page.getFrameTree')).frameTree.frame.id;
    await page.send('Network.enable');
    await page.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 720, deviceScaleFactor: 1, mobile: false });
    await page.send('Fetch.enable', { patterns: [{ urlPattern: '*' }] });
    if (!config.persistent || config.navigate) {
      progress('navigation');
      const navigation = await page.send('Page.navigate', { url: config.url });
      if (navigation.errorText) {
        const error = new Error(navigation.errorText);
        error.navigationResult = navigation;
        throw error;
      }
      await sleep(800);
    }
    const mediaObservations = [];
    for (const [index, step] of config.steps.entries()) {
      progress('step',step,index+1);
      if (step.action === 'wait') {
        await sleep(step.wait_ms);
        executionState.completed_steps++;
        progress('step_completed',step,index+1);
        continue;
      }
      const selector = JSON.stringify(step.selector);
      const missingSelector = JSON.stringify(`No element matched selector: ${step.selector}`);
      if (step.action === 'fill') {
        const value = JSON.stringify(step.value ?? '');
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error(${missingSelector}); el.focus(); el.value=${value}; el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true})); return true; })()`);
      } else if (step.action === 'click') {
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error(${missingSelector}); el.click(); return true; })()`);
      } else if (step.action === 'submit') {
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error(${missingSelector}); const form=el.tagName==='FORM'?el:el.closest('form'); if(form) form.requestSubmit(); else el.click(); return true; })()`);
      } else if (step.action === 'download') {
        await mkdir(config.downloadDirectory, { recursive: true });
        const before = new Set(await readdir(config.downloadDirectory));
        await browser.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: config.downloadDirectory, eventsEnabled: true });
        await evaluate(page, `(() => { const el=document.querySelector(${selector}); if(!el) throw new Error(${missingSelector}); el.click(); return true; })()`);
        progress('download_wait',step,index+1);
        const downloaded = await waitForDownload(config.downloadDirectory, before, 15000);
        const source = `${config.downloadDirectory}/${downloaded}`;
        if (source !== config.downloadDestination) await rename(source, config.downloadDestination);
      } else if (step.action === 'seek') {
        const seconds = Number(step.time_seconds);
        const preciseSeek = async()=>await evaluate(page, `(async () => {
          const overallDeadline=performance.now()+${Math.max(1,mediaDeadline-performance.now())};
          // Client-rendered players may create their media element after navigation.
          // Bound the locator wait; the sandbox still owns the overall deadline.
          let el=document.querySelector(${selector});
          const locatorDeadline=Math.min(performance.now()+10000,overallDeadline);
          while (!(el instanceof HTMLMediaElement)) {
            if (performance.now()>locatorDeadline) throw new Error('MEDIA_NOT_FOUND');
            await new Promise(resolve=>setTimeout(resolve,50));
            el=document.querySelector(${selector});
          }
          try {
          const waitFor = async (predicate, milliseconds, code) => {
            const deadline=Math.min(performance.now()+milliseconds,overallDeadline);
            while (!predicate()) {
              if (el.error) throw new Error('MEDIA_UNAVAILABLE');
              if (performance.now()>deadline) throw new Error(code);
              await new Promise(resolve=>setTimeout(resolve,50));
            }
          };
          el.muted=true;
          await waitFor(()=>el.readyState>=1,10000,'MEDIA_METADATA_TIMEOUT');
          if (Number.isFinite(el.duration) && ${seconds}>=el.duration) throw new Error('MEDIA_TIME_OUT_OF_RANGE');
          el.pause();
          // A video frame covers [its PTS, next PTS), not target +/- a fixed tolerance.
          // Unsupported frame callbacks fail closed; never silently claim precise capture.
          if (typeof el.requestVideoFrameCallback!=='function') throw new Error('MEDIA_FRAME_TIMEOUT');
          let lastFrame=null;
          const seekFrame=async(position)=>{
            let frameTime=null;
            const frameId=el.requestVideoFrameCallback((now,metadata)=>{
              frameTime=metadata.mediaTime;lastFrame=frameTime;
            });
            try {
              el.currentTime=position;
              await waitFor(()=>!el.seeking && el.readyState>=2,15000,'MEDIA_SEEK_TIMEOUT');
              await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
              // Seeking within the same displayed frame need not emit another callback.
              if(frameTime===null && lastFrame!==null) frameTime=lastFrame;
              await waitFor(()=>frameTime!==null,5000,'MEDIA_FRAME_TIMEOUT');
              // 10us is numerical/clock rounding, not permission to select a nearby frame.
              if (!el.paused || Math.abs(el.currentTime-position)>0.00001 || frameTime>position+0.000001) throw new Error('MEDIA_POSITION_MISMATCH');
              return frameTime;
            } finally {el.pause();el.cancelVideoFrameCallback(frameId);}
          };
          // Establish an observed frame even when the initial target is the loaded first frame.
          await seekFrame(Math.min(${seconds}+1,el.duration-0.000001));
          let frameTime=await seekFrame(${seconds});
          let frameEnd=null;
          for(let offset=0.05;offset<=6.4;offset*=2){
            const position=Math.min(${seconds}+offset,el.duration-0.000001);
            if(position<=${seconds}) break;
            const next=await seekFrame(position);
            // A stale initial callback may precede another frame at/before target.
            if(next<=${seconds} && next>frameTime) frameTime=next;
            if(next>${seconds}){frameEnd=next;break;}
            if(position>=el.duration-0.000001){frameEnd=el.duration;break;}
          }
          if(frameEnd===null) throw new Error('MEDIA_FRAME_TIMEOUT');
          // Walk backwards from the observed successor until its predecessor is our frame.
          // The probe quantum is the microsecond precision of media timestamps, not a frame rate.
          let adjacent=false;
          for(let attempt=0;attempt<16;attempt++){
            if(frameEnd<=${seconds}) throw new Error('MEDIA_POSITION_MISMATCH');
            const previous=await seekFrame(frameEnd-0.000001);
            if(previous===frameTime){adjacent=true;break;}
            if(previous<=frameTime || previous>=frameEnd) throw new Error('MEDIA_POSITION_MISMATCH');
            if(previous<=${seconds}) frameTime=previous;
            else frameEnd=previous;
          }
          if(!adjacent || !(frameTime<=${seconds} && ${seconds}<frameEnd)) throw new Error('MEDIA_POSITION_MISMATCH');
          let selected=await seekFrame(${seconds});
          // Some decoders select the predecessor on an exact seek boundary.
          // Reposition only WITHIN the independently verified containing frame;
          // keep the requested instant unchanged and report the real clock.
          if(selected!==frameTime) selected=await seekFrame(frameTime+(frameEnd-frameTime)/2);
          if(selected!==frameTime) throw new Error('MEDIA_POSITION_MISMATCH');
          // Track the selected element/frame across post-seek waits and both sides of capture.
          globalThis.__myAgentMediaFrames ??= new Map();
          globalThis.__myAgentMediaFrames.get(${selector})?.cancel();
          const binding={element:el,source:el.currentSrc,frameTime};
          let watchId;
          const watch=(now,metadata)=>{binding.frameTime=metadata.mediaTime;watchId=el.requestVideoFrameCallback(watch);};
          watchId=el.requestVideoFrameCallback(watch);
          binding.cancel=()=>el.cancelVideoFrameCallback(watchId);
          globalThis.__myAgentMediaFrames.set(${selector},binding);
          return {selector:${selector},requested_seconds:${seconds},actual_seconds:el.currentTime,
                  duration_seconds:Number.isFinite(el.duration)?el.duration:null,ready_state:el.readyState,
                  frame_time_seconds:frameTime,frame_end_seconds:frameEnd,verification:'frame_interval',screenshot_verified:false};
          } catch (error) {
            return {error_code:error.message,media_state:{requested_seconds:${seconds},
              actual_seconds:el.currentTime,duration_seconds:Number.isFinite(el.duration)?el.duration:null,
              ready_state:el.readyState,network_state:el.networkState,media_error:el.error?.code ?? 0,
              paused:el.paused,seeking:el.seeking,buffered_ranges:Array.from({length:Math.min(el.buffered.length,8)},(_,i)=>[el.buffered.start(i),el.buffered.end(i)]),
              seekable_end:el.seekable.length?el.seekable.end(el.seekable.length-1):0}};
          }
        })()`);
        if(config.freshPlayer){
          const budget=Math.min(12000,mediaDeadline-performance.now()-3000);
          const ready=await evaluate(page,`(async()=>{
            const end=performance.now()+${Math.max(1,budget)};
            while(performance.now()<end){
              const v=document.querySelector(${selector});
              if(v instanceof HTMLMediaElement && v.readyState>=2 && !v.seeking){
                for(let i=0;i<v.buffered.length;i++)if(v.buffered.start(i)<=${seconds}&&${seconds}<v.buffered.end(i))return true;
              }
              await new Promise(r=>setTimeout(r,50));
            }return false;
          })()`);
          mediaAudit('target_ready',ready?'completed':'failed');
        }
        let observation=await preciseSeek();
        mediaAudit('seek',observation.error_code?'failed':'completed',observation.media_state??observation,observation.error_code??null);
        if(!config.freshPlayer && ['MEDIA_SEEK_TIMEOUT','MEDIA_METADATA_TIMEOUT','MEDIA_POSITION_MISMATCH'].includes(observation.error_code)
           && mediaDeadline-performance.now()>12000){
          mediaAudit('normal_play','started');
          const budget=Math.min(8000,mediaDeadline-performance.now()-3000);
          const loaded=await evaluate(page,`(async()=>{
            const v=document.querySelector(${selector});if(!(v instanceof HTMLMediaElement))return false;
            v.muted=true;let timer;const end=performance.now()+${budget};
            try{
              await Promise.race([v.play(),new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error('play_timeout')),${budget});})]);
              while(performance.now()<end && (v.readyState<2 || v.seeking))await new Promise(r=>setTimeout(r,50));
              return v.readyState>=2&&!v.seeking;
            }catch{return false;}finally{clearTimeout(timer);v.pause();}
          })()`);
          mediaAudit('normal_play',loaded?'completed':'failed');
          if(loaded){
            observation=await preciseSeek();
            mediaAudit('seek',observation.error_code?'failed':'completed',observation.media_state??observation,observation.error_code??null);
          }
        }
        if (observation.error_code) {
          const error = new Error(observation.error_code);
          error.mediaState = observation.media_state;
          throw error;
        }
        const previous = mediaObservations.findIndex(item=>item.selector===observation.selector);
        if (previous<0) mediaObservations.push(observation);
        else mediaObservations[previous]=observation;
      } else if (step.action === 'screenshot') {
        const verifyCapture=async()=>{
          for (const observation of mediaObservations) {
            const state = await evaluate(page, `(() => {
              const el=document.querySelector(${JSON.stringify(observation.selector)});
              const binding=globalThis.__myAgentMediaFrames?.get(${JSON.stringify(observation.selector)});
              if (!(el instanceof HTMLMediaElement) || binding?.element!==el || binding.source!==el.currentSrc) return null;
              const rect=el.getBoundingClientRect();
              let shown=rect.width>0 && rect.height>0;
              for(let node=el;node && shown;node=node.parentElement){
                const style=getComputedStyle(node);
                if(style.display==='none' || style.visibility!=='visible' || Number(style.opacity)===0) shown=false;
              }
              // Conservative DOM hit tests prevent a full-player poster from being
              // certified just because the video underneath decoded the right frame.
              // Small controls may cover some points; this is not a pixel identity proof.
              let visibleSamples=0;
              if(shown)for(const y of [.2,.5,.8])for(const x of [.2,.5,.8]){
                if(document.elementFromPoint(rect.left+rect.width*x,rect.top+rect.height*y)===el) visibleSamples++;
              }
              return {time:el.currentTime,ready:el.readyState,paused:el.paused,seeking:el.seeking,
                frameTime:binding.frameTime,visibleSamples};
            })()`);
            if (!state || !state.paused || state.seeking || state.ready<2 || !(observation.frame_time_seconds<=state.time && state.time<observation.frame_end_seconds) || state.frameTime!==observation.frame_time_seconds || !(observation.frame_time_seconds<=observation.requested_seconds && observation.requested_seconds<observation.frame_end_seconds)) throw new Error('MEDIA_POSITION_MISMATCH');
            if (state.visibleSamples<5) throw new Error('MEDIA_FRAME_OBSCURED');
            observation.actual_seconds=state.time;
            observation.ready_state=state.ready;
          }
        };
        try {
        await verifyCapture();
        const shot = await page.send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: false });
        await verifyCapture();
        await writeFile(config.screenshotDestination, Buffer.from(shot.data, 'base64'));
        for(const observation of mediaObservations) observation.screenshot_verified=true;
        mediaAudit('capture','completed');
        } catch(error) {
          mediaAudit('capture','failed',{},error.failureCode??error.message);
          throw error;
        }
      }
      await sleep(step.wait_ms);
      executionState.completed_steps++;
      progress('step_completed',step,index+1);
    }
    if (config.persistent && !config.steps.length) {
      const settleStarted=performance.now();
      const minimumMs=config.navigate?5000:1500;
      let previous=null,stable=0;
      while(performance.now()<mediaDeadline) {
        const state=await evaluate(page,
          "({ready:document.readyState,length:document.documentElement?.outerHTML.length??0})");
        stable=state.length===previous?stable+1:0;previous=state.length;
        if(performance.now()-settleStarted>=minimumMs && state.ready==='complete' && stable>=2) break;
        await sleep(250);
      }
    }
    progress('final_snapshot');
    const finalUrl = await evaluate(page, 'location.href');
    const title = await evaluate(page, 'document.title');
    const html = await evaluate(page, 'document.documentElement.outerHTML');
    if (Buffer.byteLength(String(html), 'utf8') > config.maxBytes) throw new Error('SOURCE_RESPONSE_TRUNCATED');
    const hasScreenshot=config.steps.some(step=>step.action==='screenshot');
    const captureVerification=!hasScreenshot?'not_requested':mediaObservations.length?'media_frame_verified':'page_screenshot_unverified';
    process.stdout.write(JSON.stringify({ url: finalUrl, title, html: String(html), status_code:documentStatus, truncated: false,capture_verification:captureVerification, media_observations:mediaObservations }));
  } finally {
    if (page && config.persistent) {
      await page.send('Fetch.disable').catch(()=>{});
      await page.send('Emulation.clearDeviceMetricsOverride').catch(()=>{});
    }
    if (browser && config.persistent && config.downloadDirectory) {
      await browser.send('Browser.setDownloadBehavior',{behavior:'default'}).catch(()=>{});
    }
    if (page) page.close();
    if (browser) browser.close();
    if (chrome) chrome.kill('SIGKILL');
    if (!config.persistent) await rm(config.profile, { recursive: true, force: true }).catch(() => {});
  }
}
"""
