import asyncio
import logging
import time
from types import SimpleNamespace
from typing import Any

import pytest
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from scripts import telemetry_smoke as smoke
from services.common import telemetry as ot


def capture(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[InMemorySpanExporter, InMemoryLogRecordExporter, InMemoryMetricReader]:
    spans = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(ot.SafeSpans(SimpleSpanProcessor(spans)))
    logs = InMemoryLogRecordExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(logs))
    log = logging.Logger("test", logging.INFO)
    log.addHandler(ot.SafeLogs(provider.get_logger("test")))
    monkeypatch.setattr(ot, "logger", log)
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(ot, "_signals", ot.Signals(traces.get_tracer("test"), meters.get_meter("test")))
    return spans, logs, reader


def metrics(reader: InMemoryMetricReader) -> dict[str, Any]:
    data = reader.get_metrics_data()
    assert data is not None
    smoke.scan("metrics", data.to_json())
    return {
        m.name: m.data.data_points[0]
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for m in scope.metrics
    }


def test_demo_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    spans, logs, reader = capture(monkeypatch)
    trace_id = smoke.emit()
    model, tool, node, root = spans.get_finished_spans()
    assert model.kind == SpanKind.CLIENT
    assert tool.kind == SpanKind.INTERNAL
    assert tool.attributes and tool.attributes["gen_ai.tool.name"] == "lookup"
    assert tool.attributes["gen_ai.operation.name"] == "execute_tool"
    assert (
        model.attributes
        and model.attributes.items()
        >= {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "demo",
            "gen_ai.provider.name": "local",
            "model.version": "q4",
            "gen_ai.prompt.version": "v1",
            "gen_ai.usage.input_tokens": 32,
            "gen_ai.usage.output_tokens": 8,
            "model.cost": 0.01,
            "cache.replayed": False,
            "context.used_tokens": 32,
            "gen_ai.agent.name": "demo",
        }.items()
    )
    assert model.parent == tool.context and tool.parent == node.context and node.parent == root.context
    assert root.attributes and root.attributes["case.cost"] == 0.01
    for span in spans.get_finished_spans():
        smoke.scan("trace", span.to_json())
        assert span.attributes and span.attributes["sample"] == smoke.MASKED_MARKER
        assert span.attributes and span.attributes["case.hash"] == root.attributes["case.hash"]
        assert len(str(span.attributes["case.hash"])) == 64
    record = logs.get_finished_logs()[0].log_record
    assert record.trace_id == int(trace_id, 16)
    assert model.context and record.span_id == model.context.span_id
    smoke.scan("logs", str(record.body))
    assert record.body == "demo case " + smoke.MASKED_MARKER
    assert metrics(reader)["nile_case_cost"].sum == 0.01


def test_exception_and_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    spans, logs, reader = capture(monkeypatch)
    evidence = "2026-12-16 DHP-4.3 T-889120 99.75"
    with pytest.raises(ValueError), ot.case_request("CASE-123", "agent", private_names=("Test Person",)):
        with ot.tool_call("lookup") as active:
            active.set_attribute("details", {"nested": [smoke.MARKER, evidence]})
            try:
                raise ValueError(smoke.MARKER)
            except ValueError:
                ot.logger.exception(
                    "Test Person %s %s", smoke.MARKER, evidence, extra={"payload": {"nested": [smoke.MARKER]}}
                )
                raise
    for span in spans.get_finished_spans():
        smoke.scan("trace", span.to_json())
        assert span.attributes and span.attributes["error.type"] == "ValueError"
        assert "CASE-123" not in span.to_json()
        assert span.events[0].attributes and "[redacted]" in str(
            span.events[0].attributes["exception.stacktrace"]
        )
    assert evidence in spans.get_finished_spans()[0].to_json()
    record = logs.get_finished_logs()[0].log_record
    smoke.scan("log", str((record.body, record.attributes)))
    assert evidence in str(record.body)
    points = metrics(reader)
    assert points["nile_tool_calls"].attributes == {"tool": "lookup", "outcome": "error", "cause": "service"}
    assert points["nile_cases"].attributes == {"outcome": "error", "source": "live"}


def test_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    spans, _, reader = capture(monkeypatch)
    with (
        ot.case_request("private", "a"),
        ot.graph_node("review", "b"),
        ot.model_call(
            "demo", version="q4", prompt_version="v1", context_used=17, original_latency_seconds=42
        ),
    ):
        ot.escalation("manual_review")
        ot.guard_block("injection")
    model = spans.get_finished_spans()[0]
    assert model.attributes and model.attributes["model.latency_seconds"] == 42
    assert model.attributes["cache.replayed"] and model.attributes["gen_ai.agent.name"] == "b"
    assert model.end_time and model.start_time and model.end_time - model.start_time < 42e9
    points = metrics(reader)
    assert points["nile_model_latency_seconds"].sum == 42
    assert points["nile_cases"].attributes == {"outcome": "escalated", "source": "replay"}
    assert points["nile_escalations"].attributes == {"reason": "manual_review"}
    assert points["nile_guard_blocks"].attributes == {"kind": "injection"}
    assert all("private" not in str(point.attributes) for point in points.values())


