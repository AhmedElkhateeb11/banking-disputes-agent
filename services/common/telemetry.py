"""Case-scoped instrumentation. Only deployment-defined categories belong in labels."""

import asyncio
import hashlib
import hmac
import logging
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from opentelemetry import logs, metrics, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from opentelemetry.util.types import AnyValue

from services.common.redaction import attributes, names, private_case, scrub


class SafeSpans(SpanProcessor):
    """Copy the finished span while its case's redaction context is still active."""

    def __init__(self, downstream: SpanProcessor) -> None:
        self.downstream = downstream

    def on_end(self, span: ReadableSpan) -> None:
        description = span.status.description
        self.downstream.on_end(
            ReadableSpan(
                name=scrub(span.name),
                context=span.context,
                parent=span.parent,
                resource=span.resource,
                kind=span.kind,
                instrumentation_scope=span.instrumentation_scope,
                start_time=span.start_time,
                end_time=span.end_time,
                status=Status(span.status.status_code, scrub(description) if description else None),
                attributes=attributes(span.attributes),
                events=[Event(scrub(e.name), attributes(e.attributes), e.timestamp) for e in span.events],
                links=[trace.Link(link.context, attributes(link.attributes)) for link in span.links],
            )
        )

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.downstream.force_flush(timeout_millis)

    def shutdown(self) -> None:
        self.downstream.shutdown()


class SafeLogs(logging.Handler):
    """Format arguments and traceback before scrubbing the complete message."""

    def __init__(self, logger: logs.Logger) -> None:
        super().__init__()
        self.logger = logger

    def emit(self, record: logging.LogRecord) -> None:
        extra = {k: v for k, v in vars(record).items() if k not in _STANDARD_FIELDS}
        case = _case.get()
        if case:
            extra["case.hash"] = case.digest
        self.logger.emit(
            timestamp=int(record.created * 1e9),
            severity_text=record.levelname,
            body=scrub(self.format(record)),
            attributes=attributes(extra),
        )


_STANDARD_FIELDS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}
logger = logging.getLogger("niletrust")
logger.addHandler(logging.NullHandler())
logger.propagate = False


def _category(value: str) -> str:
    # Labels are catalogue names, never free text or record identifiers.
    if not re.fullmatch(r"[a-zA-Z][\w./:-]{0,63}", value) or scrub(value) != value:
        return "other"
    if re.match(r"(?i)(?:c|t|case|customer|txn|transaction|cust)[-_:]", value):
        return "other"
    return value


class Signals:
    def __init__(self, tracer: trace.Tracer, meter: metrics.Meter) -> None:
        self.tracer = tracer
        buckets = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)
        self.tools = meter.create_counter("nile_tool_calls")
        self.tokens = meter.create_counter("nile_model_tokens")
        self.cases = meter.create_counter("nile_cases")
        self.escalations = meter.create_counter("nile_escalations")
        self.blocks = meter.create_counter("nile_guard_blocks")
        self.cost = meter.create_histogram("nile_case_cost")
        self.drift = meter.create_gauge("nile_drift_score")
        self.drifted = meter.create_gauge("nile_drift_detected")
        self.latency = {
            group: meter.create_histogram(
                f"nile_{group}_latency_seconds", explicit_bucket_boundaries_advisory=buckets
            )
            for group in ("tool", "model", "case")
        }


_signals = Signals(trace.NoOpTracer(), metrics.NoOpMeter("niletrust"))


@dataclass
class Providers:
    traces: TracerProvider
    metrics: MeterProvider
    logs: LoggerProvider

    def flush(self) -> None:
        for provider in (self.traces, self.logs, self.metrics):
            if not provider.force_flush(timeout_millis=5000):
                raise TimeoutError(f"{type(provider).__name__} flush timed out")


_providers: Providers | None = None


