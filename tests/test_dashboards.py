import json
import re
from pathlib import Path

import pytest
import yaml
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import Gauge, Histogram, InMemoryMetricReader, Sum
from opentelemetry.trace import NoOpTracer

from scripts.telemetry_smoke import emit
from services.common import telemetry as ot


def test_dashboard_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(ot, "_signals", ot.Signals(NoOpTracer(), meters.get_meter("test")))
    emit()
    ot.escalation("review")
    ot.guard_block("injection")
    ot.drift_score("amount_egp", "psi", 0.3, True)
    data = reader.get_metrics_data()
    assert data is not None
    config = yaml.safe_load(Path("monitoring/prometheus.yaml").read_text())
    assert config["otlp"]["translation_strategy"] == "UnderscoreEscapingWithSuffixes"
    emitted: set[str] = set()
    gauges: set[str] = set()
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                assert not metric.unit
                if isinstance(metric.data, Histogram):
                    emitted.update(metric.name + suffix for suffix in ("_bucket", "_sum", "_count"))
                elif isinstance(metric.data, Gauge):
                    gauges.add(metric.name)
                else:
                    assert isinstance(metric.data, Sum) and metric.data.is_monotonic
                    emitted.add(metric.name + "_total")
    titles = set()
    for file in Path("monitoring/grafana/dashboards").glob("*.json"):
        doc = json.loads(file.read_text(encoding="utf-8"))
        titles.add(doc["title"])
        for panel in doc["panels"]:
            for target in panel["targets"]:
                expr = target["expr"]
                if panel["type"] == "stat":
                    assert target["instant"] and not target["range"]
                    window = r"increase\((\w+)(?:\{[^}]+\})?\[\$__range\]\)"
                else:
                    assert target["range"] and not target["instant"]
                    window = r"rate\((\w+)(?:\{[^}]+\})?\[\$__rate_interval\]\)"
                latest = r"last_over_time\((\w+)\[\$__range\]\)"
                assert set(re.findall(latest, expr)) <= gauges, expr
                wrapped = re.findall(window, expr)
                assert set(wrapped) <= emitted and (wrapped or re.search(latest, expr)), expr
                # Each occurrence must be wrapped, including both sides of a ratio.
                rest = re.sub(latest, "", re.sub(window, "", expr))
                rest = re.sub(r"\bby\s*\([^)]*\)", "", rest)
                assert set(re.findall(r"\b[a-zA-Z_]\w*", rest)) <= {
                    "sum",
                    "max",
                    "or",
                    "histogram_quantile",
                }, expr
                if "nile_case_latency_seconds_bucket" in expr:
                    assert 'source="live"' in expr
                if (
                    doc["title"] != "Rollout and drift" and "nile_" in expr
                ):  # its traffic is not customers' traffic
                    assert expr.count("nile_") == expr.count('job!="agent-shadow"'), expr
    assert titles == {"Cases", "Agent internals", "Rollout and drift"}