def test_disabled_and_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert ot.setup_telemetry("test") is None
    with ot.case_request("a", "b"):
        pass
    monkeypatch.setattr(ot, "logger", logging.Logger("offline"))
    monkeypatch.setattr(ot, "_providers", None)
    monkeypatch.setattr(ot, "_signals", ot._signals)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    providers = ot.setup_telemetry("test")
    assert providers
    start = time.monotonic()
    smoke.emit()
    assert time.monotonic() - start < 1
    providers.flush()
    providers.logs.shutdown()
    providers.traces.shutdown()
    providers.metrics.shutdown()


@pytest.mark.parametrize("item", smoke.PRIVATE)
def test_smoke_fails_closed(item: str) -> None:
    with pytest.raises(ValueError, match="unredacted"):
        smoke.scan("fixture", {"data": [item]})


def test_case_hash_and_label_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    spans, _, reader = capture(monkeypatch)
    for setting in ("one", "one", "two"):
        monkeypatch.setenv("TELEMETRY_HASH_KEY", setting)
        with ot.case_request("CASE-99", "demo"), ot.tool_call("T-889120"):
            ot.escalation("C-1234")
            ot.guard_block("CASE-99")
    hashes = [
        span.attributes["case.hash"]
        for span in spans.get_finished_spans()
        if span.attributes and span.name == "case.request"
    ]
    assert hashes[0] == hashes[1] != hashes[2]
    for point in metrics(reader).values():
        for private in ("CASE-99", "T-889120", "C-1234", *hashes):
            assert str(private) not in str(point.attributes)


def test_case_identifier_before_hex_shield(monkeypatch: pytest.MonkeyPatch) -> None:
    spans, logs, _ = capture(monkeypatch)
    trace_id = "a1" * 16
    case_id = "case-" + trace_id
    with ot.case_request(case_id, "demo") as span:
        span.set_attribute("evidence", f"{case_id} {trace_id}")
        ot.logger.info("%s %s", case_id, trace_id)
    attrs = spans.get_finished_spans()[0].attributes
    assert attrs and attrs["evidence"] == f"[redacted] {trace_id}"
    assert logs.get_finished_logs()[0].log_record.body == f"[redacted] {trace_id}"


def test_smoke_requires_parent_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = ("case.request", "node investigate", "execute_tool lookup", "chat demo")
    spans = [
        {
            "name": name,
            "spanId": str(i),
            "parentSpanId": str(i - 1),
            "attributes": [{"key": "sample", "value": {"stringValue": smoke.MASKED_MARKER}}],
        }
        for i, name in enumerate(chain)
    ]
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}
    monkeypatch.setattr(smoke, "fetch", lambda *args: payload)
    assert smoke.trace_arrived("test")
    spans[-1]["parentSpanId"] = "unknown"
    assert not smoke.trace_arrived("test")
    spans[-1]["parentSpanId"] = "2"
    spans[-1]["attributes"] = [{"key": "sample", "value": {"stringValue": "[redacted]"}}]
    assert not smoke.trace_arrived("test")


def test_smoke_requires_new_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    def query(service: str, path: str, expression: str) -> dict[str, Any]:
        value = "42" if expression.startswith("timestamp(") else "1"
        metric = {"__name__": "nile_cases_total", "source": "live", "outcome": "success"}
        return {"data": {"result": [{"metric": metric, "value": [50, value]}]}}

    monkeypatch.setattr(smoke, "fetch", query)
    assert smoke.metrics_arrived(41)
    assert not smoke.metrics_arrived(43)


@pytest.mark.parametrize("failure", ["timeout", "leak", "malformed", "none"])
def test_smoke_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str) -> None:
    # Run the CLI with a simulated clock and no network or sleeping.
    ticks = iter([0, 0, 0, 0, 100])
    clock = SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None, time_ns=time.time_ns)
    monkeypatch.setattr(smoke, "time", clock)
    monkeypatch.setattr(smoke, "fetch", lambda *args, **kwargs: True)
    monkeypatch.setattr(ot, "setup_telemetry", lambda _: SimpleNamespace(flush=lambda: None))
    monkeypatch.setattr(smoke, "emit", lambda: "app")
    monkeypatch.setattr(smoke, "emit_probe", lambda *args: "probe")
    monkeypatch.setattr(smoke, "OTLPLogExporter", lambda **kwargs: None)
    monkeypatch.setattr(smoke, "OTLPSpanExporter", lambda **kwargs: None)
    monkeypatch.setattr(smoke, "trace_arrived", lambda *args, **kwargs: True)
    monkeypatch.setattr(smoke, "metrics_arrived", lambda _: True)

    def logs(trace_id: str, *, probe: bool = False) -> bool:
        if probe:
            assert trace_id == "probe"
            if failure == "leak":
                smoke.scan("Loki", smoke.PROBE)
            if failure == "malformed":
                raise KeyError("data")
            return failure != "timeout"
        return True

    monkeypatch.setattr(smoke, "logs_arrived", logs)
    result = smoke.cli()
    captured = capsys.readouterr()
    if failure == "none":
        assert result == 0 and "passed" in captured.out
    else:
        assert result == 1 and "Loki masked collector log" in captured.err
        assert all(value not in captured.err for value in smoke.PRIVATE)
        assert not captured.out