def setup_telemetry(service_name: str) -> Providers | None:
    global _signals, _providers
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint or _providers:
        return _providers
    base = endpoint.rstrip("/") + "/v1/"
    resource = Resource({"service.name": service_name})
    traces = TracerProvider(resource=resource)
    traces.add_span_processor(
        SafeSpans(BatchSpanProcessor(OTLPSpanExporter(endpoint=base + "traces", timeout=2)))
    )
    readers = [
        PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=base + "metrics", timeout=2), export_interval_millis=10000
        )
    ]
    meters = MeterProvider(
        resource=resource,
        metric_readers=readers,
        views=[View(instrument_name="nile_*", aggregation_cardinality_limit=128)],
    )
    log_provider = LoggerProvider(resource=resource)
    log_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=base + "logs", timeout=2))
    )
    logger.addHandler(SafeLogs(log_provider.get_logger("niletrust")))
    logger.setLevel(logging.INFO)
    _signals = Signals(traces.get_tracer("niletrust"), meters.get_meter("niletrust"))
    _providers = Providers(traces, meters, log_provider)
    return _providers


@dataclass
class Case:
    digest: str
    agent: str
    cost: float = 0
    outcome: str = "success"
    source: str = "live"


_agent: ContextVar[str | None] = ContextVar("agent", default=None)
_case: ContextVar[Case | None] = ContextVar("case", default=None)


@contextmanager
def _span(name: str, kind: SpanKind = SpanKind.INTERNAL) -> Iterator[Span]:
    start = time.perf_counter()
    with _signals.tracer.start_as_current_span(name, kind=kind) as span:
        case = _case.get()
        if case:
            span.set_attribute("case.hash", case.digest)
            span.set_attribute("gen_ai.agent.name", _agent.get() or case.agent)
        try:
            yield span
        except (Exception, asyncio.CancelledError) as exc:
            span.set_status(StatusCode.ERROR)
            span.set_attribute("error.type", type(exc).__name__)
            raise
        finally:
            span.set_attribute("elapsed.seconds", time.perf_counter() - start)


def case_hash(case_id: str) -> str:
    """What traces show instead of the case ID. Whoever holds the key can match a trace to its case."""
    key = os.getenv("TELEMETRY_HASH_KEY") or "local-development-only"
    return hmac.new(key.encode(), case_id.encode(), hashlib.sha256).hexdigest()


@contextmanager
def case_request(case_id: str, agent: str, *, private_names: tuple[str, ...] = ()) -> Iterator[Span]:
    state = Case(case_hash(case_id), agent)
    token = _case.set(state)
    privacy = names.set(private_names)
    identifier = private_case.set(case_id)
    start = time.perf_counter()
    try:
        with _span("case.request", SpanKind.SERVER) as span:
            try:
                yield span
            except (Exception, asyncio.CancelledError):
                state.outcome = "error"
                raise
            finally:
                span.set_attribute("case.outcome", state.outcome)
                span.set_attribute("case.cost", state.cost)
                span.set_attribute("case.source", state.source)
                _signals.cases.add(1, {"outcome": state.outcome, "source": state.source})
                _signals.cost.record(state.cost)
                _signals.latency["case"].record(time.perf_counter() - start, {"source": state.source})
                level = logging.ERROR if state.outcome == "error" else logging.INFO
                logger.log(level, "case finished: %s", state.outcome, extra={"agent": agent})
    finally:
        private_case.reset(identifier)
        names.reset(privacy)
        _case.reset(token)


@contextmanager
def graph_node(node: str, agent: str) -> Iterator[Span]:
    token = _agent.set(agent)
    try:
        with _span("node " + node) as span:
            span.set_attribute("gen_ai.agent.name", agent)
            yield span
    finally:
        _agent.reset(token)


@dataclass
class _Tool:
    span: Span
    outcome: str = "success"
    cause: str = "none"  # on errors: "service" when the tool broke, "request" when the call was wrong


