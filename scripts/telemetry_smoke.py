"""Run with docker compose run --rm telemetry-smoke."""

import json
import sys
import time
from collections.abc import Callable
from http.client import HTTPConnection, HTTPException
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import LogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter

from services.common import telemetry as ot

PRIVATE = (
    "Test Person",
    "4111 1111 1111 1111",
    "GB82 WEST 1234 5698 7654 32",
    "01012345678",
    "+1 (202) 555-0100",
    "synthetic@example.invalid",
)
MARKER = " | ".join(PRIVATE)
MASKED_MARKER = " | ".join(["[redacted]"] * len(PRIVATE))
SERVICES = {
    "Tempo": "tempo:3200",
    "Loki": "loki:3100",
    "Prometheus": "prometheus:9090",
    "Collector": "collector:4318",
}


def fetch(service: str, path: str, query: str = "", *, ready: bool = False) -> Any:
    client = HTTPConnection(SERVICES[service], timeout=3)
    try:
        if query:
            path += "?" + urlencode({"query": query})
        client.request("GET", path, headers={"Accept": "application/json"})
        response = client.getresponse()
        # The OTLP receiver accepts POST only. A 405 confirms it is listening.
        expected = 405 if ready and service == "Collector" else 200
        if response.status != expected:
            raise RuntimeError(f"{service} {path} returned HTTP {response.status}, expected {expected}")
        if ready:
            return True
        data = json.loads(response.read())
        scan(service, data)
        if service in ("Loki", "Prometheus") and data.get("status") != "success":
            raise ValueError(f"{service} query did not return success")
        return data
    finally:
        client.close()


def scan(service: str, data: object) -> None:
    payload = json.dumps(data, ensure_ascii=False).casefold()
    if any(item.casefold() in payload for item in PRIVATE):
        raise ValueError(f"{service} returned unredacted synthetic personal data")


def wait_for(checks: dict[str, Callable[[], bool]]) -> None:
    deadline = time.monotonic() + 90
    failures: dict[str, str] = {}
    while checks and time.monotonic() < deadline:
        for name, check in list(checks.items()):
            try:
                if check():
                    del checks[name]
                else:
                    failures[name] = "expected data missing or incorrect"
            except (HTTPException, OSError, RuntimeError) as exc:
                failures[name] = str(exc)
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc
            except (KeyError, TypeError, IndexError, AttributeError) as exc:
                raise ValueError(f"{name}: invalid response structure ({type(exc).__name__})") from exc
        if checks:
            time.sleep(2)
    if checks:
        details = ", ".join(f"{name}: {failures.get(name, 'check did not run')}" for name in checks)
        raise RuntimeError(f"timed out waiting for {details}")


def emit() -> str:
    with ot.case_request("case-" + uuid4().hex, "demo", private_names=(PRIVATE[0],)) as root:
        root.set_attribute("sample", MARKER)
        with ot.graph_node("investigate", "demo") as node:
            node.set_attribute("sample", MARKER)
            with ot.tool_call("lookup") as tool:
                tool.set_attribute("sample", MARKER)
                with ot.model_call("demo", version="q4", prompt_version="v1", context_used=32) as usage:
                    usage.input_tokens, usage.output_tokens, usage.cost = 32, 8, 0.01
                    usage.span.set_attribute("sample", MARKER)
                    ot.logger.info("demo case %s", MARKER)
        return f"{root.get_span_context().trace_id:032x}"


# Synthetic constants only. Never send application records through these providers.
PROBE = "collector probe " + " | ".join(PRIVATE[1:])
MASKED_PROBE = "collector probe " + " | ".join(["[redacted]"] * (len(PRIVATE) - 1))


def emit_probe(spans: SpanExporter, logs: LogRecordExporter) -> str:
    resource = Resource({"service.name": "telemetry-smoke"})
    tracer = TracerProvider(resource=resource, shutdown_on_exit=False)
    logger = LoggerProvider(resource=resource, shutdown_on_exit=False)
    tracer.add_span_processor(SimpleSpanProcessor(spans))
    logger.add_log_record_processor(SimpleLogRecordProcessor(logs))
    try:
        with tracer.get_tracer("probe").start_as_current_span("collector.probe") as span:
            span.set_attribute("sample", PROBE)
            logger.get_logger("probe").emit(timestamp=time.time_ns(), body=PROBE)
            return f"{span.get_span_context().trace_id:032x}"
    finally:
        tracer.shutdown()
        logger.shutdown()