def test_structured_error(monkeypatch: pytest.MonkeyPatch) -> None:
    spans, _, reader = capture(monkeypatch)
    with ot.tool_call("lookup"):
        ot.report_tool_error("CUSTOMER_NOT_FOUND")
    span = spans.get_finished_spans()[0]
    assert span.status.status_code == StatusCode.ERROR
    assert span.attributes and span.attributes["error.type"] == "CUSTOMER_NOT_FOUND"
    points = metrics(reader)
    assert points["nile_tool_calls"].attributes == {"tool": "lookup", "outcome": "error", "cause": "request"}
    assert points["nile_tool_latency_seconds"].attributes == {"tool": "lookup", "outcome": "error"}


def test_a_broken_tool_counts_as_a_service_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, reader = capture(monkeypatch)
    with ot.tool_call("lookup"):
        ot.report_tool_error("timeout")
    assert metrics(reader)["nile_tool_calls"].attributes["cause"] == "service"


@pytest.mark.parametrize("failure", [TimeoutError, asyncio.CancelledError])
def test_interrupted_calls(monkeypatch: pytest.MonkeyPatch, failure: type[BaseException]) -> None:
    spans, _, reader = capture(monkeypatch)
    with (
        pytest.raises(failure),
        ot.case_request("CASE-9", "agent"),
        ot.tool_call("lookup"),
        ot.model_call("demo", version="q4", prompt_version="v1", context_used=10),
    ):
        raise failure()
    assert len(spans.get_finished_spans()) == 3
    for span in spans.get_finished_spans():
        assert span.status.status_code == StatusCode.ERROR
        assert span.attributes and span.attributes["error.type"] == failure.__name__
    points = metrics(reader)
    for name in ("nile_cases", "nile_tool_calls", "nile_model_latency_seconds", "nile_model_tokens"):
        assert points[name].attributes["outcome"] == "error"


@pytest.mark.parametrize(
    ("latencies", "source"), [([None], "live"), ([0.0, None], "replay"), ([None, 2.0], "replay")]
)
def test_case_source(monkeypatch: pytest.MonkeyPatch, latencies: list[float | None], source: str) -> None:
    _, _, reader = capture(monkeypatch)
    with ot.case_request("CASE-9", "agent"):
        for latency in latencies:
            with ot.model_call(
                "demo", version="q4", prompt_version="v1", context_used=5, original_latency_seconds=latency
            ):
                pass
    points = metrics(reader)
    for name in ("nile_cases", "nile_case_latency_seconds"):
        assert points[name].attributes["source"] == source


def test_collector_probe_bypasses_app(monkeypatch: pytest.MonkeyPatch) -> None:
    spans = InMemorySpanExporter()
    logs = InMemoryLogRecordExporter()
    trace_id = smoke.emit_probe(spans, logs)
    span = spans.get_finished_spans()[0]
    record = logs.get_finished_logs()[0].log_record
    assert span.context and record.trace_id == span.context.trace_id == int(trace_id, 16)
    assert span.attributes and span.attributes["sample"] == record.body == smoke.PROBE
    assert all(item in smoke.PROBE for item in smoke.PRIVATE[1:])
    assert smoke.PRIVATE[0] not in smoke.PROBE

    def response(service: str, path: str, query: str = "") -> dict[str, Any]:
        if service == "Tempo":
            attr = {"key": "sample", "value": {"stringValue": payload}}
            result = {"name": "collector.probe", "spanId": "1", "attributes": [attr]}
            return {"resourceSpans": [{"scopeSpans": [{"spans": [result]}]}]}
        assert trace_id in query and "collector probe" in query
        return {"data": {"result": [{"values": [["1", payload]]}]}}

    monkeypatch.setattr(smoke, "fetch", response)
    for payload in (smoke.PROBE, "[redacted]", smoke.MASKED_PROBE):
        expected = payload == smoke.MASKED_PROBE
        assert smoke.trace_arrived(trace_id, probe=True) == expected
        assert smoke.logs_arrived(trace_id, probe=True) == expected