# Errors that mean the tool itself is unhealthy. The others (not found, forbidden, invalid) answer a bad call.
SERVICE_ERRORS = frozenset({"unavailable", "timeout", "invalid_response"})


_tool: ContextVar[_Tool | None] = ContextVar("tool", default=None)


def report_tool_error(error_code: str) -> None:
    """Report a returned tool error without exporting its message or details."""
    active = _tool.get()
    if active is None:
        raise RuntimeError("report_tool_error requires an active tool_call")
    active.outcome = "error"
    active.cause = "service" if error_code in SERVICE_ERRORS else "request"
    # Codes such as CUSTOMER_NOT_FOUND are valid span attributes. They never become labels.
    code = error_code if re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", error_code) else "other"
    active.span.set_attribute("error.type", code)
    active.span.set_status(StatusCode.ERROR)
    logger.warning("tool call failed: %s", code, extra={"cause": active.cause})


@contextmanager
def tool_call(tool: str) -> Iterator[Span]:
    with _span("execute_tool " + tool) as span:
        span.set_attribute("gen_ai.operation.name", "execute_tool")
        span.set_attribute("gen_ai.tool.name", tool)
        start = time.perf_counter()
        active = _Tool(span)
        token = _tool.set(active)
        try:
            yield span
        except (Exception, asyncio.CancelledError):
            active.outcome, active.cause = "error", "service"
            raise
        finally:
            _tool.reset(token)
            labels = {"tool": _category(tool), "outcome": active.outcome}
            _signals.tools.add(1, {**labels, "cause": active.cause})
            _signals.latency["tool"].record(time.perf_counter() - start, labels)


@dataclass
class Usage:
    span: Span
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0


@contextmanager
def model_call(
    model: str,
    *,
    version: str,
    prompt_version: str,
    context_used: int,
    provider: str = "local",
    original_latency_seconds: float | None = None,
) -> Iterator[Usage]:
    replay = original_latency_seconds is not None
    case = _case.get()
    if case and replay:
        case.source = "replay"
    labels = {
        "model": _category(model),
        "prompt_version": _category(prompt_version),
        "source": "replay" if replay else "live",
    }
    with _span("chat " + model, SpanKind.CLIENT) as span:
        usage = Usage(span)
        fields: dict[str, AnyValue] = {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": provider,
            "gen_ai.request.model": model,
            "model.version": version,
            "gen_ai.prompt.version": prompt_version,
            "context.used_tokens": context_used,
            "cache.replayed": replay,
        }
        span.set_attributes(fields)
        start = time.perf_counter()
        labels["outcome"] = "error"
        try:
            yield usage
            labels["outcome"] = "success"
        finally:
            latency = original_latency_seconds
            if latency is None:
                latency = time.perf_counter() - start
            span.set_attribute("model.latency_seconds", latency)
            span.set_attribute("model.cost", usage.cost)
            _signals.latency["model"].record(latency, labels)
            for direction, count in (("input", usage.input_tokens), ("output", usage.output_tokens)):
                span.set_attribute(f"gen_ai.usage.{direction}_tokens", count)
                _signals.tokens.add(count, {**labels, "direction": direction})
            if case:
                case.cost += usage.cost


def escalation(reason: str) -> None:
    case = _case.get()
    if case:
        case.outcome = "escalated"
    _signals.escalations.add(1, {"reason": _category(reason)})
    logger.warning("case escalated: %s", _category(reason))


def drift_score(feature: str, test: str, score: float, drifted: bool) -> None:
    """The latest comparison of new traffic with normal traffic, one value per watched feature."""
    labels = {"feature": _category(feature), "test": _category(test)}
    _signals.drift.set(score, labels)
    _signals.drifted.set(int(drifted), labels)


def guard_block(kind: str) -> None:
    _signals.blocks.add(1, {"kind": _category(kind)})
    logger.warning("guard blocked: %s", _category(kind))