def trace_arrived(trace_id: str, *, probe: bool = False) -> bool:
    data = fetch("Tempo", f"/api/traces/{trace_id}")
    spans = {
        span["name"]: span
        for batch in data.get("batches", data.get("resourceSpans", []))
        for scope in batch["scopeSpans"]
        for span in scope["spans"]
    }
    chain = (
        ("collector.probe",)
        if probe
        else ("case.request", "node investigate", "execute_tool lookup", "chat demo")
    )
    expected = MASKED_PROBE if probe else MASKED_MARKER
    parent = None
    for name in chain:
        span = spans.get(name)
        if not span or (parent and span.get("parentSpanId") != parent):
            return False
        if not any(
            item["key"] == "sample" and item["value"].get("stringValue") == expected
            for item in span.get("attributes", [])
        ):
            return False
        parent = span["spanId"]
    return True


def logs_arrived(trace_id: str, *, probe: bool = False) -> bool:
    marker = "collector probe" if probe else "demo case"
    query = '{service_name="telemetry-smoke"} | trace_id="' + trace_id + '" |= "' + marker + '"'
    streams = fetch("Loki", "/loki/api/v1/query_range", query)["data"]["result"]
    lines = (row[1] for stream in streams for row in stream["values"])
    if probe:
        return MASKED_PROBE in lines
    return "demo case " + MASKED_MARKER in lines


def metrics_arrived(start: float) -> bool:
    query = '{job="telemetry-smoke",__name__=~"nile_.*"}'
    series = fetch("Prometheus", "/api/v1/query", query)["data"]["result"]
    # An instant query alone can return a sample from an earlier smoke run.
    selector = 'nile_cases_total{job="telemetry-smoke",outcome="success",source="live"}'
    fresh = fetch("Prometheus", "/api/v1/query", f"timestamp({selector})")["data"]["result"]
    return any(float(row["value"][1]) >= start for row in fresh) and any(
        row["metric"]["__name__"] == "nile_cases_total"
        and row["metric"].get("outcome") == "success"
        and row["metric"].get("source") == "live"
        and float(row["value"][1]) == 1
        for row in series
    )


def main() -> None:
    wait_for(
        {
            "Collector": lambda: fetch("Collector", "/v1/traces", ready=True),
            "Tempo": lambda: fetch("Tempo", "/ready", ready=True),
            "Loki": lambda: fetch("Loki", "/ready", ready=True),
            "Prometheus": lambda: fetch("Prometheus", "/-/ready", ready=True),
        }
    )
    providers = ot.setup_telemetry("telemetry-smoke")
    if not providers:
        raise RuntimeError("OTEL_EXPORTER_OTLP_ENDPOINT is unset")
    start = time.time_ns() // 1_000_000 / 1000
    trace_id = emit()
    providers.flush()
    collector = "http://" + SERVICES["Collector"] + "/v1/"
    probe_id = emit_probe(
        OTLPSpanExporter(endpoint=collector + "traces", timeout=3),
        OTLPLogExporter(endpoint=collector + "logs", timeout=3),
    )
    wait_for(
        {
            "Tempo masked collector span": lambda: trace_arrived(probe_id, probe=True),
            "Loki masked collector log": lambda: logs_arrived(probe_id, probe=True),
            "Tempo masked four-span parent chain": lambda: trace_arrived(trace_id),
            "Loki masked log for the case trace": lambda: logs_arrived(trace_id),
            "Prometheus fresh live success counter": lambda: metrics_arrived(start),
        }
    )
    print(f"Telemetry smoke passed. Open Tempo in Grafana Explore with trace ID {trace_id}")


def cli() -> int:
    try:
        main()
    except (RuntimeError, ValueError, OSError, HTTPException) as exc:
        print(f"Telemetry smoke failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli())
