from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from uuid import uuid4

from my_agent.domain.events import AgentEvent, EventType
from my_agent.observability.sdk import TelemetryOptions, build_telemetry
from my_agent.observability.semantics import EVENT_COUNT_METRIC, RUN_ID, RUN_SPAN


class _OtlpReceiver(BaseHTTPRequestHandler):
    payloads: ClassVar[dict[str, list[bytes]]] = {}
    authorization_headers: ClassVar[list[str | None]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.payloads.setdefault(self.path, []).append(self.rfile.read(length))
        self.authorization_headers.append(self.headers.get("Authorization"))
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def test_real_otlp_http_exports_traces_metrics_and_redacted_audit_logs() -> None:
    _OtlpReceiver.payloads = {}
    _OtlpReceiver.authorization_headers = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OtlpReceiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    bundle = build_telemetry(
        TelemetryOptions(
            enabled=True,
            service_name="my-agent-test",
            service_version="test",
            environment="integration",
            sample_ratio=1.0,
            otlp_endpoint=f"http://{host}:{port}",
            otlp_headers="Authorization=Bearer%20test-secret",
            export_interval_seconds=300,
            audit_console_enabled=False,
        )
    )
    run_id = uuid4()
    try:
        with bundle.observability.start_span(
            RUN_SPAN,
            {RUN_ID: str(run_id), "agent.prompt": "TOP-SECRET-PROMPT"},
        ):
            bundle.observability.increment(
                EVENT_COUNT_METRIC,
                attributes={"agent.event.type": "run.started", "secret": "TOP-SECRET-LABEL"},
            )
            bundle.audit.record(
                AgentEvent(
                    run_id=run_id,
                    sequence=1,
                    type=EventType.RUN_STARTED,
                    payload={"input": "TOP-SECRET-EVENT"},
                )
            )
    finally:
        bundle.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert set(_OtlpReceiver.payloads) == {"/v1/traces", "/v1/metrics", "/v1/logs"}
    assert all(payload for payloads in _OtlpReceiver.payloads.values() for payload in payloads)
    exported = b"".join(
        payload for payloads in _OtlpReceiver.payloads.values() for payload in payloads
    )
    assert b"TOP-SECRET" not in exported
    assert _OtlpReceiver.authorization_headers
    assert all(value == "Bearer test-secret" for value in _OtlpReceiver.authorization_headers)
